"""Studio editor: the timeline document (edits["studio"]), uploaded media, custom fonts, waveforms and filmstrips.

The document is plain JSON stored on the clip:
  pieces  main video track, source seconds in output order: [{id, a, b, speed}]  (None = automatic cut)
  volume  main track loudness, 0-2
  layers  overlays drawn bottom to top: text, image or video, each with start/end in output seconds and a position.
          Video layers (B-roll) are silent and lie under the captions; "in" is where their footage starts
  audio   extra sound (music, effects): [{id, asset, start, in, dur, volume, fade_in, fade_out}]
  frame   hand-made layout (None = automatic reframing): a template plus a facecam box and a gameplay box drawn on the
          source picture, see clean_frame()
"""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
import threading
import uuid
from pathlib import Path

from .settings import DATA, FFMPEG, FONTS
from .pipeline.media import MediaError, grab_frame, probe, run

ASSETS = DATA / "assets"
USER_FONTS = DATA / "fonts"
ASSET_MAX_BYTES = 200 * 1024**2
FONT_MAX_BYTES = 20 * 1024**2
IMAGE_EXT = {"png": "image", "jpg": "image", "jpeg": "image", "webp": "image", "gif": "image"}
AUDIO_EXT = {"mp3": "audio", "wav": "audio", "m4a": "audio", "aac": "audio", "ogg": "audio", "flac": "audio"}
VIDEO_EXT = {"mp4": "video", "mov": "video", "m4v": "video", "webm": "video"}
MAX_LAYERS, MAX_AUDIO, MAX_PIECES = 60, 12, 200
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_lock = threading.Lock()


# ------------------------------------------------------------------ helpers

