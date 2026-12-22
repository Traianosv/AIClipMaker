"""AI Clip Maker API (PRD section 11). Single user on localhost: no auth."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import shutil
import sys
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from . import brands, broll, channels, db, exports, keys, llm, mcp_server, posts, script, social, stats, studio, voice
from .pipeline import analysis, captions, live, render, runner
from .pipeline.media import MediaError
from .settings import CLIPS, FFMPEG, JOBS, SOURCES, UPLOADS, env

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("api")

ALLOWED_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MAX_BYTES = 10 * 1024**3


@asynccontextmanager
async def lifespan(_: FastAPI):
    runner.start()
    channels.start()
    posts.start()
    yield


app = FastAPI(title="AI Clip Maker", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
                   allow_methods=["*"], allow_headers=["*"], expose_headers=["Content-Disposition"])


def _404(obj, what: str):
    if obj is None:
        raise HTTPException(404, f"{what} not found")
    return obj


@app.get("/v1/health")
def health():
    try:
        import mlx_whisper  # noqa: F401
        local_asr = "mlx-whisper"
    except ImportError:
        local_asr = "faster-whisper"
    return {"ok": True, "openrouter": bool(env("OPENROUTER_API_KEY")), "groq": bool(env("GROQ_API_KEY")),
            "gemini": bool(env("GEMINI_API_KEY")), "asr": "groq" if env("GROQ_API_KEY") else local_asr,
            "ffmpeg": Path(FFMPEG).exists(), "styles": {k: v for k, v in captions.STYLES.items()}}


# ------------------------------------------------------------------ uploads (resumable, chunked)

class UploadIn(BaseModel):
    filename: str
    size: int


@app.post("/v1/uploads")
def create_upload(body: UploadIn):
    ext = Path(body.filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, "Unsupported file type. Use MP4, MOV, MKV or WebM.")
    if body.size > MAX_BYTES:
        raise HTTPException(400, "File is larger than 10 GB.")
    uid = db.new_id("up")
    (UPLOADS / f"{uid}.json").write_text(json.dumps({"filename": Path(body.filename).name, "size": body.size}))
    (UPLOADS / f"{uid}.part").touch()
    return {"id": uid, "received": 0}


def _upload(uid: str) -> tuple[dict, Path]:
    if not re.fullmatch(r"up_[0-9a-f]{10}", uid) or not (UPLOADS / f"{uid}.json").exists():
        raise HTTPException(404, "upload not found")
    return json.loads((UPLOADS / f"{uid}.json").read_text()), UPLOADS / f"{uid}.part"


@app.get("/v1/uploads/{uid}")
def upload_status(uid: str):
    meta, part = _upload(uid)
    return {"id": uid, "received": part.stat().st_size, "size": meta["size"]}


@app.put("/v1/uploads/{uid}")
async def upload_chunk(uid: str, offset: int, request: Request):
    meta, part = _upload(uid)
    have = part.stat().st_size
    if offset != have:      # client resumes from what the server already has
        return {"id": uid, "received": have, "size": meta["size"]}
    with open(part, "ab") as f:
        async for chunk in request.stream():
            f.write(chunk)
            if f.tell() > meta["size"]:
                raise HTTPException(400, "more bytes than announced")
    return {"id": uid, "received": part.stat().st_size, "size": meta["size"]}


# ------------------------------------------------------------------ sources

class SourceIn(BaseModel):
    upload_id: str | None = None
    local_path: str | None = None
    youtube_url: str | None = None
    live: bool = False                # youtube_url is a stream that is on right now (YouTube, Twitch, Kick)
    rights_attested: bool = False


def _take_file(sid: str, upload_id: str | None, local_path: str | None) -> tuple[str, str]:
    """Returns (path, display name). Local files are referenced in place, uploads are moved into data/."""
    if upload_id:
        meta, part = _upload(upload_id)
        if part.stat().st_size != meta["size"]:
            raise HTTPException(400, "Upload is incomplete.")
        dest = runner.source_dir(sid) / ("source" + Path(meta["filename"]).suffix.lower())
        shutil.move(str(part), dest)
        (UPLOADS / f"{upload_id}.json").unlink(missing_ok=True)
        return str(dest), meta["filename"]
    p = Path(local_path.strip().strip('"').strip("'")).expanduser()
    if not p.is_file():
        raise HTTPException(400, f"File not found: {p}")
    if p.suffix.lower() not in ALLOWED_EXT:
        raise HTTPException(400, "Unsupported file type. Use MP4, MOV, MKV or WebM.")
    return str(p), p.name


@app.post("/v1/sources")
def create_source(body: SourceIn):
    if not body.rights_attested:
        raise HTTPException(400, "Confirm that you own this video or have written permission to use it.")
    sid = db.new_id("src")
    row = {"id": sid, "rights_attested_at": db.now(), "created_at": db.now()}
    if body.live:
        url = (body.youtube_url or "").strip()
        if not live.URL_RE.match(url):
            raise HTTPException(400, "Paste the link of a live stream on YouTube, Twitch or Kick.")
        row.update(origin="live", youtube_url=url, name=url)
    elif body.youtube_url:
        if not re.match(r"https?://(www\.|m\.)?(youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)[\w\-]{6,}", body.youtube_url.strip()):
            raise HTTPException(400, "That does not look like a YouTube video URL.")
        row.update(origin="youtube_url", youtube_url=body.youtube_url.strip(), name=body.youtube_url.strip())
    elif body.upload_id or body.local_path:
        path, name = _take_file(sid, body.upload_id, body.local_path)
        row.update(origin="upload" if body.upload_id else "local_file", path=path, name=name)
    else:
        raise HTTPException(400, "Provide a file or a YouTube URL.")
    db.insert("sources", row)
    return db.get("sources", sid)


class AttachIn(BaseModel):
    upload_id: str | None = None
    local_path: str | None = None


@app.post("/v1/sources/{sid}/attach")
def attach_file(sid: str, body: AttachIn):
    """Mode B -> A handoff: map the analysed YouTube timestamps onto the local master file."""
    from .pipeline import media
    src = _404(db.get("sources", sid), "source")
    path, name = _take_file(sid, body.upload_id, body.local_path)
    info = media.probe(path)
    # Gemini's duration estimate and late timestamps are unreliable: accept the file as long as some
    # moments fit inside it. Moments past the end are skipped (and reported) when the clips are cut.
    moments = src.get("moments") or []
    if moments and not any(m["end"] <= info["duration_s"] + 1 for m in moments):
        raise HTTPException(400, f"This file is {info['duration_s']:.0f}s long and none of the analysed moments fit inside it. "
                                 "It does not look like the same video.")
    db.update("sources", sid, path=path, name=name, duration_s=info["duration_s"])
    return db.get("sources", sid)


class AnalyzeIn(BaseModel):
    language: str = "auto"            # auto | en | el
    caption_lang: str = "source"      # source | en | el
    length_preset: str = "standard"   # punchy | standard | story | auto
    max_clips: int = 5
    topic: str | None = None
    caption_style: str = "bold_pop"
    private: bool = False
    mode: str = "ai"                  # ai = full scoring pipeline | moments = cut the Gemini moments as-is
    content: str = "talk"             # talk = speech-driven | gaming = hype peaks, stream layout, long streams
    broll: bool = False               # stock footage over what the speaker talks about (needs a Pexels key)
    live_from: str = "start"          # live streams: start = also what was streamed so far | now


def _options(body: AnalyzeIn) -> dict:
    return {**body.model_dump(), "max_clips": max(1, min(10, body.max_clips)), "topic": (body.topic or "").strip() or None}


@app.post("/v1/sources/{sid}/analyze")
def analyze(sid: str, body: AnalyzeIn):
    src = _404(db.get("sources", sid), "source")
    opts = _options(body)
    opts["live"] = src.get("origin") == "live" and not src.get("path")      # already recorded: an ordinary video
    return runner.create_job(sid, opts)


# ------------------------------------------------------------------ channels (new videos become projects by themselves)

class ChannelIn(BaseModel):
    url: str
    options: AnalyzeIn = AnalyzeIn()
    live: bool = False                # also watch streams while they are on
    latest: bool = False              # start with the newest video that is already there
    rights_attested: bool = False


class ChannelPatch(BaseModel):
    enabled: bool | None = None
    live: bool | None = None
    options: AnalyzeIn | None = None


class AwakeIn(BaseModel):
    on: bool


@app.get("/v1/channels")
def list_channels():
    return {"channels": [channels.view(c) for c in db.query("SELECT * FROM channels ORDER BY created_at DESC")],
            "awake": channels.keep_awake(), "can_awake": sys.platform == "darwin", "disk_free": shutil.disk_usage(SOURCES).free,
            "every_s": channels.EVERY_S}


@app.post("/v1/channels")
def add_channel(body: ChannelIn):
    if not body.rights_attested:
        raise HTTPException(400, "Confirm that you may use the videos of this channel.")
    try:
        return channels.add(body.url, _options(body.options), body.live, body.latest)
    except channels.ChannelError as e:
        raise HTTPException(400, str(e))


@app.patch("/v1/channels/{cid}")
def patch_channel(cid: str, body: ChannelPatch):
    _404(db.get("channels", cid), "channel")
    kv: dict = {k: int(v) for k in ("enabled", "live") if (v := getattr(body, k)) is not None}
    if body.options:
        kv["options"] = _options(body.options)
    db.update("channels", cid, **kv)
    channels.poke()
    return channels.view(db.get("channels", cid))


@app.delete("/v1/channels/{cid}")
def delete_channel(cid: str):
    """Stop following a channel. The projects made from it stay."""
    _404(db.get("channels", cid), "channel")
    channels.remove(cid)
    return {"ok": True}


@app.post("/v1/channels/{cid}/check")
def check_channel(cid: str):
    _404(db.get("channels", cid), "channel")
    channels.check(cid)
    return channels.view(db.get("channels", cid))


class ChannelVideoIn(BaseModel):
    video: str


@app.post("/v1/channels/{cid}/clips")
def channel_video_clips(cid: str, body: ChannelVideoIn):
    """Make clips from one video of the list now, even when it was skipped."""
    ch = _404(db.get("channels", cid), "channel")
    try:
        channels.make(ch, body.video)
    except channels.ChannelError as e:
        raise HTTPException(400, str(e))
    return channels.view(ch)


@app.post("/v1/keep-awake")
def set_keep_awake(body: AwakeIn):
    return {"awake": channels.keep_awake(body.on)}


# ------------------------------------------------------------------ videos from a script

class ScriptIn(BaseModel):
    script: str
    voice: str
    speed: float = 1.0
    caption_style: str = "bold_pop"
    music: str | None = None          # id of an uploaded sound (assets)


class DraftIn(BaseModel):
    topic: str
    language: str = "en"
    seconds: int = 45


class SceneIn(BaseModel):
    query: str | None = None          # None = another video for the same words


@app.get("/v1/voices")
def list_voices():
    return voice.voices()


@app.get("/v1/voices/sample.wav")
def voice_sample(voice_id: str, lang: str = "en"):
    try:
        return FileResponse(voice.sample(voice_id, "el" if lang == "el" else "en"), media_type="audio/wav")
    except voice.VoiceError as e:
        raise HTTPException(400, str(e))


@app.post("/v1/scripts")
def create_script_video(body: ScriptIn):
    try:
        return script.create(body.script, body.voice, body.speed, body.caption_style, body.music)
    except (script.ScriptError, voice.VoiceError) as e:
        raise HTTPException(400, str(e))


@app.post("/v1/scripts/draft")
def draft_script(body: DraftIn):
    topic = " ".join(body.topic.split())[:300]
    if len(topic) < 3:
        raise HTTPException(400, "Say what the video is about.")
    try:
        return {"script": script.draft(topic, "el" if body.language == "el" else "en", max(15, min(120, body.seconds)))}
    except llm.LLMError as e:
        log.warning("draft failed: %s", e)
        raise HTTPException(502, "The AI models are busy. Try again in a minute.")


@app.get("/v1/jobs/{jid}/scenes")
def job_scenes(jid: str):
    return script.scenes_of(_404(db.get("jobs", jid), "job"))


@app.get("/v1/jobs/{jid}/scenes/{n}.jpg")
def scene_thumb(jid: str, n: int):
    p = script.thumb(_404(db.get("jobs", jid), "job"), n)
    if not p.exists():
        raise HTTPException(404, "not ready")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/v1/jobs/{jid}/scenes/{n}")
def swap_scene(jid: str, n: int, body: SceneIn):
    try:
        return script.swap(_404(db.get("jobs", jid), "job"), n, body.query)
    except (script.ScriptError, broll.BrollError, MediaError) as e:
        raise HTTPException(400, str(e))


# ------------------------------------------------------------------ jobs

def _job_view(job: dict) -> dict:
    src = db.get("sources", job["source_id"]) or {}
    order = runner.stage_order(src, job.get("options") or {})
    stages = job.get("stages") or {}
    job["stage_list"] = [{"name": s, **(stages.get(s) or {"status": "pending", "progress": 0})} for s in order]
    # Overall progress: each stage weighted by how long it usually takes (finished stages by how long they took).
    dur = src.get("duration_s") or 600
    typical = {"probe": 1, "audio": 3, "transcribe": runner.transcribe_x() * dur, "features": 2, "candidates": 1,
               "prefilter": 25, "director": 75, "rank": 1, "previews": 30, "download": 0.1 * dur,
               "hype": max(10, dur / 120), "voice": 20, "scenes": 12, "footage": 40}
    total = done = 0.0
    for st in job["stage_list"]:
        w = st["seconds"] if st.get("status") == "done" and st.get("seconds") is not None else typical.get(st["name"], 5)
        total += w
        done += w * (1.0 if st.get("status") == "done" else float(st.get("progress") or 0))
    job["overall"] = round(done / total, 3) if total else 0.0
    starts = [st["started_at"] for st in job["stage_list"] if st.get("started_at")]
    job["started_at"] = min(starts) if starts else None
    job["source"] = {k: src.get(k) for k in ("id", "name", "origin", "duration_s", "language", "width", "height", "youtube_url", "moments")}
    job["source"]["has_file"] = bool(src.get("path"))
    return job


def _dir_bytes(p: Path) -> int:
    """Size of a folder in data/ (symlinks are not followed, so linked originals are never counted)."""
    if not p.exists():
        return 0
    return sum(f.lstat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())


@app.get("/v1/jobs")
def list_jobs():
    jobs = [_job_view(j) for j in db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 50")]
    shared = {r["source_id"]: r["n"] for r in db.query("SELECT source_id, COUNT(*) AS n FROM jobs GROUP BY source_id")}
    for j in jobs:
        clips = db.query("SELECT id FROM clips WHERE job_id=?", [j["id"]])
        size = _dir_bytes(JOBS / j["id"]) + sum(_dir_bytes(CLIPS / c["id"]) for c in clips)
        if shared.get(j["source_id"], 0) <= 1:        # the video only goes with the last project that uses it
            size += _dir_bytes(SOURCES / j["source_id"])
        j["disk_bytes"] = size
    return jobs


@app.delete("/v1/jobs/{jid}")
def delete_job(jid: str):
    """Delete a project and everything the app stored for it: clips, previews, exports and, when no other
    project uses it, the downloaded/uploaded video with its audio and transcript. Files the user pointed to
    with "Local file" live outside data/ and are never touched."""
    job = _404(db.get("jobs", jid), "job")
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This project is still working. Stop it or wait until it finishes, then delete it.")
    freed = _dir_bytes(JOBS / jid)
    for c in db.query("SELECT id FROM clips WHERE job_id=?", [jid]):
        busy = db.query("SELECT id FROM renders WHERE clip_id=? AND status IN ('queued','rendering')", [c["id"]])
        if busy:
            raise HTTPException(409, "A clip of this project is being exported. Try again when it finishes.")
        if db.query("SELECT id FROM posts WHERE clip_id=? AND status IN ('scheduled','uploading') LIMIT 1", [c["id"]]):
            raise HTTPException(409, "A clip of this project is scheduled to be posted. Cancel it on the Posts page first.")
    for c in db.query("SELECT id FROM clips WHERE job_id=?", [jid]):
        freed += _dir_bytes(CLIPS / c["id"])
        shutil.rmtree(CLIPS / c["id"], ignore_errors=True)
        db.delete("renders", "clip_id=?", [c["id"]])
        db.delete("posts", "clip_id=? AND status NOT IN ('done','handed')", [c["id"]])      # published ones keep their numbers
    db.delete("clips", "job_id=?", [jid])
    db.delete("candidates", "job_id=?", [jid])
    shutil.rmtree(JOBS / jid, ignore_errors=True)
    db.delete("jobs", "id=?", [jid])
    sid = job["source_id"]
    if not db.query("SELECT id FROM jobs WHERE source_id=? LIMIT 1", [sid]):
        freed += _dir_bytes(SOURCES / sid)
        shutil.rmtree(SOURCES / sid, ignore_errors=True)     # rmtree removes symlinks, never their targets
        db.delete("sources", "id=?", [sid])
    freed += broll.prune()
    log.info("deleted project %s, freed %.1f MB", jid, freed / 1e6)
    return {"ok": True, "freed_bytes": freed}


@app.get("/v1/jobs/{jid}")
def get_job(jid: str):
    return _job_view(_404(db.get("jobs", jid), "job"))


@app.get("/v1/jobs/{jid}/events")
async def job_events(jid: str):
    """Server-sent events: pushes the job whenever it changes."""
    _404(db.get("jobs", jid), "job")

    async def gen():
        last = None
        while True:
            job = db.get("jobs", jid)
            clips = db.query("SELECT id, preview_status FROM clips WHERE job_id=?", [jid])
            payload = json.dumps({"job": _job_view(job), "clips": clips}, ensure_ascii=False)
            if payload != last:
                yield f"data: {payload}\n\n"
                last = payload
            if job["status"] in ("done", "failed", "needs_file"):
                break
            await asyncio.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/v1/jobs/{jid}/stop")
def stop_job(jid: str):
    """Stop watching a live stream. What was recorded is kept and becomes a normal project."""
    job = _404(db.get("jobs", jid), "job")
    if job["status"] != "running" or not runner.stop_live(jid):
        raise HTTPException(400, "This project is not watching a live stream.")
    return get_job(jid)


@app.post("/v1/jobs/{jid}/retry")
def retry_job(jid: str):
    job = _404(db.get("jobs", jid), "job")
    if job["status"] not in ("failed", "needs_file"):
        raise HTTPException(400, "Only failed jobs can be retried.")
    if job["status"] == "needs_file":       # older YouTube projects: now the video is downloaded and fully analysed
        db.update("jobs", jid, options={**(job.get("options") or {}), "mode": None})
    db.update("jobs", jid, status="queued", error=None, message=None)
    runner.enqueue("job", jid)       # completed stages are loaded from disk, not re-run
    return get_job(jid)


@app.get("/v1/jobs/{jid}/candidates")
def job_candidates(jid: str):
    return db.query("SELECT * FROM candidates WHERE job_id=? ORDER BY rank IS NULL, rank, total DESC", [jid])


def _clip_card(c: dict) -> dict:
    c["duration_s"] = round(c["end"] - c["start"], 2)
    rows = db.query("SELECT id, status, progress, duration_s, size_bytes, error, saved_to, preset FROM renders WHERE clip_id=? ORDER BY created_at DESC", [c["id"]])
    for r in rows:      # does this export still match the clip's edits?
        try:
            preset = json.loads(r.pop("preset") or "{}")
            opts = {k: preset[k] for k in ("height", "audio_kbps", "container")}
            r["current"] = preset.get("sig") == exports.signature(c, opts)
        except (ValueError, KeyError):
            r["current"] = None
    c["renders"] = rows
    return c


@app.get("/v1/jobs/{jid}/clips")
def job_clips(jid: str):
    return [_clip_card(c) for c in db.query("SELECT * FROM clips WHERE job_id=? AND status='active' ORDER BY rank", [jid])]


@app.get("/v1/jobs/{jid}/export.zip")
def export_all(jid: str):
    """Batch ZIP of every finished posting kit in this job."""
    rows = db.query("SELECT r.kit_path FROM renders r JOIN clips c ON c.id=r.clip_id WHERE c.job_id=? AND c.status='active' "
                    "AND r.status='done' GROUP BY r.clip_id HAVING r.created_at=MAX(r.created_at)", [jid])
    if not rows:
        raise HTTPException(404, "No finished renders yet. Export a clip first.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            with zipfile.ZipFile(r["kit_path"]) as kit:
                for name in kit.namelist():
                    z.writestr(name, kit.read(name))
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="clips_{jid}.zip"'})


# ------------------------------------------------------------------ clips

def _clip_full(clip: dict) -> dict:
    source = db.get("sources", clip["source_id"])
    words = runner.load_words(source["id"])
    data = render.clip_caption_data(clip, words, source["duration_s"])
    lo = clip.get("preview_start") if clip.get("preview_start") is not None else clip["start"]
    hi = clip.get("preview_end") if clip.get("preview_end") is not None else clip["end"]
    tog = captions.toggles_of(clip.get("edits"))
    meta = clip.get("meta") or {}
    edits = clip.get("edits") or {}
    style = captions.effective_style(clip.get("caption_style") or "bold_pop", edits)
    return {
        **_clip_card(clip),
        "words": [w for w in words if w["end"] >= lo and w["start"] <= hi],
        "has_transcript": bool(words),
        "segments": data["timeline"].segments,
        "out_duration_s": round(data["timeline"].duration, 2),
        "chunks": [{**c, "br": captions.chunk_breaks(c, style)} for c in data["chunks"]],
        "toggles": tog,
        "hook_text": edits.get("hook_text") if edits.get("hook_text") is not None else meta.get("on_screen_hook_text"),
        "style": style,
        "adjust": edits.get("adjust") or {},
        "brand": edits.get("brand"),
        "logo": edits.get("logo"),
        "fonts": captions.FONTS + [f for f in studio.user_font_families() if f not in captions.FONTS],
        "studio": edits.get("studio"),
        "preview_window": [lo, hi],
        "source": {"duration_s": source["duration_s"], "width": source["width"], "height": source["height"], "name": source["name"]},
    }


@app.get("/v1/clips/{cid}")
def get_clip(cid: str):
    return _clip_full(_404(db.get("clips", cid), "clip"))


class ClipPatch(BaseModel):
    start: float | None = None
    end: float | None = None
    caption_style: str | None = None
    caption_lang: str | None = None
    status: str | None = None
    edits: dict | None = None     # partial: deleted, text, toggles, layout, crop_x, hook_text, cap, adjust
    meta: dict | None = None      # partial: title, hashtags, hook_line


def _translate(clip: dict, edits: dict, target: str) -> None:
    source = db.get("sources", clip["source_id"])
    src_lang = (clip.get("meta") or {}).get("source_lang") or source.get("language")
    if target == src_lang:
        edits["translated"] = None
        return
    words = runner.load_words(source["id"])
    if not words:
        raise HTTPException(409, "The transcript is not ready yet. Try again when transcription finishes.")
    kept, tl = captions.build_timeline(words, clip["start"], clip["end"], {**edits, "translated": None}, source["duration_s"])
    ph = captions.phrase_chunks(kept, edits, tl)
    job = db.get("jobs", clip["job_id"]) or {}
    try:
        tr = analysis.translate_phrases({"c": [" ".join(w["text"] for w in c["words"]) for c in ph]}, src_lang, target,
                                        bool((job.get("options") or {}).get("private")))
    except llm.LLMError as e:
        raise HTTPException(502, f"Translation failed: {e}")
    if "c" not in tr:
        raise HTTPException(502, "Translation came back with the wrong number of phrases. Try again.")
    edits["translated"] = [{"start": c["start"], "end": c["end"], "text": t} for c, t in zip(ph, tr["c"])]


@app.patch("/v1/clips/{cid}")
def patch_clip(cid: str, body: ClipPatch):
    clip = _404(db.get("clips", cid), "clip")
    source = db.get("sources", clip["source_id"])
    edits = dict(clip.get("edits") or {})
    changes: dict = {}
    need_preview = False
    bounds_changed = False
    if body.start is not None or body.end is not None:
        start = max(0.0, body.start if body.start is not None else clip["start"])
        end = min(source["duration_s"], body.end if body.end is not None else clip["end"])
        if end - start < 1.0:
            raise HTTPException(400, "Clip must be at least 1 second long.")
        bounds_changed = abs(start - clip["start"]) > 1e-3 or abs(end - clip["end"]) > 1e-3
        changes.update(start=start, end=end)
        clip.update(start=start, end=end)
        if clip.get("preview_start") is None or start < clip["preview_start"] + 0.3 or end > clip["preview_end"] - 0.3:
            need_preview = True
    if body.edits:
        for k, v in body.edits.items():
            if k == "toggles":
                edits["toggles"] = {**(edits.get("toggles") or {}), **(v or {})}
            elif k == "text":
                merged = {**(edits.get("text") or {}), **{str(a): b for a, b in (v or {}).items()}}
                edits["text"] = {a: b for a, b in merged.items() if b is not None and str(b).strip()}
            elif k == "cap":
                merged = {**(edits.get("cap") or {}), **captions.clean_cap(v or {})}
                edits["cap"] = {a: b for a, b in merged.items() if b is not None} if v is not None else {}
            elif k == "adjust":
                merged = {**(edits.get("adjust") or {}), **render.clean_adjust(v or {})}
                edits["adjust"] = {a: b for a, b in merged.items() if b is not None} if v is not None else {}
            elif k == "brand":
                if v:
                    b = brands.get(str(v))
                    if b is None:
                        raise HTTPException(404, "Brand not found.")
                    edits, changes["caption_style"] = brands.apply_edits(b, edits)
                else:
                    edits["brand"] = None
                    edits["logo"] = None
            elif k == "logo":
                if v and (edits.get("logo") or {}).get("brand"):
                    edits["logo"] = {**brands.clean_logo({**edits["logo"], **v}), "brand": edits["logo"]["brand"]}
                elif not v:
                    edits["logo"] = None
            elif k == "studio":
                lo = clip.get("preview_start") if clip.get("preview_start") is not None else clip["start"]
                hi = clip.get("preview_end") if clip.get("preview_end") is not None else clip["end"]
                fonts = captions.FONTS + studio.user_font_families()
                before = (edits.get("studio") or {}).get("frame")
                try:
                    edits["studio"] = studio.clean_doc(v, max(0.0, lo), min(source["duration_s"], hi), fonts)
                except ValueError as e:
                    raise HTTPException(400, str(e))
                after = (edits["studio"] or {}).get("frame")
                strip = lambda f: f and {k: x for k, x in f.items() if k not in ("cam_start", "cam_end")}
                if strip(before) != strip(after):
                    need_preview = True      # the preview (cards, quick edit, filmstrip) shows the new layout
            elif k in ("deleted", "layout", "crop_x", "hook_text", "facecam"):
                if k in ("layout", "crop_x", "facecam") and edits.get(k) != v:
                    need_preview = True
                edits[k] = v
    if body.caption_style and not (body.edits or {}).get("brand"):
        if body.caption_style not in captions.STYLES:
            raise HTTPException(400, "Unknown caption style.")
        changes["caption_style"] = body.caption_style
    target = body.caption_lang or clip.get("caption_lang")
    if (body.caption_lang and body.caption_lang != clip.get("caption_lang")) or (bounds_changed and edits.get("translated")):
        if target not in ("en", "el"):
            raise HTTPException(400, "Caption language must be en or el.")
        _translate(clip, edits, target)
        changes["caption_lang"] = target
    if body.meta:
        changes["meta"] = {**(clip.get("meta") or {}), **{k: v for k, v in body.meta.items() if k in ("title", "hashtags", "hook_line")}}
    if body.status in ("active", "discarded"):
        changes["status"] = body.status
    changes["edits"] = edits
    if need_preview:
        changes["preview_status"] = "rendering"
    db.update("clips", cid, **changes)
    if need_preview:
        runner.enqueue("preview", cid)
    return _clip_full(db.get("clips", cid))


@app.post("/v1/clips/{cid}/preview")
def retry_preview(cid: str):
    """Render a clip's preview again (e.g. after it failed)."""
    _404(db.get("clips", cid), "clip")
    db.update("clips", cid, preview_status="rendering")
    runner.enqueue("preview", cid)
    return {"ok": True}


