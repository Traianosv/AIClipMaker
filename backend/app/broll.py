"""Automatic B-roll: short stock videos over the moments of a clip that talk about something you can see.

The AI model reads the clip's words and picks the moments and a few search words for each. The footage comes from
Pexels (free, the user's own key) and is stored like any other Studio file, so it can be moved, trimmed or removed.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import uuid
from pathlib import Path

import httpx
from pydantic import BaseModel

from . import db, keys, llm, studio
from .pipeline import captions, runner

log = logging.getLogger("broll")

SEARCH = "https://api.pexels.com/videos/search"
FACE_FIRST_S = 3.0         # the opening belongs to the hook and the speaker
MIN_S, MAX_S = 1.6, 4.5
GAP_S = 2.0                # the speaker comes back between two pictures
SHARE = 0.4                # never more than this part of the clip
FILE_MAX = 80 * 1024**2
_lock = threading.Lock()


class BrollError(RuntimeError):
    pass


class Spot(BaseModel):
    start: float
    end: float
    query: str


class ClipSpots(BaseModel):
    clip_id: str
    spots: list[Spot] = []


class SpotsOut(BaseModel):
    clips: list[ClipSpots]


SYSTEM = """You choose B-roll for short vertical videos: stock footage shown for a few seconds while the speaker keeps talking.

For each clip you get its lines with times in seconds. Pick the moments where a picture helps the viewer: the words name a concrete thing, place or action that a camera can film. Leave out moments that are abstract, emotional, funny or personal, and the payoff line: there the viewer should see the speaker's face. Fewer good moments are better than many weak ones; an empty list is a good answer.

For every moment give:
- start, end: where the words about it are spoken, 1.6 to 4.5 seconds long
- query: 2-4 English words that find that picture in a stock video library, for example "typing laptop night" or "pouring coffee". Describe a scene, not an idea. No names of people, brands or games.

Return JSON only: {"clips":[{"clip_id":"...","spots":[{"start":6.2,"end":9.0,"query":"..."}]}]}"""


def ready() -> bool:
    return bool(keys.get("PEXELS_API_KEY"))


# ------------------------------------------------------------------ choosing the moments

def lines_of(clip: dict) -> tuple[list[tuple[float, float, str]], float]:
    """The clip's phrases in output time (after cuts), and its length."""
    source = db.get("sources", clip["source_id"])
    edits = {**(clip.get("edits") or {}), "translated": None}
    kept, tl = captions.build_timeline(runner.load_words(source["id"]), clip["start"], clip["end"], edits, source["duration_s"])
    out = [(round(tl.map(c["words"][0]["start"]), 2), round(tl.map(c["words"][-1]["end"]), 2), " ".join(w["text"] for w in c["words"]))
           for c in captions.phrase_chunks(kept, edits, tl)] if kept else []
    return out, tl.duration


def how_many(duration: float) -> int:
    return max(1, min(5, round(duration / 11)))


def clean_spots(spots: list[Spot], duration: float) -> list[Spot]:
    """Keep the rules whatever the model answers: face first, short pictures, the speaker in between, not too much."""
    out: list[Spot] = []
    left = duration * SHARE
    for s in sorted(spots, key=lambda s: s.start):
        q = re.sub(r"[^\w\s\-]", " ", s.query).strip()
        a = max(FACE_FIRST_S, s.start, out[-1].end + GAP_S if out else 0)
        b = min(max(s.end, a + MIN_S) if s.end > a else s.end, a + MAX_S, duration - 0.8, a + left)
        if not q or b - a < MIN_S - 1e-6 or len(out) >= how_many(duration):
            continue
        out.append(Spot(start=round(a, 2), end=round(b, 2), query=" ".join(q.split()[:6])))
        left -= b - a
    return out


def choose(clips: list[dict], private: bool = False) -> dict[str, list[Spot]]:
    parts, length = [], {}
    for c in clips:
        lines, dur = lines_of(c)
        if not lines or dur < FACE_FIRST_S + MIN_S + 1:
            continue
        length[c["id"]] = dur
        parts.append(f"clip_id: {c['id']} (length {dur:.1f} s, up to {how_many(dur)} moments)\n" + "\n".join(f"[{a:.1f}-{b:.1f}] {t}" for a, b, t in lines))
    if not parts:
        return {}
    out, _ = llm.call_json("writer", SYSTEM, "\n\n".join(parts), SpotsOut, private=private, max_tokens=6000)
    return {c.clip_id: clean_spots(c.spots, length[c.clip_id]) for c in out.clips if c.clip_id in length}


# ------------------------------------------------------------------ finding the footage

def pick_file(video: dict) -> dict | None:
    """The smallest MP4 that is sharp enough for a 1080x1920 frame, else the sharpest there is."""
    files = [f for f in video.get("video_files") or [] if f.get("file_type") == "video/mp4" and f.get("width") and f.get("height")
             and str(f.get("link", "")).startswith("https://")]
    side = lambda f: min(f["width"], f["height"])
    good = sorted((f for f in files if side(f) >= 1080), key=side)
    return good[0] if good else max(files, key=side, default=None)


