"""Videos from a script: a narrator reads it, every few seconds get stock footage that fits the words, and the result is
an ordinary project with one clip, so captions, Studio, export and posting work as for any other.

Files in the source's folder: voice.wav, transcript_<lang>.json, plan.json (scenes and search words) and scenes/<n>.mp4,
.jpg and .json (the footage in use). source.mp4 is put together from them and is what the rest of the app sees.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel

from . import brands, broll, db, llm, studio, voice
from .greek import ends_sentence
from .pipeline import asr, captions, media, runner
from .settings import CLIPS, FFMPEG

log = logging.getLogger("script")
STAGES = ["voice", "scenes", "footage", "previews"]
FPS = 30
MIN_S, COMMA_S, MAX_S = 2.0, 3.0, 5.5       # a picture stays this long: cut at a sentence, at a comma, anywhere
TAIL_S = 0.6                               # after the last word
MUSIC_VOLUME = 0.12
WORKERS = 3
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


class ScriptError(RuntimeError):
    pass


def language_of(script: str) -> str:
    """Only Greek and English have captions; everything in Latin letters is read as English."""
    return "el" if asr.guess_language(script) == "el" else "en"


# ------------------------------------------------------------------ writing one

class Draft(BaseModel):
    script: str


DRAFT_SYSTEM = """You write scripts for short vertical videos (TikTok, YouTube Shorts, Reels) that one narrator reads aloud over stock footage.

Open with a line that makes a stranger want the next one: a surprising fact, a question or a problem they know. Then make one point and end on its payoff, not on a summary or a request to follow. Short spoken sentences, concrete words, things a camera can film. State only facts you are sure of; leave out exact numbers, quotes and dates you would have to guess.

The script is read as it is, so it contains only the words to say: no title, headings, scene directions, emoji or hashtags.

Return JSON only: {"script":"..."}"""


def draft(topic: str, lang: str, length: int) -> str:
    """A script about a topic, about `length` seconds long when read."""
    user = f"Topic: {topic}\nLanguage: {'Greek' if lang == 'el' else 'English'}\nLength: about {round(length * 2.7)} words"
    out, _ = llm.call_json("script", DRAFT_SYSTEM, user, Draft, max_tokens=6000)
    text = voice.clean_script(out.script)[: voice.MAX_CHARS]
    if len(voice.tokens(text)) < 5:
        raise llm.LLMError("empty script")
    return text


# ------------------------------------------------------------------ scenes

def split_scenes(words: list[dict], duration: float) -> list[dict]:
    """Cut the narration into pictures. Times are whole frames and leave no gaps."""
    groups: list[list[dict]] = [[]]
    for w, nxt in zip(words, words[1:] + [None]):
        cur = groups[-1]
        cur.append(w)
        if nxt is None:
            break
        length = nxt["start"] - cur[0]["start"]
        if (length >= MIN_S and ends_sentence(w["text"])) or (length >= COMMA_S and re.search(r"[,;:·–—]$", w["text"])) \
                or nxt["end"] - cur[0]["start"] > MAX_S:
            groups.append([])
    if len(groups) > 1 and duration - groups[-1][0]["start"] < MIN_S:       # no flash of a picture at the end
        last = groups.pop()
        groups[-1] += last
    marks = [0] + [round(g[0]["start"] * FPS) for g in groups[1:]] + [round(duration * FPS)]
    return [{"n": n, "start": a / FPS, "end": b / FPS, "frames": b - a, "text": " ".join(w["text"] for w in g)}
            for n, (g, a, b) in enumerate(zip(groups, marks, marks[1:]))]


class SceneWords(BaseModel):
    n: int
    queries: list[str]


class Plan(BaseModel):
    title: str
    on_screen_hook_text: str = ""
    hashtags: list[str] = []
    keywords: list[str] = []
    general_query: str
    scenes: list[SceneWords]


PLAN_SYSTEM = """You choose the footage for a narrated short vertical video. The whole picture is stock video from Pexels; the viewer hears the narrator and sees captions.

You get the script cut into numbered scenes. For every scene give 3 searches, best first, for a stock video library: 2-4 English words that describe a scene a camera can film, such as "pouring coffee cafe" or "tired man office night". Follow the meaning of the whole script: when a line is abstract, choose the person, place or action it is about. Neighbouring scenes should look different, and the same person or place can return when the story does. No names of people, brands or products, and no text on screen.

Also give:
- general_query: one search that suits any scene of this video
- title: for the post, in the script's language, under 70 characters
- on_screen_hook_text: a headline for the first 3 seconds, in the script's language, 3-7 words; it makes people stay and does not repeat the first line word for word
- hashtags: 4-6, starting with #
- keywords: up to 8 single words from the script worth highlighting in the captions