@app.get("/v1/clips/{cid}/preview.mp4")
def clip_preview(cid: str):
    p = CLIPS / cid / "preview.mp4"
    if not re.fullmatch(r"clip_[0-9a-f]{10}", cid) or not p.exists():
        raise HTTPException(404, "preview not ready")
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/v1/clips/{cid}/source.mp4")
def clip_source_video(cid: str):
    """The original, un-reframed footage of the preview's time window (small, for drawing layout boxes on)."""
    clip = _404(db.get("clips", cid), "clip") if re.fullmatch(r"clip_[0-9a-f]{10}", cid) else None
    if not clip or clip.get("preview_start") is None:
        raise HTTPException(404, "preview not ready")
    source = db.get("sources", clip["source_id"])
    try:
        p = studio.source_proxy(source["path"], clip["preview_start"], clip["preview_end"], CLIPS / cid)
    except MediaError as e:
        raise HTTPException(500, str(e))
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/v1/clips/{cid}/thumb.jpg")
def clip_thumb(cid: str):
    p = CLIPS / cid / "thumb.jpg"
    if not re.fullmatch(r"clip_[0-9a-f]{10}", cid) or not p.exists():
        raise HTTPException(404, "thumbnail not ready")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/v1/clips/{cid}/more-like-this")
def more_like_this(cid: str):
    clip = _404(db.get("clips", cid), "clip")
    job = db.get("jobs", clip["job_id"])
    if (job.get("options") or {}).get("live") and job["status"] == "running":
        raise HTTPException(409, "Stop watching the stream first.")
    meta = clip.get("meta") or {}
    opts = {**(job.get("options") or {}), "topic": f"{meta.get('title') or ''} — {meta.get('why') or ''}".strip(" —")}
    return analyze(clip["source_id"], AnalyzeIn(**opts))


