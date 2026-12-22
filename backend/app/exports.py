"""Queueing exports, and knowing whether an export still matches the clip's edits."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import brands, db
from .pipeline import render, runner

DEFAULT = {"height": 1080, "audio_kbps": 192, "container": "mp4"}


def signature(clip: dict, opts: dict) -> str:
    """Fingerprint of everything that changes the exported file, so an unchanged clip is not rendered twice."""
    meta = clip.get("meta") or {}
    logo = (clip.get("edits") or {}).get("logo") or {}
    lp = brands.logo_path(str(logo["brand"])) if logo.get("brand") else None
    blob = json.dumps([clip["start"], clip["end"], clip.get("edits"), clip.get("caption_style"), clip.get("caption_lang"),
                       meta.get("title"), meta.get("hashtags"), meta.get("hook_line"), opts,
                       lp.stat().st_mtime if lp and lp.exists() else None], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def sig_of(row: dict) -> str | None:
    try:
        return json.loads(row.get("preset") or "{}").get("sig")
    except ValueError:
        return None


def ready(clip: dict) -> dict | None:
    """The user's newest finished export, whatever its quality, if the clip did not change since."""
    for r in db.query("SELECT * FROM renders WHERE clip_id=? AND status='done' ORDER BY created_at DESC", [clip["id"]]):
        opts = json.loads(r["preset"] or "{}")
        sig = opts.pop("sig", None)
        if sig and sig == signature(clip, opts) and r["path"] and Path(r["path"]).exists():
            return r
    return None


def queue(clip: dict, opts: dict | None = None, reuse: bool = False) -> dict:
    """Queue an export. With reuse, an export of the same edits that is ready or on its way is returned instead."""
    opts = opts or DEFAULT
    if opts["height"] not in render.RESOLUTIONS or opts["audio_kbps"] not in render.AUDIO_KBPS or opts["container"] not in render.CONTAINERS:
        raise ValueError("Unsupported resolution, audio quality or format.")
    sig = signature(clip, opts)
    if reuse:
        for r in db.query("SELECT * FROM renders WHERE clip_id=? AND status IN ('done','queued','rendering') ORDER BY created_at DESC", [clip["id"]]):
            if sig_of(r) == sig and (r["status"] != "done" or (r["path"] and Path(r["path"]).exists())):
                return r
    rid = db.new_id("rnd")
    db.insert("renders", {"id": rid, "clip_id": clip["id"], "preset": json.dumps({**opts, "sig": sig}), "status": "queued",
                          "progress": 0, "created_at": db.now()})
    runner.enqueue("render", rid)
    return db.get("renders", rid)
