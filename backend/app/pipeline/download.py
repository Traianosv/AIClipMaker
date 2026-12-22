"""Download a video (YouTube, or a Twitch / Kick recording) to this computer with yt-dlp (only for videos the user owns or may use)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable

from . import replay

log = logging.getLogger("download")

# H.264 + AAC up to 1080p merge straight into MP4 (no re-encode); fall back to the best single file.
FORMAT = ("bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b")


class DownloadError(RuntimeError):
    pass


def youtube(url: str, out_dir: Path, progress: Callable[[float], None] = lambda p: None,
            note: Callable[[str], None] = lambda m: None) -> dict:
    """Returns {"path", "title", "duration_s", "replay"}; replay is YouTube's most-replayed graph, often empty.
    Progress counts the video stream as 90% and audio as 10%."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    parts = {"n": 0}

    def hook(d: dict) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            frac = (d.get("downloaded_bytes") or 0) / total if total else 0
            base, span = (0.0, 0.9) if parts["n"] == 0 else (0.9, 0.1)
            progress(min(0.99, base + span * frac))
            speed = d.get("speed")
            if total and speed:
                note(f"{(d.get('downloaded_bytes') or 0) / 1e6:.0f} / {total / 1e6:.0f} MB · {speed / 1e6:.1f} MB/s")
        elif d.get("status") == "finished":
            parts["n"] += 1

    opts = {
        "format": FORMAT,
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "video.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [hook],
        "js_runtimes": {"node": {}},     # YouTube's player needs a JavaScript runtime to unlock formats
        "retries": 5,
        "fragment_retries": 5,
        **({} if "youtu" in url else {"concurrent_fragment_downloads": 6}),       # Twitch and Kick recordings are thousands of small parts
        "overwrites": True,
        "match_filter": yt_dlp.utils.match_filter_func("!is_live"),      # a running stream would download forever
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        msg = str(e)
        if any(k in msg for k in ("Sign in", "age", "Private video", "members")):
            raise DownloadError("YouTube only shows this video to signed-in users (private, members-only or "
                                "age-restricted). Download it from YouTube Studio and upload the file instead.") from e
        raise DownloadError("Could not download this video: " + msg.replace("ERROR: ", "")[:300]) from e
    if info and info.get("is_live"):
        raise DownloadError("This stream is still live. Use the Live stream tab to make clips while it runs.")
    files = sorted(out_dir.glob("video.*"), key=lambda f: f.stat().st_size, reverse=True)
    files = [f for f in files if f.suffix in (".mp4", ".mkv", ".webm", ".mov")]
    if not files:
        raise DownloadError("The download finished but no video file was written.")
    if info.get("was_live") or info.get("live_status") == "was_live":
        note("Fetching the live-chat replay")
        _chat(url, out_dir)
    progress(1.0)
    return {"path": str(files[0]), "title": info.get("title") or url, "duration_s": info.get("duration"),
            "replay": replay.clean(info.get("heatmap"))}


def replay_graph(url: str, out_dir: Path, ask: bool = True) -> list[dict]:
    """The most-replayed graph of a downloaded video. YouTube makes it only after enough people watched, so when there was none
    at the download it is asked for again (a few seconds, no download). Best effort: [] when there is none."""
    import yt_dlp
    if "youtu" not in url:
        return []
    saved = out_dir / "download.json"
    try:
        info = json.loads(saved.read_text())
    except (OSError, ValueError):
        info = {}
    if info.get("replay"):
        return info["replay"]
    if not ask:
        return []
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "socket_timeout": 10, "retries": 1,
                               "js_runtimes": {"node": {}}}) as ydl:
            graph = replay.clean((ydl.extract_info(url, download=False) or {}).get("heatmap"))
    except Exception as e:
        log.info("no most-replayed graph: %s", str(e)[:200])
        return []
    if graph and info:
        saved.write_text(json.dumps({**info, "replay": graph}, ensure_ascii=False))
    return graph


def _chat(url: str, out_dir: Path) -> None:
    """Save the live-chat replay (chat activity is a strong signal for stream highlights). Best effort."""
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL({"skip_download": True, "writesubtitles": True, "subtitleslangs": ["live_chat"],
                               "outtmpl": str(out_dir / "video"), "quiet": True, "no_warnings": True,
                               "noprogress": True, "js_runtimes": {"node": {}}}) as ydl:
            ydl.download([url])
    except Exception as e:  # no chat replay is fine
        log.info("no live-chat replay: %s", str(e)[:200])