class RenderIn(BaseModel):
    height: int = 1080            # 720 | 1080 | 1440 | 2160 (vertical: 1080 means 1080x1920)
    audio_kbps: int = 192         # 128 | 192 | 256 | 320
    container: str = "mp4"        # mp4 | mov


def _queue_render(clip: dict, body: "RenderIn", reuse: bool = False) -> dict:
    try:
        return exports.queue(clip, {"height": body.height, "audio_kbps": body.audio_kbps, "container": body.container}, reuse)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/v1/clips/{cid}/render")
def start_render(cid: str, body: RenderIn = RenderIn()):
    r = _queue_render(_404(db.get("clips", cid), "clip"), body)
    r.pop("path", None)
    r.pop("kit_path", None)
    return r


class BatchIn(RenderIn):
    clip_ids: list[str]


@app.post("/v1/jobs/{jid}/export")
def export_batch(jid: str, body: BatchIn):
    """Export several clips at once. Clips that did not change since their last export are not rendered again."""
    if not body.clip_ids:
        raise HTTPException(400, "Choose at least one clip.")
    out = []
    for cid in dict.fromkeys(body.clip_ids):
        clip = db.get("clips", cid)
        if not clip or clip["job_id"] != jid or clip["status"] != "active":
            raise HTTPException(404, f"Clip {cid} not found in this project.")
        r = _queue_render(clip, body, reuse=True)
        out.append({"clip_id": cid, "id": r["id"], "status": r["status"], "progress": r["progress"], "error": r.get("error")})
    return out