def _num(v, lo: float, hi: float, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f:          # NaN
        return default
    return round(min(hi, max(lo, f)), 4)


def _color(v, default: str) -> str:
    return v.upper() if isinstance(v, str) and _HEX.match(v) else default


def _id(v) -> str:
    return v if isinstance(v, str) and _ID.match(v) else uuid.uuid4().hex[:10]


# ------------------------------------------------------------------ document

TEXT_DEFAULTS = {"text": "Text", "font": "Arial", "size": 90, "color": "#FFFFFF", "bold": True, "italic": False, "align": "center",
                 "outline": 6, "outline_color": "#000000", "shadow": False, "bg": None, "bg_opacity": 0.85,
                 "x": 0.5, "y": 0.4, "rotation": 0, "opacity": 1.0}
IMAGE_DEFAULTS = {"x": 0.5, "y": 0.5, "w": 0.5, "rotation": 0, "opacity": 1.0}


def clean_doc(doc: dict | None, lo: float, hi: float, fonts: list[str]) -> dict | None:
    """Validate a Studio document. lo/hi bound the source time the main track may use (the preview's footage)."""
    if doc is None:
        return None
    if not isinstance(doc, dict):
        raise ValueError("Studio data must be an object.")
    out: dict = {"volume": _num(doc.get("volume", 1), 0, 2, 1.0)}

    pieces = doc.get("pieces")
    if pieces:
        clean = []
        for p in list(pieces)[:MAX_PIECES]:
            a, b = _num(p.get("a"), lo, hi, lo), _num(p.get("b"), lo, hi, hi)
            if b - a < 0.05:
                continue
            clean.append({"id": _id(p.get("id")), "a": a, "b": b, "speed": _num(p.get("speed", 1), 0.25, 4, 1.0)})
        if not clean:
            raise ValueError("The main track needs at least one piece of video.")
        out["pieces"] = clean
    else:
        out["pieces"] = None

    assets = {a["id"]: a for a in list_assets()}
    layers = []
    for ly in list(doc.get("layers") or [])[:MAX_LAYERS]:
        start = _num(ly.get("start"), 0, 3600, 0)
        end = _num(ly.get("end"), 0, 3600, start + 3)
        if end - start < 0.05:
            continue
        base = {"id": _id(ly.get("id")), "start": start, "end": end, "track": int(_num(ly.get("track", 0), 0, 20, 0))}
        if ly.get("kind") == "text":
            d = TEXT_DEFAULTS
            text = str(ly.get("text") or "").replace("\r", "")[:500]
            if not text.strip():
                continue
            font = ly.get("font") if ly.get("font") in fonts else d["font"]
            layers.append({**base, "kind": "text", "text": text, "font": font,
                           "size": _num(ly.get("size", d["size"]), 12, 400, d["size"]),
                           "color": _color(ly.get("color"), d["color"]), "bold": bool(ly.get("bold", d["bold"])),
                           "italic": bool(ly.get("italic", False)),
                           "align": ly.get("align") if ly.get("align") in ("left", "center", "right") else "center",
                           "outline": _num(ly.get("outline", d["outline"]), 0, 30, d["outline"]),
                           "outline_color": _color(ly.get("outline_color"), d["outline_color"]),
                           "shadow": bool(ly.get("shadow", False)),
                           "bg": _color(ly.get("bg"), "") or None, "bg_opacity": _num(ly.get("bg_opacity", 0.85), 0, 1, 0.85),
                           "x": _num(ly.get("x", 0.5), -0.5, 1.5, 0.5), "y": _num(ly.get("y", 0.4), -0.5, 1.5, 0.4),
                           "rotation": _num(ly.get("rotation", 0), -180, 180, 0), "opacity": _num(ly.get("opacity", 1), 0, 1, 1)})
        elif ly.get("kind") in ("image", "video"):
            a = assets.get(str(ly.get("asset")))
            if not a or a["kind"] != ly["kind"]:
                continue
            if a["kind"] == "video":
                base |= {"in": _num(ly.get("in", 0), 0, max(0, (a.get("duration_s") or 0) - 0.1), 0), "auto": bool(ly.get("auto", False))}
            layers.append({**base, "kind": a["kind"], "asset": a["id"], "x": _num(ly.get("x", 0.5), -0.5, 1.5, 0.5),
                           "y": _num(ly.get("y", 0.5), -0.5, 1.5, 0.5), "w": _num(ly.get("w", 0.5), 0.02, 6 if a["kind"] == "video" else 3, 0.5),
                           "rotation": _num(ly.get("rotation", 0), -180, 180, 0), "opacity": _num(ly.get("opacity", 1), 0, 1, 1)})
    out["layers"] = layers

    sounds = []
    for s in list(doc.get("audio") or [])[:MAX_AUDIO]:
        a = assets.get(str(s.get("asset")))
        if not a or a["kind"] != "audio":
            continue
        length = a.get("duration_s") or 0
        inn = _num(s.get("in", 0), 0, max(0, length - 0.1), 0)
        dur = _num(s.get("dur", length - inn), 0.1, max(0.1, length - inn), max(0.1, length - inn))
        sounds.append({"id": _id(s.get("id")), "asset": a["id"], "start": _num(s.get("start", 0), 0, 3600, 0), "in": inn, "dur": dur,
                       "volume": _num(s.get("volume", 0.6), 0, 2, 0.6), "fade_in": _num(s.get("fade_in", 0), 0, 10, 0),
                       "fade_out": _num(s.get("fade_out", 0), 0, 10, 0), "track": int(_num(s.get("track", 0), 0, 20, 0))})
    out["audio"] = sounds
    out["frame"] = clean_frame(doc.get("frame"))
    if out["pieces"] is None and not layers and not sounds and out["volume"] == 1.0 and out["frame"] is None:
        return None
    return out


FRAME_TEMPLATES = ("split", "split_rev", "pip", "game", "cam")


def _box(v, default: dict) -> dict:
    """A rectangle on the source picture, as fractions of its width and height, kept inside the picture."""
    v = v if isinstance(v, dict) else {}
    w = _num(v.get("w", default["w"]), 0.03, 1, default["w"])
    h = _num(v.get("h", default["h"]), 0.03, 1, default["h"])
    return {"x": _num(v.get("x", default["x"]), 0, round(1 - w, 4), default["x"]),
            "y": _num(v.get("y", default["y"]), 0, round(1 - h, 4), default["y"]), "w": w, "h": h}


def clean_frame(f) -> dict | None:
    """Layout drawn by hand, for when automatic reframing guesses the webcam wrong.

    tpl        split (facecam above gameplay) | split_rev (gameplay above facecam) | pip (gameplay full screen, facecam
               in a box) | game (only the gameplay box) | cam (only the facecam box)
    cam, game  {x, y, w, h} on the source picture, 0-1
    split      share of the 9:16 frame the facecam panel gets in split layouts
    pip        {x, y, w}: centre and width of the facecam box on the 9:16 frame, 0-1; border draws a white edge
    cam_start, cam_end   output seconds the facecam shows (None = the whole clip); outside them the gameplay fills
               the frame
    """
    if not isinstance(f, dict):
        return None
    pip = f.get("pip") if isinstance(f.get("pip"), dict) else {}
    out = {"tpl": f.get("tpl") if f.get("tpl") in FRAME_TEMPLATES else "split",
           "cam": _box(f.get("cam"), {"x": 0.7, "y": 0.05, "w": 0.25, "h": 0.25}),
           "game": _box(f.get("game"), {"x": 0.2, "y": 0.0, "w": 0.6, "h": 1.0}),
           "split": _num(f.get("split", 0.38), 0.2, 0.7, 0.38),
           "pip": {"x": _num(pip.get("x", 0.72), 0, 1, 0.72), "y": _num(pip.get("y", 0.15), 0, 1, 0.15),
                   "w": _num(pip.get("w", 0.4), 0.15, 0.95, 0.4)},
           "border": bool(f.get("border", True)), "cam_start": None, "cam_end": None}
    if f.get("cam_start") is not None and f.get("cam_end") is not None:
        a, b = _num(f["cam_start"], 0, 3600, 0), _num(f["cam_end"], 0, 3600, 0)
        if b - a >= 0.1:
            out["cam_start"], out["cam_end"] = a, b
    return out


# ------------------------------------------------------------------ uploaded media

def _meta_path(aid: str) -> Path:
    return ASSETS / f"{aid}.json"


def asset_path(aid: str) -> Path | None:
    if not re.fullmatch(r"ast_[0-9a-f]{10}", aid or ""):
        return None
    m = _meta_path(aid)
    if not m.exists():
        return None
    meta = json.loads(m.read_text())
    p = ASSETS / meta["file"]
    return p if p.exists() else None


def list_assets() -> list[dict]:
    if not ASSETS.exists():
        return []
    out = []
    for m in sorted(ASSETS.glob("ast_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not re.fullmatch(r"ast_[0-9a-f]{10}\.json", m.name):      # skip waveform caches (ast_….peaks.json)
            continue
        try:
            meta = json.loads(m.read_text())
        except ValueError:
            continue
        if isinstance(meta, dict) and meta.get("id") and meta.get("kind"):
            out.append(meta)
    return out


def save_asset(name: str, data: bytes) -> dict:
    _kind(name)
    if not data:
        raise ValueError("The file is empty.")
    if len(data) > ASSET_MAX_BYTES:
        raise ValueError("Files can be up to 200 MB.")
    ASSETS.mkdir(parents=True, exist_ok=True)
    part = ASSETS / f"up_{uuid.uuid4().hex[:10]}.part"
    part.write_bytes(data)
    try:
        return add_file(part, name)
    finally:
        part.unlink(missing_ok=True)


def _kind(name: str) -> tuple[str, str]:
    ext = (name.rsplit(".", 1)[-1] if "." in name else "").lower()
    kind = IMAGE_EXT.get(ext) or AUDIO_EXT.get(ext) or VIDEO_EXT.get(ext)
    if not kind:
        raise ValueError("Use an image (PNG, JPG, WebP, GIF), a video (MP4, MOV, WebM) or a sound file (MP3, WAV, M4A, AAC, OGG, FLAC).")
    return kind, ext


def add_file(part: Path, name: str, **extra) -> dict:
    """Move a finished file in with the Studio's media and describe it."""
    kind, ext = _kind(name)
    aid = "ast_" + uuid.uuid4().hex[:10]
    path = ASSETS / f"{aid}.{ext}"
    part.replace(path)
    meta = {"id": aid, "kind": kind, "name": re.sub(r"[\x00-\x1f/\\]", "", name)[:120] or f"{kind}.{ext}", "file": path.name,
            "size_bytes": path.stat().st_size, **extra}
    try:
        if kind == "image":
            info = _probe_any(path)
            meta.update(width=info["width"], height=info["height"])
        elif kind == "video":
            info = probe(path)
            if not info["duration_s"]:
                raise MediaError("no length")
            meta.update(width=info["width"], height=info["height"], duration_s=round(info["duration_s"], 3))
            grab_frame(path, min(0.5, info["duration_s"] / 2), thumb_path(aid), width=240)
        else:
            info = _probe_any(path)
            if not info.get("duration_s"):
                raise MediaError("no audio")
            meta.update(duration_s=round(info["duration_s"], 3))
    except (MediaError, KeyError, ValueError):
        path.unlink(missing_ok=True)
        thumb_path(aid).unlink(missing_ok=True)
        raise ValueError("This file could not be read. Try another one.")
    _meta_path(aid).write_text(json.dumps(meta))
    return meta


def thumb_path(aid: str) -> Path:
    """A still of a video file, for lists and the timeline."""
    return ASSETS / f"{aid}.thumb.jpg"


def _probe_any(path: Path) -> dict:
    """Width/height for images, duration for sound (media.probe insists on a video stream)."""
    try:
        return probe(path)
    except MediaError:
        from .settings import FFPROBE
        info = json.loads(run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]).stdout)
        return {"duration_s": float(info.get("format", {}).get("duration") or 0)}


def delete_asset(aid: str) -> bool:
    p = asset_path(aid)
    if p is None:
        return False
    p.unlink(missing_ok=True)
    _meta_path(aid).unlink(missing_ok=True)
    (ASSETS / f"{aid}.peaks.json").unlink(missing_ok=True)
    thumb_path(aid).unlink(missing_ok=True)
    return True


# ------------------------------------------------------------------ fonts

def font_family(data: bytes) -> str | None:
    """Family name from a TrueType/OpenType file's name table (typographic family, else family)."""
    try:
        if data[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
            return None
        n = struct.unpack(">H", data[4:6])[0]
        for k in range(n):
            tag, _, off, _ = struct.unpack(">4sIII", data[12 + 16 * k: 28 + 16 * k])
            if tag != b"name":
                continue
            _, count, strings = struct.unpack(">HHH", data[off: off + 6])
            found: dict[int, str] = {}
            for r in range(count):
                pid, eid, lang, nid, length, soff = struct.unpack(">HHHHHH", data[off + 6 + 12 * r: off + 18 + 12 * r])
                if nid not in (1, 16) or nid in found:
                    continue
                raw = data[off + strings + soff: off + strings + soff + length]
                if pid in (0, 3):
                    text = raw.decode("utf-16-be", "ignore")
                elif pid == 1 and lang == 0:
                    text = raw.decode("mac_roman", "ignore")
                else:
                    continue
                if pid == 3 and lang not in (0x409, 0):
                    continue
                if text.strip():
                    found[nid] = text.strip()
            return found.get(16) or found.get(1)
    except (struct.error, IndexError):
        return None
    return None


def list_fonts() -> list[dict]:
    if not USER_FONTS.exists():
        return []
    out = []
    for p in sorted(USER_FONTS.glob("*.[ot]tf")):
        fam = font_family(p.read_bytes()[:2_000_000])
        if fam:
            out.append({"family": fam, "file": p.name})
    return out


def user_font_families() -> list[str]:
    return [f["family"] for f in list_fonts()]


def save_font(name: str, data: bytes) -> dict:
    ext = (name.rsplit(".", 1)[-1] if "." in name else "").lower()
    if ext not in ("ttf", "otf"):
        raise ValueError("Use a TTF or OTF font file.")
    if len(data) > FONT_MAX_BYTES:
        raise ValueError("Font files can be up to 20 MB.")
    fam = font_family(data)
    if not fam:
        raise ValueError("This doesn't look like a font file, or it has no name.")
    USER_FONTS.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name.rsplit(".", 1)[0])[:60] or "font"
    path = USER_FONTS / f"{stem}.{ext}"
    k = 2
    while path.exists() and path.read_bytes() != data:
        path = USER_FONTS / f"{stem}_{k}.{ext}"
        k += 1
    path.write_bytes(data)
    return {"family": fam, "file": path.name}


def font_path(file: str) -> Path | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.(ttf|otf)", file or ""):
        return None
    p = USER_FONTS / file
    return p if p.exists() else None


def delete_font(file: str) -> bool:
    p = font_path(file)
    if p is None:
        return False
    p.unlink()
    return True


def fonts_dir(out_dir: Path) -> Path | None:
    """A folder for libass with the bundled and the user's fonts (symlinks), or None when there are none."""
    files = [*FONTS.glob("*.[ot]tf")] if FONTS.exists() else []
    files += [*USER_FONTS.glob("*.[ot]tf")] if USER_FONTS.exists() else []
    if not files:
        return None
    d = out_dir / "fonts"
    if d.is_symlink() or d.is_file():
        d.unlink()
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for f in files:
        (d / f"{f.parent.name}_{f.name}").symlink_to(f.resolve())
    return d


# ------------------------------------------------------------------ waveform + filmstrip

def peaks(path: Path, cache: Path, per_s: int = 50) -> dict:
    """Loudness peaks (0-1), per_s values per second, cached next to the file."""
    if cache.exists() and cache.stat().st_mtime >= path.stat().st_mtime:
        return json.loads(cache.read_text())
    sr = 8000
    p = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                       capture_output=True)
    raw = p.stdout
    n = len(raw) // 2
    samples = struct.unpack(f"<{n}h", raw[: n * 2]) if n else ()
    hop = sr // per_s
    vals = [max((abs(x) for x in samples[k:k + hop]), default=0) / 32768 for k in range(0, n, hop)]
    top = max(vals, default=0) or 1
    out = {"per_s": per_s, "peaks": [round(v / top, 3) for v in vals]}
    with _lock:
        cache.write_text(json.dumps(out))
    return out


