"""Job queues. Analysis jobs run one at a time so free-tier rate limits are never hit in parallel;
previews and final renders (local ffmpeg only) have their own worker so editing never waits on a job.
Every stage writes its output to disk, so a failed or interrupted job resumes instead of restarting."""
from __future__ import annotations

import json
import logging
import math
import queue
import re
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .. import db, llm
from ..settings import CLIPS, JOBS, SOURCES
from . import analysis, asr, captions, download, hype, live, media, render, replay

log = logging.getLogger("runner")
_jobs_q: "queue.Queue[tuple[str, str]]" = queue.Queue()
_media_q: "queue.Queue[tuple[str, str]]" = queue.Queue()

STAGES = ["probe", "audio", "transcribe", "features", "candidates", "prefilter", "director", "rank", "previews"]
GAMING_STAGES = ["probe", "audio", "hype", "transcribe", "candidates", "prefilter", "director", "rank", "previews"]
URL_STAGES = ["download"] + STAGES       # YouTube link: download the video, then the normal pipeline
LONG_STREAM_S = 40 * 60    # gaming videos longer than this: transcribe only the windows around hype peaks


def LENGTH_PRESETS_MAX(preset: str) -> float:
    from ..settings import LENGTH_PRESETS
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    return float(cfg.get("soft_max", cfg["max"]))


def stage_order(source: dict, opts: dict) -> list[str]:
    if opts.get("mode") == "moments" and source.get("path"):
        return MOMENT_STAGES
    if opts.get("live"):
        return ["live"]
    if opts.get("mode") == "script":
        from .. import script
        return script.STAGES
    base = GAMING_STAGES if opts.get("content") == "gaming" else STAGES
    return (["download"] if source.get("youtube_url") else []) + base
def transcribe_x() -> float:
    """Seconds of work per second of audio for the chosen engine (only used for the progress estimate)."""
    return asr.seconds_per_second()


MOMENT_STAGES = ["probe", "previews", "audio", "transcribe"]
# gameplay: silence is action, so never cut it; no zoom punch-ins on gameplay
GAMING_TOGGLES = {"silence_trim": False, "filler_trim": False, "punch_in": False}
RAW_TOGGLES = {"captions": False, "hook_text": False, "silence_trim": False, "filler_trim": False, "punch_in": False,
               "progress_bar": False, "color": False}


def get_settings() -> dict:
    from ..settings import DATA
    f = DATA / "settings.json"
    return json.loads(f.read_text()) if f.exists() else {}


def save_settings(values: dict) -> dict:
    from ..settings import DATA
    merged = {**get_settings(), **values}
    (DATA / "settings.json").write_text(json.dumps(merged, ensure_ascii=False, indent=2))
    return merged


def enqueue(kind: str, id_: str) -> None:
    if kind != "job":
        return _media_q.put((kind, id_))
    if ((db.get("jobs", id_) or {}).get("options") or {}).get("live"):      # runs for hours: must not block other projects
        threading.Thread(target=_run_one, args=("job", id_), daemon=True, name=f"live-{id_}").start()
        return
    _jobs_q.put((kind, id_))      # one analysis at a time: Whisper and ffmpeg need the whole machine


def create_job(source_id: str, options: dict) -> dict:
    jid = db.new_id("job")
    db.insert("jobs", {"id": jid, "source_id": source_id, "status": "queued", "stage": "queued", "progress": 0,
                       "stages": {}, "options": options, "created_at": db.now()})
    enqueue("job", jid)
    return db.get("jobs", jid)