@app.get("/v1/renders")
def renders_status(ids: str):
    rows = [db.get("renders", i) for i in ids.split(",")[:100] if re.fullmatch(r"rnd_[0-9a-f]{10}", i)]
    return [{"id": r["id"], "clip_id": r["clip_id"], "status": r["status"], "progress": r["progress"], "error": r.get("error")}
            for r in rows if r]


@app.get("/v1/exports.zip")
def export_zip(renders: str):
    """One ZIP with the posting kit of each finished render (one folder per clip)."""
    ids = [i for i in renders.split(",")[:100] if re.fullmatch(r"rnd_[0-9a-f]{10}", i)]
    rows = [r for r in (db.get("renders", i) for i in ids) if r and r["status"] == "done" and r.get("kit_path") and Path(r["kit_path"]).exists()]
    if not rows:
        raise HTTPException(404, "None of these clips has finished exporting.")
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for n, r in enumerate(rows, 1):
            with zipfile.ZipFile(r["kit_path"]) as kit:
                for name in kit.namelist():
                    top, _, rest = name.partition("/")
                    folder = f"{n:02d}_{top}"
                    target = f"{folder}/{rest}" if rest else folder
                    if target in used:
                        continue
                    used.add(target)
                    z.writestr(target, kit.read(name))
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="clips.zip"'})