Return JSON only: {"title":"...","on_screen_hook_text":"...","hashtags":["#..."],"keywords":["..."],"general_query":"...","scenes":[{"n":0,"queries":["...","...","..."]}]}"""


def _query(q: str) -> str:
    return " ".join(re.sub(r"[^\w\s\-]", " ", q or "").split()[:6])


def plan(scenes: list[dict], lang: str) -> dict:
    user = f"Language: {'Greek' if lang == 'el' else 'English'}\n\n" + "\n".join(f"{s['n']} ({s['end'] - s['start']:.1f} s): {s['text']}" for s in scenes)
    out, model = llm.call_json("script", PLAN_SYSTEM, user, Plan, max_tokens=12000)
    by_n = {s.n: s.queries for s in out.scenes}
    general = _query(out.general_query)
    for s in scenes:
        s["queries"] = list(dict.fromkeys(q for q in [*map(_query, by_n.get(s["n"], [])[:4]), general] if q))
    tags = ["#" + t.lstrip("#").replace(" ", "") for t in out.hashtags if t.strip("# ")]
    return {"scenes": scenes, "model": model, "title": out.title.strip()[:100], "hook": out.on_screen_hook_text.strip()[:80],
            "hashtags": tags[:8], "keywords": out.keywords[:8]}


# ------------------------------------------------------------------ footage

def _state(sdir: Path, n: int) -> dict | None:
    f = sdir / "scenes" / f"{n}.json"
    return json.loads(f.read_text()) if f.exists() and f.with_suffix(".mp4").exists() else None


def _encode(sdir: Path, scene: dict, src: Path | None, skip: float) -> None:
    """The scene as exactly `frames` frames of 1080x1920. Every scene must come out with the same stream settings, colour tags
    included: they are joined without re-encoding, and an export stops short where the settings of its video change."""
    out = sdir / "scenes" / f"{scene['n']}.mp4"
    tmp = out.with_suffix(".tmp.mp4")
    inp = ["-ss", f"{skip:.2f}", "-i", str(src)] if src else ["-f", "lavfi", "-i", f"gradients=s=1080x1920:c0=0x1b2030:c1=0x3a2f55:n=2:speed=0.01:r={FPS}"]
    media.run([FFMPEG, "-y", "-v", "error", "-nostdin", *inp, "-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-vf",
               f"fps={FPS},scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos:out_color_matrix=bt709:out_range=tv,crop=1080:1920,setsar=1,"
               "tpad=stop_mode=clone:stop_duration=30,format=yuv420p,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
               "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", "-frames:v", str(scene["frames"]), "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "18", "-video_track_timescale", "15360", str(tmp)])
    media.grab_frame(tmp, min(1.0, scene["frames"] / FPS / 2), out.with_suffix(".jpg"), width=270)
    tmp.replace(out)


def _shoot(sdir: Path, scene: dict, found: tuple[str, dict] | None) -> None:
    """Download what was found for a scene and cut it to length. Without footage the scene gets a plain moving background."""
    part, skip = None, 0.0
    if found:
        query, video = found
        part = sdir / "scenes" / f"{uuid.uuid4().hex[:8]}.part"
        skip = min(1.0, max(0.0, (video.get("duration") or 0) - scene["frames"] / FPS - 0.3))      # first moments are often a camera settling
    try:
        if found:
            try:
                broll.download(video, part)
                _encode(sdir, scene, part, skip)
            except (broll.BrollError, media.MediaError) as e:
                log.warning("scene %d, video %s: %s", scene["n"], video["id"], e)
                found = None
        if not found:
            _encode(sdir, scene, None, 0)
    finally:
        if part:
            part.unlink(missing_ok=True)
    old = _state(sdir, scene["n"]) or {}
    info = {"query": found[0], "video": {"id": video["id"], "by": (video.get("user") or {}).get("name"), "url": video.get("url")}} if found \
        else {"query": (scene.get("queries") or [""])[0], "video": None}
    seen = [*(old.get("seen") or []), *([video["id"]] if found else [])]
    (sdir / "scenes" / f"{scene['n']}.json").write_text(json.dumps({**info, "seen": seen, "v": old.get("v", 0) + 1}, ensure_ascii=False))


def _find(queries: list[str], length: float, used: set[int]) -> tuple[str, dict] | None:
    for q in queries:
        v = broll.search(q, length, used)
        if v:
            used.add(v["id"])
            return q, v
    return None


def _footage(sdir: Path, scenes: list[dict], progress) -> None:
    (sdir / "scenes").mkdir(exist_ok=True)
    have = {s["n"]: st for s in scenes if (st := _state(sdir, s["n"]))}        # done before a restart
    used = {i for st in have.values() for i in st["seen"]}
    todo = [s for s in scenes if s["n"] not in have]
    done = len(have)
    with ThreadPoolExecutor(WORKERS) as pool:
        # searching one by one keeps two scenes from picking the same video
        jobs = [pool.submit(_shoot, sdir, s, _find(s["queries"], s["frames"] / FPS, used)) for s in todo]
        for j in jobs:
            j.result()
            done += 1
            progress(0.95 * done / len(scenes))
    _compose(sdir, scenes)


def _compose(sdir: Path, scenes: list[dict]) -> Path:
    """Join the scenes under the narration. Replaced in one step, so a preview never reads half a file."""
    out, tmp, lst = sdir / "source.mp4", sdir / "source.tmp.mp4", sdir / "scenes" / "list.txt"
    lst.write_text("".join(f"file '{s['n']}.mp4'\n" for s in scenes))
    media.run([FFMPEG, "-y", "-v", "error", "-nostdin", "-f", "concat", "-i", str(lst), "-i", str(sdir / "voice.wav"), "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-af", "apad", "-c:a", "aac", "-b:a", "192k", "-t", f"{sum(s['frames'] for s in scenes) / FPS:.3f}",
               "-movflags", "+faststart", str(tmp)])
    tmp.replace(out)
    return out


# ------------------------------------------------------------------ the job

def music_layers(asset: dict, total: float) -> list[dict]:
    """The song under the whole video, repeated when it is shorter."""
    length = asset.get("duration_s") or 0
    out, t = [], 0.0
    while length > 1 and t < total - 0.5 and len(out) < studio.MAX_AUDIO:
        dur = min(length, total - t)
        out.append({"id": uuid.uuid4().hex[:10], "asset": asset["id"], "start": round(t, 3), "in": 0, "dur": round(dur, 3), "volume": MUSIC_VOLUME,
                    "fade_in": 0.5 if not t else 0, "fade_out": 1.5 if t + dur >= total - 0.01 else 0, "track": 0})
        t += dur
    return out


def create(text: str, voice_id: str, speed: float = 1.0, style: str = "bold_pop", music: str | None = None) -> dict:
    text = voice.clean_script(text)
    n = len(voice.tokens(text))
    if n < 5:
        raise ScriptError("Write at least one full sentence.")
    if len(text) > voice.MAX_CHARS:
        raise ScriptError(f"The script is too long: {len(text)} characters, up to {voice.MAX_CHARS} fit in a Short.")
    if not broll.ready():
        raise ScriptError("Add a free Pexels key in Settings first: the footage comes from there.")
    if music and not any(a["id"] == music and a["kind"] == "audio" for a in studio.list_assets()):
        raise ScriptError("The music file was not found. Pick it again.")
    lang = language_of(text)
    voice.check(voice_id, lang)
    sid = db.new_id("src")
    name = " ".join(voice.tokens(text)[:8]).rstrip(".,;:·!")
    db.insert("sources", {"id": sid, "origin": "script", "name": name[:80], "language": lang, "rights_attested_at": db.now(), "created_at": db.now()})
    return runner.create_job(sid, {"mode": "script", "script": text, "voice": voice_id, "speed": max(0.8, min(1.4, speed)), "music": music,
                                   "caption_style": style if style in captions.STYLES else "bold_pop"})


def run_job(job: "runner.JobRun", source: dict) -> None:
    sdir, o, lang = runner.source_dir(source["id"]), job.opts, source["language"]
    job.stages = {s: job.stages.get(s, {"status": "pending", "progress": 0}) for s in STAGES}
    job._save(status="running", error=None, message=None)

    tr = job.stage("voice", lambda p: voice.narrate(o["script"], o["voice"], lang, sdir / "voice.wav", o.get("speed") or 1.0, lambda m: job.note("voice", m)),
                   sdir / f"transcript_{lang}.json", expect=12 + len(o["script"]) / 40)
    job.stages["voice"]["engine"] = tr["engine"]
    total = tr["duration"] + TAIL_S

    pl = job.stage("scenes", lambda p: plan(split_scenes(tr["words"], total), lang), sdir / "plan.json", expect=15)
    scenes = pl["scenes"]
    job.stages["scenes"].update(model=pl["model"], count=len(scenes))
    job.stage("footage", lambda p: _footage(sdir, scenes, p))

    info = media.probe(sdir / "source.mp4")
    db.update("sources", source["id"], path=str(sdir / "source.mp4"), name=pl["title"] or source["name"], duration_s=info["duration_s"],
              fps=info["fps"], width=info["width"], height=info["height"])
    if not db.query("SELECT id FROM clips WHERE job_id=? LIMIT 1", [job.id]):
        edits = {"deleted": [], "text": {}, "toggles": {"silence_trim": False, "filler_trim": False, "punch_in": False}, "layout": "auto",
                 "crop_x": None, "hook_text": None, "translated": None}
        style = o.get("caption_style") or "bold_pop"
        if brand := brands.default():
            edits, style = brands.apply_edits(brand, edits)
        song = next((a for a in studio.list_assets() if a["id"] == o.get("music")), None)
        if song:
            edits["studio"] = studio.clean_doc({"pieces": None, "volume": 1, "layers": [], "audio": music_layers(song, info["duration_s"])},
                                               0, info["duration_s"], captions.FONTS)
        db.insert("clips", {
            "id": db.new_id("clip"), "job_id": job.id, "candidate_id": None, "source_id": source["id"], "start": 0.0, "end": info["duration_s"],
            "caption_style": style, "caption_lang": lang, "edits": edits, "layout": {}, "status": "active", "preview_status": "pending", "rank": 1,
            "meta": {"title": pl["title"], "hook_line": scenes[0]["text"], "on_screen_hook_text": pl["hook"], "hashtags": pl["hashtags"],
                     "keywords": pl["keywords"], "why": "", "risks": [], "source_lang": lang, "raw": True, "script": True}})
    clips = db.query("SELECT * FROM clips WHERE job_id=?", [job.id])
    job.begin("previews", expect=10)
    job._previews(clips)
    job.end("previews")
    job._save(status="done", stage="done", progress=1.0, finished_at=db.now(), message=_missing(sdir, scenes))


def _missing(sdir: Path, scenes: list[dict]) -> str | None:
    empty = [str(s["n"] + 1) for s in scenes if not (_state(sdir, s["n"]) or {}).get("video")]
    return f"No footage was found for scene {', '.join(empty)}. Try other search words for it below." if empty else None


# ------------------------------------------------------------------ changing a scene afterwards

def scenes_of(job: dict) -> list[dict]:
    sdir = runner.source_dir(job["source_id"])
    if not (sdir / "plan.json").exists():
        return []
    out = []
    for s in json.loads((sdir / "plan.json").read_text())["scenes"]:
        st = _state(sdir, s["n"]) or {}
        out.append({"n": s["n"], "start": round(s["start"], 2), "end": round(s["end"], 2), "text": s["text"], "query": st.get("query") or s["queries"][0],
                    "video": st.get("video"), "v": st.get("v", 0)})
    return out


def thumb(job: dict, n: int) -> Path:
    return runner.source_dir(job["source_id"]) / "scenes" / f"{n}.jpg"


def swap(job: dict, n: int, query: str | None = None) -> list[dict]:
    """Other footage for one scene: the next result for the same words, or the first one for new words."""
    if job["status"] != "done":
        raise ScriptError("Wait until the video is ready.")
    clips = db.query("SELECT * FROM clips WHERE job_id=?", [job["id"]])
    if any(db.query("SELECT id FROM renders WHERE clip_id=? AND status IN ('queued','rendering')", [c["id"]]) for c in clips):
        raise ScriptError("This video is being exported. Try again when it finishes.")
    sdir = runner.source_dir(job["source_id"])
    scenes = json.loads((sdir / "plan.json").read_text())["scenes"]
    scene = next((s for s in scenes if s["n"] == n), None)
    if scene is None:
        raise ScriptError("This scene does not exist.")
    with _guard:
        lock = _locks.setdefault(job["id"], threading.Lock())
    with lock:
        now = _state(sdir, n) or {}
        words = [_query(query)] if query and _query(query) else [now.get("query") or "", *scene["queries"]]
        used = {i for s in scenes for i in (_state(sdir, s["n"]) or {}).get("seen", [])}
        found = _find([q for q in dict.fromkeys(words) if q], scene["frames"] / FPS, used)
        if not found:
            raise ScriptError("No other footage was found for these words. Try different ones, in English.")
        _shoot(sdir, scene, found)
        if (_state(sdir, n) or {}).get("video") is None:
            raise ScriptError("The footage could not be downloaded. Try again.")
        _compose(sdir, scenes)
        db.update("jobs", job["id"], message=_missing(sdir, scenes))
        for c in clips:
            for f in ("source.mp4", "source.json"):          # the Studio's small copy of the old picture
                (CLIPS / c["id"] / f).unlink(missing_ok=True)
            fresh = db.get("clips", c["id"])
            # scenes_v makes exports of the old picture count as out of date
            db.update("clips", c["id"], preview_status="rendering", edits={**fresh["edits"], "scenes_v": (fresh["edits"].get("scenes_v") or 0) + 1})
            runner.enqueue("preview", c["id"])
    return scenes_of(job)