def source_dir(source_id: str) -> Path:
    p = SOURCES / source_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_words(source_id: str, language: str | None = None) -> list[dict]:
    d = source_dir(source_id)
    files = sorted(d.glob("transcript_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    if language and (d / f"transcript_{language}.json").exists():
        files = [d / f"transcript_{language}.json"]
    return json.loads(files[0].read_text())["words"] if files else []


class JobRun:
    def __init__(self, job: dict):
        self.job = job
        self.id = job["id"]
        self.dir = JOBS / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stages = job.get("stages") or {}
        self.opts = job.get("options") or {}
        self._lock = threading.RLock()
        self._real: dict[str, tuple[float, float, float, float]] = {}   # name -> (p, at, last step, step seconds)
        self._phase: dict[str, tuple[float, float, float]] = {}        # name -> (from p, since, expected seconds)

    def _save(self, **extra) -> None:
        with self._lock:
            snapshot = json.loads(json.dumps(self.stages))
        db.update("jobs", self.id, stages=snapshot, **extra)

    # ---------------------------------------------------------------- live progress
    def begin(self, name: str, expect: float | None = None) -> None:
        """Mark a stage running and keep its bar moving: between real progress reports it creeps forward at the
        measured speed; stages that cannot report progress (one long AI request) follow a time estimate."""
        with self._lock:
            st = self.stages.setdefault(name, {})
            st.clear()
            st.update(status="running", progress=0.0, started_at=round(time.time(), 1))
            if expect:
                st["expect_s"] = round(expect)
            self._real.pop(name, None)
            self._phase.pop(name, None)
        llm.set_status(lambda msg: self.note(name, msg))
        self._save(stage=name, status="running")
        threading.Thread(target=self._ticker, args=(name, expect), daemon=True, name=f"tick-{self.id}-{name}").start()

    def end(self, name: str) -> None:
        llm.set_status(None)
        with self._lock:
            st = self.stages[name]
            st.update(status="done", progress=1.0, seconds=round(time.time() - st.get("started_at", time.time()), 1))
            st.pop("note", None)
            st.pop("estimate", None)
        self._save()

    def estimate_from(self, name: str, base: float, expect: float) -> None:
        """The rest of this stage is one long request: move the bar by time from `base` on."""
        with self._lock:
            self._phase[name] = (base, time.time(), expect)

    def note(self, name: str, msg: str) -> None:
        with self._lock:
            if name in self.stages:
                self.stages[name]["note"] = msg[:140]
        self._save()

    def _ticker(self, name: str, expect: float | None) -> None:
        while True:
            time.sleep(1.0)
            with self._lock:
                st = self.stages.get(name) or {}
                if st.get("status") != "running":
                    return
                now = time.time()
                real = self._real.get(name)
                phase = self._phase.get(name)
                if phase:
                    base, since, exp_s = phase
                    est, estimate = base + (0.99 - base) * 0.95 * (1 - math.exp(-(now - since) / exp_s)), True
                elif real and real[2] > 0:
                    p0, t0, step, step_t = real
                    est, estimate = p0 + step * min(0.9, (now - t0) / max(step_t, 0.001)), False
                elif expect:
                    est, estimate = 0.95 * (1 - math.exp(-(now - st.get("started_at", now)) / expect)), True
                else:
                    continue
                if est <= st.get("progress", 0) + 0.002:
                    continue
                st["progress"] = round(min(0.99, est), 3)
                st["estimate"] = estimate
            self._save()

    def stage(self, name: str, fn, cache: Path | None = None, expect: float | None = None):
        """Run a stage, or load its cached output when it already completed (idempotent resume)."""
        st = self.stages.setdefault(name, {})
        if cache is not None and cache.exists() and cache.suffix == ".json":
            st.update(status="done", progress=1.0, seconds=0.0)     # reused from an earlier run
            self._save(stage=name)
            return json.loads(cache.read_text())
        self.begin(name, expect)
        t = time.time()
        try:
            out = fn(lambda p: self.progress(name, p))
        finally:
            llm.set_status(None)
        if cache is not None and cache.suffix == ".json":
            cache.write_text(json.dumps(out, ensure_ascii=False))
        extra = {k: v for k, v in st.items() if k not in ("status", "progress", "started_at", "expect_s", "note", "estimate")}
        self.end(name)
        st.update(extra)
        log.info("job %s stage %s done in %.1fs", self.id, name, time.time() - t)
        return out

    def progress(self, name: str, p: float) -> None:
        now = time.time()
        with self._lock:
            st = self.stages[name]
            prev = self._real.get(name) or (0.0, st.get("started_at", now), 0.0, 0.0)
            if p > prev[0]:
                self._real[name] = (float(p), now, float(p) - prev[0], now - prev[1])
            st["progress"] = round(max(float(st.get("progress", 0)), float(p)), 3)
            st["estimate"] = False
        self._save()

    # ------------------------------------------------------------------
    def run(self) -> None:
        source = db.get("sources", self.job["source_id"])
        if self.opts.get("mode") == "moments" and source.get("path"):
            return self.run_moments(source)
        if self.opts.get("mode") == "script":
            from .. import script
            return script.run_job(self, source)
        sdir = source_dir(source["id"])
        o = self.opts
        private = bool(o.get("private"))
        order = stage_order(source, o)
        self.stages = {s: self.stages.get(s, {"status": "pending", "progress": 0}) for s in order}
        self._save(status="running", error=None, message=None)

        if source.get("youtube_url") and not (source.get("path") and Path(source["path"]).exists()):
            got = self.stage("download", lambda p: download.youtube(
                source["youtube_url"], sdir, p, lambda m: self.note("download", m)), sdir / "download.json")
            db.update("sources", source["id"], path=got["path"], name=got["title"])
            source.update(path=got["path"], name=got["title"])
        elif source.get("youtube_url"):
            self.stages["download"].update(status="done", progress=1.0, seconds=0.0)

        info = self.stage("probe", lambda p: media.probe(source["path"]), sdir / "probe.json")
        limit = 360 if o.get("content") == "gaming" else 180
        if info["duration_s"] > limit * 60 + 5:
            raise RuntimeError(f"Video is longer than {limit} minutes.")
        db.update("sources", source["id"], duration_s=info["duration_s"], fps=info["fps"], width=info["width"], height=info["height"])
        source.update(info)
        if not info["has_audio"]:
            raise asr.NoSpeech("This video has no audio track.")

        wav = sdir / "audio.wav"
        self.stage("audio", lambda p: (wav.exists() or media.extract_audio(source["path"], wav)) and None)
        if o.get("content") == "gaming":
            return self.run_gaming(source, info, sdir, wav)

        lang_opt = o.get("language") or "auto"
        tr = self.stage("transcribe", lambda p: asr.transcribe(wav, info["duration_s"], lang_opt, private, p),
                        sdir / f"transcript_{lang_opt}.json", expect=transcribe_x() * info["duration_s"])
        words, lang = tr["words"], tr["language"]
        db.update("sources", source["id"], language=lang)
        self.stages["transcribe"]["engine"] = tr["engine"]

        energy = self.stage("features", lambda p: media.audio_energy(wav), sdir / "energy.json")

        sents = analysis.split_sentences(words)
        preset = o.get("length_preset") or "standard"
        fresh = self.stages.get("download", {}).get("seconds")          # just downloaded: the graph came with it
        url = source.get("youtube_url") or ""
        replayed = replay.peaks(download.replay_graph(url, sdir, ask=not fresh)) if url else []
        cands = self.stage("candidates", lambda p: analysis.generate_candidates(
            sents, energy, preset, info["duration_s"], source.get("moments"), replayed), self.dir / "candidates.json")
        if not cands:
            raise RuntimeError("No sentence-complete moments of the requested length were found. Try the Auto or Punchy length preset.")
        self.stages["candidates"]["count"] = len(cands)
        if replayed:
            self.stages["candidates"]["model"] = f"with the {len(replayed)} most replayed parts on YouTube"

        pre = self.stage("prefilter", lambda p: dict(zip(("finalists", "model"), analysis.prefilter(
            cands, energy, lang, o.get("topic"), private))), self.dir / "prefilter.json", expect=25)
        finalists = pre["finalists"]
        self.stages["prefilter"]["model"] = pre["model"]

        caption_lang = o.get("caption_lang") or lang
        if caption_lang == "source":
            caption_lang = lang

        def _director(p):
            visuals = media.quick_visuals(source["path"], {c["id"]: (c["start"], c["end"]) for c in finalists}, lambda x: p(0.1 * x))
            self.estimate_from("director", 0.1, 60)
            try:
                clips, model = analysis.director(finalists, sents, words, energy, visuals, lang, caption_lang, preset, o.get("topic"), private)
            except llm.LLMError as e:
                log.error("director failed on every model: %s", e)
                clips, model = analysis.heuristic_director(finalists), "heuristic (all models failed: %s)" % str(e)[:200]
            return {"model": model, "clips": [c.model_dump() for c in clips], "visuals": visuals}

        dres = self.stage("director", _director, self.dir / "director.json", expect=75)
        self.stages["director"]["model"] = dres["model"]

        def _rank(p):
            by_id = {c["id"]: c for c in finalists}
            results = []
            for raw in dres["clips"]:
                d = analysis.DirectorClip.model_validate(raw)
                cand = by_id.get(d.clip_id)
                if cand is None:
                    continue
                start, end, i0, i1 = analysis.recut(d, cand, sents, words, preset)
                results.append({**raw, "start": start, "end": end, "i0": i0, "i1": i1,
                                "text": " ".join(w["text"] for w in words[i0 : i1 + 1])})
            return analysis.rank(results, int(o.get("max_clips") or 5))

        ranked = self.stage("rank", _rank, self.dir / "ranked.json")
        self._finish(source, ranked, lang, caption_lang, private)

    # ---------------------------------------------------------------- gaming / streams
    def run_gaming(self, source: dict, info: dict, sdir: Path, wav: Path) -> None:
        """Stream clips: find action from loudness, motion, chat and reactions; transcribe only what is needed."""
        o = self.opts
        private = bool(o.get("private"))
        dur = info["duration_s"]
        preset = o.get("length_preset") or "standard"
        want = int(o.get("max_clips") or 5)
        chat = next(iter(sorted(sdir.glob("*.live_chat.json"))), None)

        def _hype(p):
            energy = json.loads((sdir / "energy.json").read_text()) if (sdir / "energy.json").exists() else media.audio_energy(wav)
            (sdir / "energy.json").write_text(json.dumps(energy))
            p(0.2)
            mfile = sdir / "motion.json"
            if mfile.exists():
                motion = json.loads(mfile.read_text())
            else:
                motion = hype.motion_series(source["path"], dur).tolist()
                mfile.write_text(json.dumps(motion))
            p(0.9)
            return hype.hype_curve(energy, dur, source["path"], chat, motion=np.asarray(motion, dtype=np.float32))
        h0 = self.stage("hype", _hype, self.dir / "hype0.json", expect=max(10, dur / 120))
        self.stages["hype"]["count"] = len(hype.peaks(h0["hype"], 999))
        if h0.get("has_chat"):
            self.stages["hype"]["model"] = "loudness + motion + chat"

        lang_opt = o.get("language") or "auto"
        ranges = None
        if dur > LONG_STREAM_S:
            pk = hype.peaks(h0["hype"], min(60, max(15, 3 * want + 8)), min_gap=35, floor=0.3)
            span = max(LENGTH_PRESETS_MAX(preset), 30) + 20
            raw = sorted((max(0.0, t - span), min(dur, t + span)) for t, _ in pk)
            ranges = []
            for a, b in raw:
                if ranges and a <= ranges[-1][1] + 5:
                    ranges[-1] = (ranges[-1][0], max(ranges[-1][1], b))
                else:
                    ranges.append((a, b))
        tname = f"transcript_{lang_opt}" + ("_windows" if ranges else "") + ".json"
        tr = self.stage("transcribe", lambda p: asr.transcribe(wav, dur, lang_opt, private, p, ranges=ranges, allow_silent=True),
                        sdir / tname, expect=transcribe_x() * (sum(b - a for a, b in ranges) if ranges else dur))
        words, lang = tr["words"], tr["language"]
        db.update("sources", source["id"], language=lang)
        self.stages["transcribe"]["engine"] = tr["engine"] + (f" · {len(ranges)} windows" if ranges else "")

        def _cands(p):
            energy = json.loads((sdir / "energy.json").read_text())
            motion = np.asarray(json.loads((sdir / "motion.json").read_text()), dtype=np.float32)
            hd = hype.hype_curve(energy, dur, source["path"], chat, words=words, motion=motion)
            (self.dir / "hype.json").write_text(json.dumps(hd))
            pk = hype.peaks(hd["hype"], min(40, max(12, 3 * want)), min_gap=35)
            wins = hype.windows(pk, preset, dur, words)
            return analysis.gaming_candidates(wins, words, dur, cap=40)
        cands = self.stage("candidates", _cands, self.dir / "candidates.json")
        if not cands:
            raise RuntimeError("No action peaks were found in this video. Is it gameplay with sound?")
        self.stages["candidates"]["count"] = len(cands)
        hd = json.loads((self.dir / "hype.json").read_text())

        finalists = self.stage("prefilter", lambda p: {"finalists": sorted(sorted(cands, key=lambda c: -c["pre"])[:20], key=lambda c: c["start"])},
                               self.dir / "prefilter.json")["finalists"]
        self.stages["prefilter"]["model"] = "hype score"

        caption_lang = o.get("caption_lang") or lang
        if caption_lang == "source":
            caption_lang = lang

        def _director(p):
            self.estimate_from("director", 0.0, 60)
            try:
                clips, model = analysis.director_gaming(finalists, words, hd, lang, caption_lang, preset, o.get("topic"), private)
            except llm.LLMError as e:
                log.error("director failed on every model: %s", e)
                clips, model = analysis.heuristic_director(finalists), "heuristic (all models failed: %s)" % str(e)[:200]
            return {"model": model, "clips": [c.model_dump() for c in clips]}
        dres = self.stage("director", _director, self.dir / "director.json", expect=60)
        self.stages["director"]["model"] = dres["model"]

        def _rank(p):
            by_id = {c["id"]: c for c in finalists}
            results = []
            for raw in dres["clips"]:
                d = analysis.DirectorClip.model_validate(raw)
                cand = by_id.get(d.clip_id)
                if cand is None:
                    continue
                a, b = analysis.recut_time(d, cand, words, preset, dur)
                results.append({**raw, "start": a, "end": b, "peak": cand["peak"], "hype": cand["hype"],
                                "text": " ".join(w["text"] for w in words if a - 0.05 <= w["start"] and w["end"] <= b + 0.05)})
            return analysis.rank(results, want, veto=analysis.GAMING_VETO)
        ranked = self.stage("rank", _rank, self.dir / "ranked.json")
        self._finish(source, ranked, lang, caption_lang, private)


    def _finish(self, source: dict, ranked: list[dict], lang: str, caption_lang: str, private: bool) -> None:
        o = self.opts
        self._materialise(source, ranked, lang, caption_lang, private)

        clips = db.query("SELECT * FROM clips WHERE job_id=? ORDER BY rank", [self.id])
        self.begin("previews", expect=12 * len(clips) / PREVIEW_WORKERS)
        self._previews(clips)
        no_broll = self._broll([c["id"] for c in clips])
        self.end("previews")
        want = int(o.get("max_clips") or 5)
        msg = None
        if len(clips) < want:
            rejected = sum(1 for r in ranked if r["status"] == "rejected")
            msg = (f"Only {len(clips)} of {want} requested clips passed the quality rules "
                   f"({rejected} failed the hook/clarity veto, the rest were near-duplicates).")
        if no_broll:
            msg = f"{msg or ''} The clips are ready, but without B-roll: {no_broll}".strip()
        self._save(status="done", stage="done", progress=1.0, finished_at=db.now(), message=msg)

    def _broll(self, ids: list[str]) -> str | None:
        """Stock footage for new clips, when the switch is on. A problem here never costs the clips: it is returned as text."""
        if not self.opts.get("broll") or self.opts.get("content") == "gaming":
            return None
        from .. import broll
        self.note("live" if self.opts.get("live") else "previews", "Looking for B-roll")
        try:
            broll.add_to([c for i in ids if (c := db.get("clips", i))])
        except broll.BrollError as e:
            log.warning("no b-roll: %s", e)
            return str(e)
        except llm.LLMError as e:
            log.warning("no b-roll: %s", e)
            return "the AI models were busy. You can add it in the Studio."
        except Exception:
            log.exception("b-roll failed")
            return "something went wrong. You can add it in the Studio."
        return None

    def _previews(self, clips: list[dict]) -> None:
        """Render previews PREVIEW_WORKERS at a time. One bad cut never stops the rest."""
        done: dict[str, float] = {}
        lock = threading.Lock()

        def one(clip: dict) -> None:
            def prog(p: float) -> None:
                with lock:
                    done[clip["id"]] = p
                    total = sum(done.values()) / len(clips)
                self.progress("previews", total)
            if clip["preview_status"] != "ready":
                try:
                    do_preview(clip["id"], prog)
                except Exception:
                    pass      # the card shows it as failed
            prog(1.0)

        with ThreadPoolExecutor(PREVIEW_WORKERS) as pool:
            list(pool.map(one, clips))

    def _materialise(self, source: dict, ranked: list[dict], lang: str, caption_lang: str, private: bool, append: bool = False) -> None:
        """Write candidates and clips to the DB (skipped on resume if already there)."""
        if not append and db.query("SELECT id FROM candidates WHERE job_id=? LIMIT 1", [self.id]):
            return
        o = self.opts
        style = o.get("caption_style") or "bold_pop"
        gaming = o.get("content") == "gaming"
        words = load_words(source["id"])
        winners = []
        for r in ranked:
            cid = db.new_id("cand")
            db.insert("candidates", {
                "id": cid, "job_id": self.id, "start": r["start"], "end": r["end"], "scores": r["scores"], "total": r["total"],
                "confidence": r.get("confidence"), "why": r.get("why"), "risks": (r.get("risks") or []) + [f"veto: {v}" for v in r.get("veto", [])],
                "hook_line": r.get("hook_line"), "title": r.get("suggested_title"), "on_screen_hook_text": r.get("on_screen_hook_text"),
                "hashtags": r.get("hashtags"), "keywords": r.get("keywords"), "platform_fit": r.get("platform_fit"),
                "rank": r.get("rank"), "status": r["status"]})
            if r.get("rank"):
                winners.append((cid, r))
        translations: dict[str, list[dict]] = {}
        if caption_lang != lang and winners:
            phrase_sets, phrase_times = {}, {}
            for cid, r in winners:
                kept, tl = captions.build_timeline(words, r["start"], r["end"], {}, source["duration_s"])
                ph = captions.phrase_chunks(kept, {}, tl)
                phrase_sets[cid] = [" ".join(w["text"] for w in c["words"]) for c in ph]
                phrase_times[cid] = [(c["start"], c["end"]) for c in ph]
            try:
                tr = analysis.translate_phrases(phrase_sets, lang, caption_lang, private)
                for cid, texts in tr.items():
                    translations[cid] = [{"start": a, "end": b, "text": t} for (a, b), t in zip(phrase_times[cid], texts)]
            except llm.LLMError as e:
                log.error("translation failed, keeping source-language captions: %s", e)
        from .. import brands
        brand = brands.default()
        for cid, r in sorted(winners, key=lambda x: x[1]["rank"]):
            translated = translations.get(cid)
            edits = {"deleted": [], "text": {}, "toggles": dict(GAMING_TOGGLES) if gaming else {}, "layout": "auto",
                     "crop_x": None, "hook_text": None, "translated": translated, **({"content": "gaming"} if gaming else {})}
            clip_style = style
            if brand:          # the default brand's logo, caption look and grade
                edits, clip_style = brands.apply_edits(brand, edits)
            db.insert("clips", {
                "id": db.new_id("clip"), "job_id": self.id, "candidate_id": cid, "source_id": source["id"],
                "start": r["start"], "end": r["end"], "caption_style": clip_style,
                "caption_lang": caption_lang if (translated or caption_lang == lang) else lang,
                "edits": edits,
                "layout": {}, "status": "active", "preview_status": "pending", "rank": r["rank"],
                "meta": {"title": r.get("suggested_title"), "hook_line": r.get("hook_line"),
                         "on_screen_hook_text": r.get("on_screen_hook_text"), "hashtags": r.get("hashtags") or [],
                         "keywords": r.get("keywords") or [], "scores": r["scores"], "total": r["total"],
                         "confidence": r.get("confidence"), "why": r.get("why"), "risks": r.get("risks") or [],
                         "platform_fit": r.get("platform_fit"), "source_lang": lang}})

    def run_moments(self, source: dict) -> None:
        """Cut every moment the video model found, as-is: no scoring, no captions, no polish.
        Clips show up first; the transcript is made afterwards so captions can be switched on later."""
        sdir = source_dir(source["id"])
        o = self.opts
        self.stages = {s: self.stages.get(s, {"status": "pending", "progress": 0}) for s in MOMENT_STAGES}
        self._save(status="running", error=None, message=None)
        info = self.stage("probe", lambda p: media.probe(source["path"]), sdir / "probe.json")
        db.update("sources", source["id"], duration_s=info["duration_s"], fps=info["fps"], width=info["width"], height=info["height"])
        source.update(info)
        lang = source.get("language") if source.get("language") in ("en", "el") else None

        moments = sorted(source.get("moments") or [], key=lambda m: m["start"])
        usable = [m for m in moments if m["end"] - m["start"] >= 1 and m["end"] <= info["duration_s"] + 1]
        if not db.query("SELECT id FROM clips WHERE job_id=? LIMIT 1", [self.id]):
            for n, m in enumerate(usable, 1):
                db.insert("clips", {
                    "id": db.new_id("clip"), "job_id": self.id, "candidate_id": None, "source_id": source["id"],
                    "start": max(0.0, float(m["start"])), "end": min(info["duration_s"], float(m["end"])),
                    "caption_style": o.get("caption_style") or "bold_pop", "caption_lang": lang or "en",
                    "edits": {"deleted": [], "text": {}, "toggles": dict(RAW_TOGGLES), "layout": "auto", "crop_x": None,
                              "hook_text": None, "translated": None},
                    "layout": {}, "status": "active", "preview_status": "pending", "rank": n,
                    "meta": {"title": m.get("reason") or f"Moment {n}", "why": m.get("reason") or "", "hook_line": "",
                             "hashtags": [], "keywords": [], "risks": [], "source_lang": lang, "raw": True}})
        clips = db.query("SELECT * FROM clips WHERE job_id=? ORDER BY rank", [self.id])
        if not clips:
            raise RuntimeError("None of the analysed moments fit inside this file. It may not be the same video.")

        self.begin("previews", expect=12 * len(clips) / PREVIEW_WORKERS)
        self._previews(clips)
        self.end("previews")
        self.stages["previews"]["count"] = len(clips)
        self._save()

        if not info["has_audio"]:
            self.stages["audio"]["status"] = self.stages["transcribe"]["status"] = "done"
        else:
            wav = sdir / "audio.wav"
            self.stage("audio", lambda p: (wav.exists() or media.extract_audio(source["path"], wav)) and None)
            lang_opt = o.get("language") or "auto"
            tr = self.stage("transcribe", lambda p: asr.transcribe(wav, info["duration_s"], lang_opt, bool(o.get("private")), p),
                            sdir / f"transcript_{lang_opt}.json", expect=transcribe_x() * info["duration_s"])
            self.stages["transcribe"]["engine"] = tr["engine"]
            db.update("sources", source["id"], language=tr["language"])
            for clip in clips:
                db.update("clips", clip["id"], caption_lang=tr["language"], meta={**clip["meta"], "source_lang": tr["language"]})
        dropped = len(moments) - len(usable)
        self._save(status="done", stage="done", progress=1.0, finished_at=db.now(),
                   message=f"{dropped} moment(s) were skipped because their timestamps fall outside this file." if dropped else None)



PREVIEW_WORKERS = 2   # ffmpeg + face analysis per clip; two at a time keeps the Mac responsive


_clip_locks: dict[str, threading.Lock] = {}
_clip_locks_guard = threading.Lock()


def do_preview(clip_id: str, progress=lambda p: None) -> None:
    """One render per clip at a time: two writers on the same files corrupt the preview."""
    with _clip_locks_guard:
        lock = _clip_locks.setdefault(clip_id, threading.Lock())
    with lock:
        _do_preview(clip_id, progress)


def _do_preview(clip_id: str, progress) -> None:
    clip = db.get("clips", clip_id)
    source = db.get("sources", clip["source_id"])
    db.update("clips", clip_id, preview_status="rendering")
    try:
        res = render.render_preview(source, clip, CLIPS / clip_id, progress)
        changes = {}
        edits = (db.get("clips", clip_id) or clip).get("edits") or {}          # may have been edited while this rendered
        if res.get("place") != edits.get("place"):
            changes["edits"] = {**edits, "place": res.get("place")}
        if res["layout"]["mode"] == "stream" and not edits.get("cap"):
            # stream layout: captions sit on the seam between facecam and gameplay, the hook over the gameplay
            seam = render.STREAM_CAM_FRAC
            changes["edits"] = {**edits, "cap": {"y": round(seam + 0.02, 3), "x": 0.5, "hook_y": 0.62, "hook_x": 0.5}}
        db.update("clips", clip_id, preview_status="ready", preview_start=res["preview_start"],
                  preview_end=res["preview_end"], layout=res["layout"], **changes)
    except Exception as e:
        log.error("preview %s failed: %s", clip_id, e)
        db.update("clips", clip_id, preview_status="failed")
        raise


def do_render(render_id: str) -> None:
    r = db.get("renders", render_id)
    clip = db.get("clips", r["clip_id"])
    source = db.get("sources", clip["source_id"])
    words = load_words(source["id"])
    db.update("renders", render_id, status="rendering", progress=0.0)
    try:
        opts = json.loads(r.get("preset") or "{}")
    except ValueError:
        opts = {}
    t = time.time()
    folder = CLIPS / clip["id"] / "renders" / render_id
    out = render.render_final(source, clip, words, folder,
                              lambda p: db.update("renders", render_id, progress=round(p, 3)), opts)
    log.info("render %s: %.1fs clip in %.1fs", render_id, out["duration_s"], time.time() - t)
    saved_to = None
    export_dir = get_settings().get("export_dir")
    if export_dir and Path(export_dir).is_dir():
        # Copy the video (and its subtitles) into the folder the user picked, never overwriting.
        target = Path(export_dir) / f"{out['slug']}.{out['ext']}"
        n = 2
        while target.exists():
            target = Path(export_dir) / f"{out['slug']}_{n}.{out['ext']}"
            n += 1
        shutil.copy2(out["path"], target)
        if out["has_captions"]:
            shutil.copy2(folder / "captions.srt", target.with_suffix(".srt"))
        saved_to = str(target)
    db.update("renders", render_id, status="done", progress=1.0, path=out["path"], kit_path=out["kit_path"],
              duration_s=out["duration_s"], size_bytes=out["size_bytes"], saved_to=saved_to)


# ---------------------------------------------------------------- live streams

LIVE_BLOCK_S = 600.0       # analyse every 10 minutes: each block costs one AI request, and free keys have few per day
LIVE_CATCH_UP_S = 1800.0   # bigger blocks while working through what was streamed before we joined
LIVE_LEAD_S = 90.0         # look back into the previous block, so a moment on the border is not lost
LIVE_EDGE_S = 4.0          # a moment this close to the end of a block may still be going on
LIVE_TAIL_S = 900.0        # after Stop, finish what was recorded but not analysed only when it is this short
LIVE_MIN_SCORE = 65.0      # nobody picks from a long list here: only make clips that are clearly good
_live: dict[str, live.Recorder] = {}
_heavy = threading.Lock()  # speech recognition and ffmpeg need the whole machine: one analysis at a time


def stop_live(job_id: str) -> bool:
    rec = _live.get(job_id)
    if rec:
        rec.stop()
    return rec is not None


def next_block(done: float, have: float, recording: bool, stopped: bool) -> tuple[float, float] | None:
    """The next stretch of a live recording to analyse, or None when there is nothing (more) to do yet."""
    left = have - done
    if recording:
        return (done, min(have, done + (LIVE_BLOCK_S if done == 0 else LIVE_CATCH_UP_S))) if left >= LIVE_BLOCK_S else None
    if left < 20 or (stopped and left > LIVE_TAIL_S):
        return None
    return done, min(have, done + LIVE_CATCH_UP_S)


def merge_words(old: list[dict], new: list[dict], seam: float) -> list[dict]:
    """Join two transcripts that overlap: old words before the seam, new ones after it, numbered in order."""
    out = [w for w in old if w["start"] < seam] + [w for w in new if w["start"] >= seam]
    return [{**w, "i": i} for i, w in enumerate(out)]


class LiveRun(JobRun):
    """Watch a stream: one thread records, this one analyses it block by block and makes clips as it goes."""

    def progress(self, name: str, p: float) -> None:
        pass      # there is no end to count towards

    def note(self, name: str, msg: str) -> None:
        self._set(note=msg[:140])

    def _set(self, **kv) -> None:
        with self._lock:
            self.stages["live"].update(kv)
        self._save()

    def run(self) -> None:
        source = db.get("sources", self.job["source_id"])
        self.sdir = source_dir(source["id"])
        prev = self.stages.get("live") or {}
        self.stages = {"live": {"status": "running", "progress": 0, "started_at": prev.get("started_at") or round(time.time(), 1),
                                "state": "opening", "analysed": prev.get("analysed", 0.0), "recorded": prev.get("recorded", 0.0)}}
        self._save(status="running", stage="live", error=None, message=None)
        rec = live.Recorder(source["youtube_url"], self.sdir / "live", self.opts.get("live_from") != "now")
        _live[self.id] = rec
        try:
            if not rec.load():
                rec.start()
                db.update("sources", source["id"], name=re.sub(r" \d{4}-\d\d-\d\d \d\d:\d\d$", "", rec.info.get("title") or source["name"]))
                self._set(state="recording", no_past=bool(rec.info.get("no_past")))
            self._watch(source, rec)
        finally:
            rec.stop()
            _live.pop(self.id, None)

    def _beat(self, source: dict, rec: live.Recorder) -> None:
        """Keep the length and the numbers on screen current while a block is being analysed."""
        while self.id in _live:
            have = rec.duration
            if have and have != source.get("duration_s"):
                if not source.get("path"):
                    info = media.probe(self.sdir / "live" / rec.pieces[0]["file"])
                    first = {"path": str(rec.path), "fps": info["fps"], "width": info["width"], "height": info["height"]}
                    db.update("sources", source["id"], **first)
                    source.update(first)
                db.update("sources", source["id"], duration_s=have)
                source["duration_s"] = have
            size = sum((self.sdir / "live" / p["file"]).stat().st_size for p in list(rec.pieces))
            self._set(recorded=round(have, 1), bytes=size, disk_free=shutil.disk_usage(self.sdir).free, behind=round(rec.behind), recording=rec.running, stopping=rec._stop.is_set())
            time.sleep(2)

    def _watch(self, source: dict, rec: live.Recorder) -> None:
        threading.Thread(target=self._beat, args=(source, rec), daemon=True, name=f"beat-{self.id}").start()
        done = float(self.stages["live"]["analysed"])
        failures = 0
        while True:
            recording = rec.running
            stopped = rec._stop.is_set() or rec.reason == "interrupted"
            if stopped and recording:          # the recorder is writing its last piece
                time.sleep(0.5)
                continue
            block = next_block(done, rec.duration, recording, stopped)
            if block is None or not source.get("path"):
                if not recording and (block is None or not rec.pieces):
                    break
                time.sleep(1)
                continue
            self._set(state="waiting")
            with _heavy:
                try:
                    self._block(source, rec, *block, final=not recording and block[1] >= rec.duration - 1)
                    failures = 0
                except Exception as e:         # one bad block must not end hours of recording
                    failures += 1
                    log.error("live block %s failed: %s\n%s", block, e, traceback.format_exc())
                    if failures >= 3:
                        raise
            done = block[1]
            self._set(state="recording" if rec.running else "finishing", analysed=round(done, 1), note=None)
        if rec.reason == "error" and not rec.pieces:
            raise live.LiveError(rec.error or "The stream could not be recorded.")
        clips = db.query("SELECT * FROM clips WHERE job_id=? AND preview_status!='ready'", [self.id])
        if clips:
            self._previews(clips)
        (self.sdir / "live" / "window.wav").unlink(missing_ok=True)
        self.stages["live"].update(status="done", progress=1.0, state="done", recorded=round(rec.duration, 1),
                                   recording=False, seconds=round(time.time() - self.stages["live"]["started_at"], 1))
        code = {"disk": "live_disk", "limit": "live_limit", "error": "live_error", "interrupted": "live_interrupted"}.get(rec.reason)
        if not code and rec.reason == "stopped" and rec.duration - done > 60:
            code = "live_partial"
        _live.pop(self.id, None)
        db.update("sources", source["id"], duration_s=rec.duration or None)
        self._save(status="done", stage="done", progress=1.0, finished_at=db.now(), message=code)

    def _block(self, source: dict, rec: live.Recorder, a: float, b: float, final: bool) -> None:
        o = self.opts
        private, preset = bool(o.get("private")), o.get("length_preset") or "standard"
        gaming = o.get("content") == "gaming"
        path, off, dur = rec.window(max(0.0, a - LIVE_LEAD_S), b)
        src = str(path)
        log.info("job %s live block %.0f-%.0f s", self.id, a, b)
        self._set(state="listening", block=[round(a), round(b)])
        wav = self.sdir / "live" / "window.wav"
        media.extract_audio(src, wav)
        energy = media.audio_energy(wav)

        tfile = self.sdir / "transcript_live.json"
        old = json.loads(tfile.read_text()) if tfile.exists() else {"words": [], "language": None}
        try:
            tr = asr.transcribe(wav, dur, old["language"] or o.get("language") or "auto", private, allow_silent=True)
        except asr.UnsupportedLanguage:        # a song or a foreign guest: nothing to caption in this block
            tr = {"engine": "", "language": old["language"] or "en", "words": []}
        words = tr["words"]
        lang = tr["language"]
        shifted = [{**w, "start": round(w["start"] + off, 3), "end": round(w["end"] + off, 3)} for w in words]
        merged = merge_words(old["words"], shifted, max(off, a - LIVE_EDGE_S))      # clips end before this: their words keep their numbers
        tfile.write_text(json.dumps({"engine": tr["engine"], "language": lang if len(words) >= 20 else old["language"], "words": merged},
                                    ensure_ascii=False))
        db.update("sources", source["id"], language=lang)

        self._set(state="thinking")
        sents: list[dict] = []
        hd: dict = {}
        if gaming:
            hd = hype.hype_curve(energy, dur, src, None, words=words, motion=hype.motion_series(src, dur))
            pk = hype.peaks(hd["hype"], max(6, int(dur / 60)), min_gap=35)
            cands = analysis.gaming_candidates(hype.windows(pk, preset, dur, words), words, dur, cap=60)
        else:
            sents = analysis.split_sentences(words) if len(words) >= 8 else []
            cands = analysis.generate_candidates(sents, energy, preset, dur, None) if sents else []
            for c in cands:
                c["pre"] = analysis._heuristic(c, energy)
        mine = db.query("SELECT start, end FROM clips WHERE job_id=?", [self.id])
        finalists = pick_live(cands, off, a, dur, final, mine, keep=max(6, min(20, round((b - a) / 90))))
        if not finalists:
            return

        caption_lang = o.get("caption_lang") or lang
        caption_lang = lang if caption_lang == "source" else caption_lang
        llm.set_status(lambda m: self.note("live", m))
        ai = True
        try:
            if gaming:
                clips, _ = analysis.director_gaming(finalists, words, hd, lang, caption_lang, preset, o.get("topic"), private)
            else:
                vis = media.quick_visuals(src, {c["id"]: (c["start"], c["end"]) for c in finalists})
                clips, _ = analysis.director(finalists, sents, words, energy, vis, lang, caption_lang, preset, o.get("topic"), private)
        except llm.LLMError as e:
            log.error("live director failed on every model: %s", e)
            clips, ai = analysis.heuristic_director(finalists), False
        finally:
            llm.set_status(None)
        by_id = {c["id"]: c for c in finalists}
        results = []
        for d in clips:
            cand = by_id.get(d.clip_id)
            if cand is None:
                continue
            if gaming:
                s, e = analysis.recut_time(d, cand, words, preset, dur)
            else:
                s, e, _, _ = analysis.recut(d, cand, sents, words, preset)
            results.append({**d.model_dump(), "start": round(s + off, 3), "end": round(e + off, 3),
                            "text": " ".join(w["text"] for w in words if s - 0.05 <= w["start"] and w["end"] <= e + 0.05)})
        top = max(1, math.ceil((b - a) / LIVE_BLOCK_S * 2)) if ai else 1
        ranked = analysis.rank(results, top, **({"veto": analysis.GAMING_VETO} if gaming else {}))
        for r in ranked:
            if ai and r.get("rank") and r["total"] < LIVE_MIN_SCORE:
                r["status"] = "below_cut"
                del r["rank"]
        self._materialise(source, ranked, lang, caption_lang, private, append=True)
        everyone = db.query("SELECT id, meta FROM clips WHERE job_id=?", [self.id])
        for n, c in enumerate(sorted(everyone, key=lambda c: -(c["meta"].get("total") or 0)), 1):
            db.update("clips", c["id"], rank=n)
        fresh = db.query("SELECT * FROM clips WHERE job_id=? AND preview_status='pending'", [self.id])
        if fresh:
            self._set(state="cutting", note=None)
            self._previews(fresh)
            self._broll([c["id"] for c in fresh])


def pick_live(cands: list[dict], off: float, since: float, dur: float, final: bool, taken: list[dict], keep: int) -> list[dict]:
    """Candidates of one live block worth an AI look: finished, not seen in the previous block, not already a clip."""
    out: list[dict] = []
    for c in sorted(cands, key=lambda c: -c["pre"]):
        if not final and c["end"] > dur - LIVE_EDGE_S:             # may still be going on: the next block sees all of it
            continue
        if since > 0 and c["end"] + off <= since - LIVE_EDGE_S:    # the previous block had its chance with this one
            continue
        s, e = c["start"] + off, c["end"] + off
        if any(min(e, t["end"]) - max(s, t["start"]) > 0.3 * (e - s) for t in taken):
            continue
        if all(analysis._iou(c, p) < 0.5 for p in out):
            out.append(c)
        if len(out) >= keep:
            break
    return sorted(out, key=lambda c: c["start"])


def _run_one(kind: str, id_: str) -> None:
    try:
        if kind == "job":
            job = db.get("jobs", id_)
            if job and job["status"] in ("queued", "running"):
                if (job.get("options") or {}).get("live"):
                    LiveRun(job).run()
                else:
                    with _heavy:
                        JobRun(job).run()
        elif kind == "preview":
            do_preview(id_)
        elif kind == "render":
            do_render(id_)
    except Exception as e:
        log.error("%s %s failed: %s\n%s", kind, id_, e, traceback.format_exc())
        msg = str(e)[:800]
        if kind == "job":
            code = "no_speech" if isinstance(e, asr.NoSpeech) else "unsupported_language" if isinstance(e, asr.UnsupportedLanguage) else "error"
            job = db.get("jobs", id_) or {}
            stages = job.get("stages") or {}
            for s in stages.values():
                if s.get("status") == "running":
                    s["status"] = "failed"
            db.update("jobs", id_, status="failed", error=msg, message=code, stages=stages, finished_at=db.now())
        elif kind == "render":
            db.update("renders", id_, status="failed", error=msg)


def _worker(q: "queue.Queue[tuple[str, str]]") -> None:
    while True:
        _run_one(*q.get())
        q.task_done()


def start() -> None:
    threading.Thread(target=_worker, args=(_jobs_q,), daemon=True, name="analysis-worker").start()
    threading.Thread(target=_worker, args=(_media_q,), daemon=True, name="render-worker").start()
    # Resume anything that was interrupted by a restart.
    for j in db.query("SELECT id FROM jobs WHERE status IN ('queued','running') ORDER BY created_at"):
        enqueue("job", j["id"])
    for r in db.query("SELECT id FROM renders WHERE status IN ('queued','rendering') ORDER BY created_at"):
        enqueue("render", r["id"])
    # (clips of a job being resumed are re-rendered by that job itself)
    for c in db.query("SELECT c.id FROM clips c JOIN jobs j ON j.id = c.job_id WHERE c.preview_status='rendering' "
                      "AND j.status NOT IN ('queued','running')"):
        enqueue("preview", c["id"])