@app.get("/v1/renders/{rid}")
def get_render(rid: str):
    r = _404(db.get("renders", rid), "render")
    if r["status"] == "done":
        r["downloads"] = {k: f"/v1/renders/{rid}/download?kind={k}" for k in ("mp4", "kit", "srt", "ass", "json")}
    r.pop("path", None)
    r.pop("kit_path", None)
    return r


@app.get("/v1/renders/{rid}/download")
def download_render(rid: str, kind: str = "mp4"):
    r = _404(db.get("renders", rid), "render")
    if r["status"] != "done":
        raise HTTPException(409, "Render is not finished.")
    folder = Path(r["path"]).parent
    slug = Path(r["kit_path"]).name.removesuffix("_posting_kit.zip")
    video = Path(r["path"])
    files = {"mp4": (video, f"{slug}{video.suffix}", "video/quicktime" if video.suffix == ".mov" else "video/mp4"), "kit": (Path(r["kit_path"]), Path(r["kit_path"]).name, "application/zip"),
             "srt": (folder / "captions.srt", f"{slug}.srt", "text/plain"), "ass": (folder / "captions.ass", f"{slug}.ass", "text/plain"),
             "json": (folder / "metadata.json", f"{slug}.json", "application/json")}
    if kind not in files:
        raise HTTPException(400, "kind must be mp4, kit, srt, ass or json")
    path, name, mime = files[kind]
    return FileResponse(path, media_type=mime, filename=name)