def search(query: str, seconds: float, used: set[int]) -> dict | None:
    """One stock video for these words, long enough and not used in this clip yet."""
    for orientation in ("portrait", "landscape"):
        try:
            r = httpx.get(SEARCH, params={"query": query, "orientation": orientation, "per_page": 15}, headers={"Authorization": keys.get("PEXELS_API_KEY")}, timeout=30)
        except httpx.HTTPError as e:
            raise BrollError("Pexels could not be reached. Check your connection.") from e
        if r.status_code in (401, 403):
            raise BrollError("Pexels refused the key. Check it in Settings.")
        if r.status_code == 429:
            raise BrollError("The Pexels limit for this hour is used up. Try again later.")
        if r.status_code >= 400:
            raise BrollError(f"Pexels answered with an error ({r.status_code}).")
        for v in r.json().get("videos") or []:
            if v["id"] not in used and (v.get("duration") or 0) >= seconds + 0.3 and pick_file(v):
                return v
    return None


def download(video: dict, part: Path) -> None:
    """Save a stock video to a file."""
    try:
        with httpx.stream("GET", pick_file(video)["link"], follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            size = 0
            with open(part, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    size += len(chunk)
                    if size > FILE_MAX:
                        raise BrollError("The stock video is too large.")
                    f.write(chunk)
    except httpx.HTTPError as e:
        raise BrollError("The stock video could not be downloaded.") from e


def fetch(video: dict, query: str) -> dict:
    """Download a stock video into the Studio's files (once: the same video is reused)."""
    with _lock:
        for a in studio.list_assets():
            if (a.get("stock") or {}).get("id") == video["id"]:
                return a
        studio.ASSETS.mkdir(parents=True, exist_ok=True)
        part = studio.ASSETS / f"stock_{uuid.uuid4().hex[:8]}.part"
        try:
            download(video, part)
            user = video.get("user") or {}
            return studio.add_file(part, f"{query}.mp4", stock={"id": video["id"], "by": user.get("name"), "url": video.get("url")})
        finally:
            part.unlink(missing_ok=True)


def layer(asset: dict, start: float, end: float) -> dict:
    """A picture that fills the whole 9:16 frame."""
    aspect = asset["width"] / asset["height"]
    return {"id": uuid.uuid4().hex[:10], "kind": "video", "asset": asset["id"], "start": start, "end": end, "in": 0.0, "track": 0, "auto": True,
            "x": 0.5, "y": 0.5, "w": max(1.0, math.ceil(aspect * 16 / 9 * 1000) / 1000), "rotation": 0, "opacity": 1.0}


def layers_for(spots: list[Spot]) -> list[dict]:
    out, used = [], set()
    for s in spots:
        v = search(s.query, s.end - s.start, used)
        if v:
            used.add(v["id"])
            try:
                out.append(layer(fetch(v, s.query), s.start, s.end))
            except (BrollError, ValueError) as e:       # one bad file does not stop the others
                log.warning("stock video %s: %s", v["id"], e)
    return out


# ------------------------------------------------------------------ the two ways in

def _check(clip: dict) -> bool:
    if not ready():
        raise BrollError("Add a free Pexels key in Settings first.")
    if ((db.get("jobs", clip["job_id"]) or {}).get("options") or {}).get("private"):
        raise BrollError("This project is private: searching for footage would send words from it to Pexels.")
    return True


def suggest(clip: dict) -> list[dict]:
    """For the Studio: layers the user can look at, change and undo. Nothing is saved here."""
    _check(clip)
    try:
        spots = choose([clip]).get(clip["id"]) or []
    except llm.LLMError as e:
        log.warning("choosing moments failed: %s", e)
        raise BrollError("The AI models are busy. Try again in a minute.") from e
    return layers_for(spots)


def fits(clip: dict) -> bool:
    """Only over a speaker: a screen, a game or a reaction is already the picture people came for."""
    e = clip.get("edits") or {}
    return clip.get("preview_status") == "ready" and e.get("content") != "gaming" and not e.get("studio") \
        and (clip.get("layout") or {}).get("mode") not in ("react", "stream", "custom")


def add_to(clips: list[dict]) -> int:
    """For new projects with the B-roll switch on. Returns how many clips got footage."""
    clips = [c for c in clips if fits(c)]
    if not clips:
        return 0
    _check(clips[0])
    n = 0
    for cid, spots in choose(clips).items():
        layers = layers_for(spots)
        clip = db.get("clips", cid)
        if layers and clip and not (clip["edits"] or {}).get("studio"):      # the user may have started editing
            doc = studio.clean_doc({"pieces": None, "volume": 1, "layers": layers, "audio": []}, 0, 1e9, captions.FONTS)
            db.update("clips", cid, edits={**clip["edits"], "studio": doc})
            n += 1
    return n


def prune(older_s: float = 86400) -> int:
    """Delete downloaded footage no clip uses any more (files of the last day stay, an Undo may need them)."""
    stock = [a for a in studio.list_assets() if a.get("stock")]
    if not stock:
        return 0
    text = "".join(json.dumps(r["edits"]) for r in db.query("SELECT edits FROM clips"))
    freed = 0
    for a in stock:
        p = studio.asset_path(a["id"])
        if p and a["id"] not in text and time.time() - p.stat().st_mtime > older_s:
            freed += p.stat().st_size
            studio.delete_asset(a["id"])
    return freed