def filmstrip(video: Path, out: Path, start_s: float = 0.0, step_s: float = 1.0, height: int = 96) -> Path:
    """One frame per step_s seconds side by side in a single JPEG, for the timeline's video track."""
    if out.exists() and out.stat().st_mtime >= video.stat().st_mtime:
        return out
    info = probe(video)
    n = max(1, min(600, int(info["duration_s"] / step_s) + 1))
    run([FFMPEG, "-y", "-v", "error", "-nostdin", "-i", str(video), "-vf",
         f"fps=1/{step_s},scale=-2:{height},tile={n}x1", "-frames:v", "1", "-q:v", "6", str(out)])
    return out


_proxy_lock = threading.Lock()


def source_proxy(src: str, t0: float, t1: float, out_dir: Path) -> Path:
    """540p copy of the original footage between t0 and t1 (the preview's window), made once and reused."""
    out, tag = out_dir / "source.mp4", out_dir / "source.json"
    want = {"t0": round(t0, 3), "t1": round(t1, 3)}
    with _proxy_lock:
        if out.exists() and tag.exists() and json.loads(tag.read_text()) == want:
            return out
        tmp = out_dir / "source.tmp.mp4"
        run([FFMPEG, "-y", "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}", "-i", str(src),
             "-vf", "fps=30,scale=-2:540", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "15",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", str(tmp)])
        tmp.replace(out)
        tag.write_text(json.dumps(want))
    return out