# ------------------------------------------------------------------ API keys (Settings page)

@app.get("/v1/keys")
def list_keys():
    return keys.status()


class KeysIn(BaseModel):
    values: dict[str, str | None]


@app.put("/v1/keys")
def save_keys(body: KeysIn):
    try:
        keys.save(body.values)
    except ValueError as e:
        raise HTTPException(400, str(e))
    log.info("keys updated: %s", ", ".join(sorted(body.values)))     # names only, never values
    return keys.status()


@app.post("/v1/keys/{name}/test")
def test_key(name: str):
    if name not in keys.NAMES:
        raise HTTPException(404, "Unknown key.")
    ok, msg = keys.test(name)
    return {"ok": ok, "message": msg}


# ------------------------------------------------------------------ brand presets

# ------------------------------------------------------------------ Studio: media, fonts, waveforms, filmstrips

@app.get("/v1/assets")
def list_assets():
    return {"assets": studio.list_assets()}


@app.post("/v1/assets")
async def upload_asset(request: Request, name: str):
    data = await request.body()
    try:
        return studio.save_asset(name, data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/v1/assets/{aid}/file")
def asset_file(aid: str):
    p = studio.asset_path(aid)
    if p is None:
        raise HTTPException(404, "File not found.")
    return FileResponse(p, headers={"Cache-Control": "max-age=31536000, immutable"})


@app.get("/v1/assets/{aid}/peaks")
def asset_peaks(aid: str):
    p = studio.asset_path(aid)
    if p is None:
        raise HTTPException(404, "File not found.")
    return studio.peaks(p, studio.ASSETS / f"{aid}.peaks.json")


@app.get("/v1/assets/{aid}/thumb.jpg")
def asset_thumb(aid: str):
    if studio.asset_path(aid) is None or not studio.thumb_path(aid).exists():
        raise HTTPException(404, "File not found.")
    return FileResponse(studio.thumb_path(aid), media_type="image/jpeg", headers={"Cache-Control": "max-age=31536000, immutable"})


@app.post("/v1/clips/{cid}/broll")
def clip_broll(cid: str):
    """Stock footage for this clip as Studio layers. The Studio adds them, so they can be undone."""
    try:
        return {"layers": broll.suggest(_404(db.get("clips", cid), "clip"))}
    except broll.BrollError as e:
        raise HTTPException(400, str(e))


@app.delete("/v1/assets/{aid}")
def delete_asset(aid: str):
    if not studio.delete_asset(aid):
        raise HTTPException(404, "File not found.")
    return {"ok": True}


@app.get("/v1/fonts")
def list_fonts():
    return {"builtin": captions.FONTS, "custom": studio.list_fonts()}


@app.post("/v1/fonts")
async def upload_font(request: Request, name: str):
    data = await request.body()
    try:
        return studio.save_font(name, data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/v1/fonts/{file}")
def font_file(file: str):
    p = studio.font_path(file)
    if p is None:
        raise HTTPException(404, "Font not found.")
    return FileResponse(p, media_type="font/otf" if file.endswith(".otf") else "font/ttf",
                        headers={"Cache-Control": "max-age=86400"})


@app.delete("/v1/fonts/{file}")
def delete_font(file: str):
    if not studio.delete_font(file):
        raise HTTPException(404, "Font not found.")
    return {"ok": True}


def _preview_file(cid: str) -> Path:
    p = CLIPS / cid / "preview.mp4"
    if not re.fullmatch(r"clip_[0-9a-f]{10}", cid) or not p.exists():
        raise HTTPException(404, "preview not ready")
    return p


@app.get("/v1/clips/{cid}/peaks")
def clip_peaks(cid: str):
    p = _preview_file(cid)
    return studio.peaks(p, p.parent / "peaks.json")


@app.get("/v1/clips/{cid}/filmstrip.jpg")
def clip_filmstrip(cid: str):
    p = _preview_file(cid)
    try:
        out = studio.filmstrip(p, p.parent / "filmstrip.jpg")
    except MediaError as e:
        raise HTTPException(500, str(e))
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/v1/brands")
def list_brands():
    return brands.list_all()


class BrandIn(BaseModel):
    name: str | None = None
    caption_style: str | None = None
    cap: dict | None = None
    adjust: dict | None = None
    logo: dict | None = None
    is_default: bool | None = None
    from_clip: str | None = None       # copy the caption look and grade of this clip


def _brand_body(body: BrandIn) -> dict:
    d = body.model_dump(exclude_none=True)
    if body.from_clip:
        clip = _404(db.get("clips", body.from_clip), "clip")
        e = clip.get("edits") or {}
        d.setdefault("caption_style", clip.get("caption_style"))
        d.setdefault("cap", e.get("cap") or {})
        d.setdefault("adjust", e.get("adjust") or {})
        if e.get("logo"):
            d.setdefault("logo", e["logo"])
    return d


@app.post("/v1/brands")
def create_brand(body: BrandIn):
    return brands.save(_brand_body(body))


@app.patch("/v1/brands/{bid}")
def update_brand(bid: str, body: BrandIn):
    try:
        return brands.save(_brand_body(body), bid)
    except KeyError:
        raise HTTPException(404, "Brand not found.")


@app.delete("/v1/brands/{bid}")
def delete_brand(bid: str):
    _404(brands.get(bid), "brand")
    brands.delete(bid)
    return {"ok": True}


@app.put("/v1/brands/{bid}/logo")
async def upload_logo(bid: str, request: Request):
    data = await request.body()
    try:
        brands.set_logo(bid, data)
    except KeyError:
        raise HTTPException(404, "Brand not found.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return brands.get(bid)


@app.delete("/v1/brands/{bid}/logo")
def delete_logo(bid: str):
    _404(brands.get(bid), "brand")
    brands.remove_logo(bid)
    return brands.get(bid)


@app.get("/v1/brands/{bid}/logo.png")
def brand_logo(bid: str):
    p = brands.logo_path(bid)
    if not re.fullmatch(r"brand_[0-9a-f]{8}", bid) or not p.exists():
        raise HTTPException(404, "no logo")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ social accounts + posting

@app.get("/v1/social")
def social_status():
    return social.status()


@app.get("/v1/social/{platform}/connect")
def social_connect(platform: str):
    if platform not in ("youtube", "tiktok"):
        raise HTTPException(404, "Unknown platform.")
    try:
        return {"url": social.auth_url(platform)}
    except social.SocialError as e:
        raise HTTPException(400, str(e))


@app.get("/v1/social/{platform}/callback")
def social_callback(platform: str, code: str | None = None, state: str | None = None, error: str | None = None,
                    error_description: str | None = None):
    from urllib.parse import quote
    back = f"{social.APP_URL}/#/settings"
    if platform not in ("youtube", "tiktok"):
        raise HTTPException(404, "Unknown platform.")
    if error or not code or not state:
        return RedirectResponse(f"{back}?error={quote((error_description or error or 'cancelled')[:200])}")
    try:
        social.finish_auth(platform, code, state)
    except (social.SocialError, Exception) as e:      # noqa: BLE001 — show any failure on the Settings page
        log.warning("%s sign-in failed: %s", platform, e)
        return RedirectResponse(f"{back}?error={quote(str(e)[:200])}")
    return RedirectResponse(f"{back}?connected={platform}")


@app.delete("/v1/social/{platform}")
def social_disconnect(platform: str):
    if platform not in social.PLATFORMS:
        raise HTTPException(404, "Unknown platform.")
    social.disconnect(platform)
    return social.status()


class PostIn(BaseModel):
    platform: str
    title: str = ""
    caption: str = ""
    privacy: str = "private"


@app.post("/v1/renders/{rid}/post")
def post_render(rid: str, body: PostIn):
    r = _404(db.get("renders", rid), "render")
    try:
        return social.start_post(r, body.platform, body.title, body.caption, body.privacy)
    except social.SocialError as e:
        raise HTTPException(400, str(e))


@app.get("/v1/posts/{pid}")
def get_post(pid: str):
    return _404(db.get("posts", pid), "post")


@app.get("/v1/clips/{cid}/posts")
def clip_posts(cid: str):
    return db.query("SELECT * FROM posts WHERE clip_id=? ORDER BY created_at DESC", [cid])


# ------------------------------------------------------------------ approve, schedule, results

class PlanIn(BaseModel):
    clip_id: str
    platforms: list[str]
    title: str = ""
    caption: str = ""
    privacy: str = "public"
    at: float | None = None       # unix seconds; None = the next free time of the weekly plan
    now: bool = False


class PostPatch(BaseModel):
    at: float | None = None
    now: bool = False
    title: str | None = None
    caption: str | None = None


class PostingIn(BaseModel):
    days: list[int] | None = None
    times: list[str] | None = None
    platforms: list[str] | None = None
    privacy: str | None = None
    yt_early: bool | None = None


class ReviewIn(BaseModel):
    skip: bool


@app.get("/v1/posting")
def posting(channels_only: bool = False):
    """Everything the Posts page shows, except results."""
    return {"waiting": posts.waiting(channels_only), "planned": posts.planned(), "settings": posts.settings(), "next": posts.next_slots(1),
            "accounts": social.status(), "awake": channels.keep_awake(), "can_awake": sys.platform == "darwin"}


@app.put("/v1/posting/settings")
def posting_settings(body: PostingIn):
    try:
        return posts.save_settings(body.model_dump(exclude_none=True))
    except posts.PlanError as e:
        raise HTTPException(400, str(e))


@app.post("/v1/posting/plan")
def posting_plan(body: PlanIn):
    """Approve a clip: it is posted at the given time, or at the next free one."""
    clip = _404(db.get("clips", body.clip_id), "clip")
    try:
        return posts.plan(clip, body.platforms, body.title, body.caption, body.privacy, body.at, body.now)
    except posts.PlanError as e:
        raise HTTPException(400, str(e))


@app.patch("/v1/posts/{pid}")
def posting_change(pid: str, body: PostPatch):
    try:
        return posts.change(pid, body.at, body.now, body.title, body.caption)
    except posts.PlanError as e:
        raise HTTPException(400, str(e))


@app.delete("/v1/posts/{pid}")
def posting_cancel(pid: str):
    try:
        posts.cancel(pid)
    except posts.PlanError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/v1/clips/{cid}/review")
def posting_review(cid: str, body: ReviewIn):
    """Take a clip out of the waiting list without posting it, or put it back."""
    _404(db.get("clips", cid), "clip")
    posts.review(cid, "skipped" if body.skip else None)
    return {"ok": True}


@app.get("/v1/stats")
def post_stats():
    return stats.summary()


@app.post("/v1/stats/refresh")
def refresh_stats():
    problems = stats.refresh(force=True)
    return {**stats.summary(), "problems": problems}


# ------------------------------------------------------------------ settings + native file dialogs

# ------------------------------------------------------------------ AI assistants (MCP)

@app.get("/v1/mcp")
def mcp_setup():
    """Ready-to-paste setup for MCP clients, with this computer's paths."""
    return mcp_server.setup_info()


@app.post("/v1/mcp/test")
async def mcp_test():
    return await mcp_server.self_test()


@app.get("/v1/settings")
def read_settings():
    return {"export_dir": None, **runner.get_settings()}


class SettingsIn(BaseModel):
    export_dir: str | None = None


@app.put("/v1/settings")
def write_settings(body: SettingsIn):
    folder = (body.export_dir or "").strip() or None
    if folder and not Path(folder).expanduser().is_dir():
        raise HTTPException(400, f"Folder not found: {folder}")
    return runner.save_settings({"export_dir": str(Path(folder).expanduser()) if folder else None})


@app.post("/v1/pick")
def pick(kind: str = "file"):
    """Open the macOS file/folder chooser and return the chosen path (a browser cannot read local paths)."""
    import subprocess
    import sys
    if sys.platform != "darwin":
        raise HTTPException(501, "The file chooser is only available on macOS. Type the path instead.")
    script = ('POSIX path of (choose folder with prompt "Choose where exported clips are saved")' if kind == "folder" else
              'POSIX path of (choose file with prompt "Choose the original video file" of type {"public.movie", "public.video"})')
    p = subprocess.run(["osascript", "-e", "tell me to activate", "-e", script], capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        return {"path": None}     # cancelled
    return {"path": p.stdout.strip().rstrip("/") if kind == "folder" else p.stdout.strip()}
