"""Reframing to 9:16, preview and final renders, posting kit (PRD section 9)."""
from __future__ import annotations

import json
import math
import logging
import re
import shutil
import subprocess
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .. import studio
from ..settings import FFMPEG, SOURCES
from . import captions as cap
from . import place, react
from .media import MediaError, analyse_visual, detect_facecam, grab_frame

log = logging.getLogger("render")
OUT_W, OUT_H = 1080, 1920


@lru_cache(maxsize=1)
def _has_videotoolbox() -> bool:
    try:
        out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True).stdout.decode()
        return "h264_videotoolbox" in out
    except OSError:
        return False


# ------------------------------------------------------------------ crop path

def crop_path(visual: dict, t0: float, t1: float, src_w: int, src_h: int) -> dict:
    """Decide layout and build a smooth crop-centre path from the face track.

    Each shot (stretch between camera cuts) is handled on its own: the crop jumps to the shot's main
    face exactly on the cut, then follows it with a median filter, a dead-band (moves under 4% of the
    width are ignored) and a speed limit of 8% of the frame width per second.
    Returns {"mode": "crop"|"fit"|"center", "keys": [(t, cx)]} with cx as a 0-1 fraction of source width.
    """
    if src_w / src_h <= 9 / 16 + 0.03:
        return {"mode": "center", "keys": []}
    track = visual.get("track") or []
    if visual.get("face_ratio", 0) < 0.3 or not track:
        return {"mode": "fit", "keys": []}        # wide shot / screen share: fit + blurred background
    half = (src_h * 9 / 16) / src_w / 2            # half crop width as a fraction of source width
    lo, hi = half, 1 - half
    # camera cuts and speaker changes are both places where the crop jumps instead of panning
    marks = (visual.get("cuts") or []) + (visual.get("jumps") or [])
    bounds = [t0] + sorted(c for c in marks if t0 < c < t1) + [t1]
    keys: list[tuple[float, float]] = []
    cur = None
    for a, b in zip(bounds, bounds[1:]):
        pts = [p for p in track if a - 0.01 <= p["t"] < b - 0.01]
        xs = [p["cx"] for p in pts]
        med = [sorted(xs[max(0, k - 2): k + 3])[len(xs[max(0, k - 2): k + 3]) // 2] for k in range(len(xs))]
        if med:
            start_x = min(hi, max(lo, med[0]))
        else:
            start_x = cur if cur is not None else 0.5
        if cur is not None and abs(start_x - cur) > 0.002:
            keys.append((a - 0.001, cur))          # hold until the cut, then jump
        cur = start_x
        keys.append((a, cur))
        prev_t = a
        for p, target in zip(pts, med):
            target = min(hi, max(lo, target))
            if abs(target - cur) > 0.04:
                step = 0.08 * max(0.0, p["t"] - prev_t)
                cur += max(-step, min(step, target - cur))
            keys.append((p["t"], cur))
            prev_t = p["t"]
    keys.append((t1, cur if cur is not None else 0.5))
    keys = [k for i, k in enumerate(keys) if i == 0 or k[0] > keys[i - 1][0]]
    # drop redundant keys on flat/linear stretches
    slim = [keys[0]]
    for k in range(1, len(keys) - 1):
        if abs(keys[k][1] - slim[-1][1]) > 0.002 or abs(keys[k + 1][1] - keys[k][1]) > 0.002:
            slim.append(keys[k])
    slim.append(keys[-1])
    return {"mode": "crop", "keys": [(round(t, 3), round(x, 4)) for t, x in slim]}


def _x_expr(keys: list[tuple[float, float]], src_w: int, crop_w: int) -> str:
    """Piecewise-linear crop x as a flat sum (no nested ifs): x0 + sum(dx * clip((t-ti)/dt, 0, 1))."""
    def px(cx: float) -> float:
        return min(src_w - crop_w, max(0.0, cx * src_w - crop_w / 2))
    if not keys:
        return f"{(src_w - crop_w) / 2:.1f}"
    terms = [f"{px(keys[0][1]):.1f}"]
    for (ta, xa), (tb, xb) in zip(keys, keys[1:]):
        dx = px(xb) - px(xa)
        if abs(dx) < 0.5:
            continue
        dt = max(0.001, tb - ta)
        terms.append(f"{dx:.1f}*clip((t-{ta:.3f})/{dt:.3f},0,1)")
    return "+".join(terms).replace("+-", "-")


def _frame_filters(layout: dict, src_w: int, src_h: int, out_w: int, out_h: int, keys_out: list[tuple[float, float]]) -> str:
    """Filter chain [in] -> [framed] producing out_w x out_h."""
    mode = layout["mode"]
    if mode == "fit":
        return (f"split[bgs][fgs];[bgs]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},"
                f"boxblur=24:2,eq=brightness=-0.12[bg];[fgs]scale={out_w}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    if mode == "center":
        return f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h}"
    if mode == "react":
        crop_w = int(src_h * 9 / 16 / 2) * 2
        face = f"crop={crop_w}:{src_h}:x='{_x_expr(keys_out, src_w, crop_w)}':y=0,scale={out_w}:{out_h}"
        return react.filters(layout["segs"], layout["cam"], face, src_w, src_h, out_w, out_h, layout["fps"])
    if mode == "custom":
        return _custom_filters(layout["frame"], src_w, src_h, out_w, out_h, layout.get("timed", False))
    if mode == "stream":
        # facecam on top, gameplay below (the standard stream-clip split)
        cam = layout["cam"]
        top = int(out_h * STREAM_CAM_FRAC / 2) * 2
        bot = out_h - top
        cx, cy, cw, ch = (cam["x"] * src_w, cam["y"] * src_h, cam["w"] * src_w, cam["h"] * src_h)
        want = out_w / top                       # crop the cam box to the top panel's shape
        if cw / ch > want:
            cx, cw = cx + (cw - ch * want) / 2, ch * want
        else:
            cy, ch = cy + (ch - cw / want) * 0.35, cw / want
        gw = min(src_w, src_h * out_w / bot)
        if layout.get("gx") is None:
            # keep the webcam out of the gameplay crop: slide the crop away from the cam's side
            centre = src_w / 2 - gw / 2
            cam_l, cam_r = cam["x"] * src_w, (cam["x"] + cam["w"]) * src_w
            if cam_r > centre + gw > cam_l and cam_l > src_w / 2:
                centre = cam_l - gw
            elif cam_l < centre < cam_r and cam_r < src_w / 2:
                centre = cam_r
            gx = min(src_w - gw, max(0.0, centre))
        else:
            gx = min(src_w - gw, max(0.0, layout["gx"] * src_w - gw / 2))
        e = lambda v: int(v / 2) * 2
        return (f"split[cams][games];[cams]crop={e(cw)}:{e(ch)}:{e(cx)}:{e(cy)},scale={out_w}:{top}[cam];"
                f"[games]crop={e(gw)}:{src_h}:{e(gx)}:0,scale={out_w}:{bot}[game];[cam][game]vstack")
    crop_w = int(src_h * 9 / 16 / 2) * 2
    return f"crop={crop_w}:{src_h}:x='{_x_expr(keys_out, src_w, crop_w)}':y=0,scale={out_w}:{out_h}"


def _cover(box: dict, sw: int, sh: int, aspect: float) -> tuple[int, int, int, int]:
    """The largest part of a source box with the given shape (w/h), centred in it: (w, h, x, y) in even pixels.
    Same rule as coverBox() in frontend/components/studio/frame.ts."""
    x, y, w, h = box["x"] * sw, box["y"] * sh, box["w"] * sw, box["h"] * sh
    if w / h > aspect:
        x, w = x + (w - h * aspect) / 2, h * aspect
    else:
        y, h = y + (h - w / aspect) / 2, w / aspect
    e = lambda v: max(2, int(v / 2) * 2)
    return e(w), e(h), int(x / 2) * 2, int(y / 2) * 2


def frame_geometry(fr: dict, sw: int, sh: int, W: int, H: int) -> dict:
    """Where each source box lands on the W x H frame for a hand-made layout.
    Returns {"cam": (crop, (dx, dy, dw, dh)) | None, "game": ..., "full": ...}; crop = (w, h, x, y) on the source.
    "full" is the gameplay-only frame used while the facecam is hidden. Mirrors frameGeometry() in the Studio."""
    e = lambda v: max(2, int(v / 2) * 2)
    tpl = fr["tpl"]
    g = fr["game"]
    fw = min(sw, sh * W / H)                       # gameplay-only: full height, centred on the gameplay box
    fx = min(sw - fw, max(0.0, (g["x"] + g["w"] / 2) * sw - fw / 2))
    full = ((e(fw), e(sh) if sh % 2 == 0 else sh - 1, int(fx / 2) * 2, 0), (0, 0, W, H))
    out = {"cam": None, "game": None, "full": full}
    if tpl in ("split", "split_rev"):
        ch = e(H * fr["split"])
        gh = H - ch
        cam_y, game_y = (0, ch) if tpl == "split" else (gh, 0)
        out["cam"] = (_cover(fr["cam"], sw, sh, W / ch), (0, cam_y, W, ch))
        out["game"] = (_cover(g, sw, sh, W / gh), (0, game_y, W, gh))
    elif tpl == "pip":
        c = fr["cam"]
        aspect = (c["w"] * sw) / (c["h"] * sh)
        pw = e(fr["pip"]["w"] * W)
        ph = min(e(pw / aspect), e(H * 0.9))
        px = int(min(W - pw, max(0, fr["pip"]["x"] * W - pw / 2)) / 2) * 2
        py = int(min(H - ph, max(0, fr["pip"]["y"] * H - ph / 2)) / 2) * 2
        out["game"] = (_cover(g, sw, sh, W / H), (0, 0, W, H))
        out["cam"] = (_cover(c, sw, sh, pw / ph), (px, py, pw, ph))
    elif tpl == "game":
        out["game"] = (_cover(g, sw, sh, W / H), (0, 0, W, H))
    else:
        out["cam"] = (_cover(fr["cam"], sw, sh, W / H), (0, 0, W, H))
    return out


def _custom_filters(fr: dict, sw: int, sh: int, W: int, H: int, timed: bool) -> str:
    """Filter graph for a hand-made layout. With timed=True the facecam shows only between cam_start and cam_end
    (output seconds); the rest of the time the gameplay fills the frame."""
    geo = frame_geometry(fr, sw, sh, W, H)
    crop = lambda c: f"crop={c[0]}:{c[1]}:{c[2]}:{c[3]}"
    fit = lambda c, w, h: f"{crop(c)},scale={w}:{h},setsar=1"
    tpl = fr["tpl"]
    on = timed and fr.get("cam_start") is not None and tpl != "game"
    win = f"between(t,{fr['cam_start']:.3f},{fr['cam_end']:.3f})" if on else ""
    if tpl == "game":
        return fit(geo["game"][0], W, H)
    if tpl == "pip":
        (gc, _), (cc, (px, py, pw, ph)) = geo["game"], geo["cam"]
        b = max(2, int(W * 0.006) // 2 * 2) if fr.get("border") else 0
        pad = f",pad={pw + 2 * b}:{ph + 2 * b}:{b}:{b}:white" if b else ""
        ov = f"overlay={px - b}:{py - b}" + (f":enable='{win}'" if on else "")
        return f"split[fcs][fgs];[fcs]{fit(cc, pw, ph)}{pad}[fcam];[fgs]{fit(gc, W, H)}[fgame];[fgame][fcam]{ov}"
    if tpl == "cam":
        if not on:
            return fit(geo["cam"][0], W, H)
        return (f"split[fcs][ffs];[fcs]{fit(geo['cam'][0], W, H)}[fcomp];[ffs]{fit(geo['full'][0], W, H)}[ffull];"
                f"[ffull][fcomp]overlay=0:0:enable='{win}'")
    (cc, (_, _, _, chh)), (gc, (_, _, _, ghh)) = geo["cam"], geo["game"]
    stack = "[fcam][fgame]vstack" if tpl == "split" else "[fgame][fcam]vstack"
    g = [f"[fcs]{fit(cc, W, chh)}[fcam]", f"[fgs]{fit(gc, W, ghh)}[fgame]"]
    if not on:
        return ";".join(["split[fcs][fgs]"] + g + [stack])
    return ";".join(["split=3[fcs][fgs][ffs]"] + g + [stack + "[fcomp]", f"[ffs]{fit(geo['full'][0], W, H)}[ffull]",
                                                     f"[ffull][fcomp]overlay=0:0:enable='{win}'"])


def resolve_layout(clip: dict, source: dict, visual: dict, t0: float, t1: float) -> dict:
    edits = clip.get("edits") or {}
    fr = (edits.get("studio") or {}).get("frame")
    if fr:
        return {"mode": "custom", "frame": fr, "keys": []}
    choice = edits.get("layout") or "auto"
    gaming = edits.get("content") == "gaming"
    cam = edits.get("facecam") or visual.get("facecam")
    if cam and (choice == "stream" or (choice == "auto" and gaming)):
        return {"mode": "stream", "cam": cam, "gx": float(edits["crop_x"]) if edits.get("crop_x") is not None else None, "keys": []}
    if gaming and choice in ("auto", "stream"):
        return {"mode": "fit", "keys": []}       # gameplay without a facecam: whole picture over a blurred fill
    plan = visual.get("react") if choice == "auto" and edits.get("crop_x") is None else None
    if plan:             # the crop must also jump wherever the framing changes
        visual = {**visual, "cuts": sorted({*(visual.get("cuts") or []), *(s["a"] for s in plan["segs"])})}
    auto = crop_path(visual, t0, t1, source["width"], source["height"])
    if auto["mode"] == "center":
        return auto
    if plan:             # reaction video: the screen and the creator, each when it matters
        return {"mode": "react", "segs": plan["segs"], "cam": plan["cam"], "keys": auto["keys"] or [(t0, 0.5), (t1, 0.5)]}
    if choice == "fit":
        return {"mode": "fit", "keys": []}
    if edits.get("crop_x") is not None:
        half = (source["height"] * 9 / 16) / source["width"] / 2
        cx = min(1 - half, max(half, float(edits["crop_x"])))
        return {"mode": "crop", "keys": [(t0, cx), (t1, cx)]}
    if choice == "crop" and auto["mode"] == "fit":
        return {"mode": "crop", "keys": [(t0, 0.5), (t1, 0.5)]}
    return auto


# ------------------------------------------------------------------ colour grade

ADJUST_KEYS = {"brightness": (-100, 100), "contrast": (-100, 100), "saturation": (-100, 100), "warmth": (-100, 100),
               "tint": (-100, 100), "sharpen": (0, 100), "vignette": (0, 100)}


def clean_adjust(d: dict) -> dict:
    out = {}
    for k, v in (d or {}).items():
        if k in ADJUST_KEYS and v is not None:
            lo, hi = ADJUST_KEYS[k]
            out[k] = int(round(min(hi, max(lo, float(v)))))
        elif k == "look" and (v is None or (isinstance(v, str) and len(v) <= 20)):
            out[k] = v
    return out


def grade_params(adjust: dict | None, polish: bool) -> dict:
    """Slider values -> per-channel line (slope, intercept) + 3x3 colour matrix.

    Same maths as gradeParams() in frontend/components/Player.tsx (SVG feComponentTransfer + feColorMatrix
    on 0-1 sRGB values), so the preview matches the export.
    """
    a = adjust or {}
    b, c, s = a.get("brightness", 0) / 100, a.get("contrast", 0) / 100, a.get("saturation", 0) / 100
    w, ti = a.get("warmth", 0) / 100, a.get("tint", 0) / 100
    B = 1 + 0.5 * b
    C = 1 + 0.6 * c
    S = max(0.0, 1 + s)
    if polish:
        C *= 1.05
        S *= 1.06
    slope, intercept = B * C, 0.5 * (1 - C)
    sat = [[0.213 + 0.787 * S, 0.715 - 0.715 * S, 0.072 - 0.072 * S],
           [0.213 - 0.213 * S, 0.715 + 0.285 * S, 0.072 - 0.072 * S],
           [0.213 - 0.213 * S, 0.715 - 0.715 * S, 0.072 + 0.928 * S]]
    gains = [1 + 0.12 * w, 1 - 0.10 * ti, 1 - 0.12 * w]
    m = [[gains[r] * sat[r][col] for col in range(3)] for r in range(3)]
    return {"slope": slope, "intercept": intercept, "matrix": m,
            "sharpen": a.get("sharpen", 0) / 100, "vignette": a.get("vignette", 0) / 100}


def grade_filters(adjust: dict | None, polish: bool) -> str | None:
    p = grade_params(adjust, polish)
    out = []
    if abs(p["slope"] - 1) > 1e-3 or abs(p["intercept"]) > 1e-3:
        e = f"clip(val*{p['slope']:.4f}{p['intercept'] * 255:+.2f},0,255)"
        out.append(f"lutrgb=r='{e}':g='{e}':b='{e}'")
    m = p["matrix"]
    if any(abs(m[r][c] - (1 if r == c else 0)) > 1e-3 for r in range(3) for c in range(3)):
        names = "rgb"
        out.append("colorchannelmixer=" + ":".join(f"{names[r]}{names[c]}={m[r][c]:.4f}" for r in range(3) for c in range(3)))
    if p["vignette"] > 0:
        out.append(f"vignette=angle={0.15 + 0.85 * p['vignette']:.3f}")
    if p["sharpen"] > 0:
        out.append(f"unsharp=5:5:{1.6 * p['sharpen']:.2f}:5:5:0")
    return ",".join(out) or None


def _visual_for(clip: dict, source: dict, t0: float, t1: float) -> dict:
    """Talking video: shots + faces + active speaker. Gaming: only the facecam box (much cheaper)."""
    edits = clip.get("edits") or {}
    if (edits.get("studio") or {}).get("frame") or source.get("origin") == "script":
        # hand-made layout, or footage already cut to 9:16: nothing to detect
        return {"facecam": (clip.get("layout") or {}).get("facecam"), "face_ratio": None, "two_face_ratio": None,
                "track": [], "cuts": [], "jumps": []}
    if edits.get("content") == "gaming" or edits.get("layout") == "stream":
        # the box the preview used (so the export matches what the user saw), else detect it now
        cam = edits.get("facecam") or (clip.get("layout") or {}).get("facecam") or detect_facecam(source["path"], t0, t1)
        if edits.get("content") == "gaming":
            return {"facecam": cam, "face_ratio": None, "two_face_ratio": None, "track": [], "cuts": [], "jumps": []}
        v = analyse_visual(source["path"], t0, t1)
        return {**v, "facecam": cam}
    return analyse_visual(source["path"], t0, t1)


def _react_plan(clip: dict, source: dict, visual: dict, t0: float, t1: float) -> dict | None:
    """Which moments show the screen and which the creator, for videos with a webcam box in the picture."""
    edits = clip.get("edits") or {}
    if edits.get("content") == "gaming" or (edits.get("layout") or "auto") != "auto" or (edits.get("studio") or {}).get("frame"):
        return None
    if source["width"] / source["height"] < 1.2:
        return None
    try:
        ov = react.overlay_for(source, SOURCES / source["id"])
        segs = react.plan(source, ov, visual, t0, t1) if ov else None
    except Exception as e:          # an extra: the ordinary framing must always work
        log.warning("reaction framing skipped: %s", e)
        return None
    return {"cam": ov["box"], "segs": segs} if segs else None


# ------------------------------------------------------------------ ffmpeg runner

def _run_ffmpeg(args: list[str], cwd: Path, total_s: float, progress: Callable[[float], None]) -> None:
    cmd = [FFMPEG, "-y", "-v", "error", "-nostdin", "-progress", "pipe:1", *args]
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in p.stdout:
        m = re.match(r"out_time_us=(\d+)", line)
        if m and total_s > 0:
            progress(min(0.99, int(m.group(1)) / 1e6 / total_s))
    err = p.stderr.read()
    if p.wait() != 0:
        raise MediaError("ffmpeg render failed: " + err[-1500:])


STREAM_CAM_FRAC = 0.38      # share of the 9:16 frame the facecam gets in the stream layout
RESOLUTIONS = {720: (720, 1280, 6), 1080: (1080, 1920, 11), 1440: (1440, 2560, 20), 2160: (2160, 3840, 40)}  # w, h, Mbps
AUDIO_KBPS = (128, 192, 256, 320)
CONTAINERS = ("mp4", "mov")


def _venc(preview: bool, mbps: int = 11) -> list[str]:
    if preview:
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-g", "15", "-pix_fmt", "yuv420p"]
    if _has_videotoolbox():
        return ["-c:v", "h264_videotoolbox", "-b:v", f"{mbps}M", "-maxrate", f"{int(mbps * 1.1) + 1}M", "-profile:v", "high", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "17", "-maxrate", f"{int(mbps * 1.1) + 1}M", "-bufsize", f"{mbps * 2}M",
            "-profile:v", "high", "-pix_fmt", "yuv420p"]


# ------------------------------------------------------------------ preview (540p, clean)

def render_preview(source: dict, clip: dict, out_dir: Path, progress: Callable[[float], None] = lambda p: None) -> dict:
    """Reframed 540x960 preview without captions or cuts, padded so the editor can trim without re-rendering.
    The web player overlays captions and skips cut segments live."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pad = 10.0   # room to adjust the cut in the editor without re-rendering
    pieces = cap.studio_pieces(clip.get("edits")) or []
    t0 = max(0.0, min([clip["start"]] + [p["a"] for p in pieces]) - pad)
    t1 = min(source["duration_s"], max([clip["end"]] + [p["b"] for p in pieces]) + pad)
    visual = _visual_for(clip, source, t0, t1)
    visual["react"] = _react_plan(clip, source, visual, t0, t1)
    (out_dir / "visual.json").write_text(json.dumps({"t0": t0, "t1": t1, **visual}))
    layout = resolve_layout(clip, source, visual, t0, t1)
    layout_t = dict(layout)          # still in the video's own time
    keys = [(round(t - t0, 3), x) for t, x in layout["keys"]]
    if layout["mode"] == "react":
        layout |= {"fps": 30, "segs": [{**s, "a": s["a"] - t0, "b": s["b"] - t0} for s in layout["segs"]]}
    vf = _frame_filters(layout, source["width"], source["height"], 540, 960, keys)
    fps = 30
    _run_ffmpeg(["-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}", "-i", source["path"],
                 "-filter_complex", f"[0:v]fps={fps},{vf},format=yuv420p[v]", "-map", "[v]", "-map", "0:a:0?",
                 *_venc(True), "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-movflags", "+faststart", "preview.mp4"],
                out_dir, t1 - t0, progress)
    grab_frame(out_dir / "preview.mp4", min(clip["start"] - t0 + 1.0, t1 - t0 - 0.1), out_dir / "thumb.jpg")
    spot = place.positions(layout_t, visual, clip["start"], clip["end"], source["width"] / source["height"])
    return {"preview_start": t0, "preview_end": t1, "place": spot, "layout": {"mode": layout["mode"], "face_ratio": visual.get("face_ratio"),
                                                              "two_face_ratio": visual.get("two_face_ratio"),
                                                              "facecam": visual.get("facecam"),
                                                              **({"react": visual["react"]} if layout["mode"] == "react" else {})}}


# ------------------------------------------------------------------ final render

def clip_caption_data(clip: dict, words: list[dict], duration: float) -> dict:
    """Timeline + caption chunks for a clip (shared by the editor preview and the final render)."""
    edits = clip.get("edits") or {}
    meta = clip.get("meta") or {}
    kept, tl = cap.build_timeline(words, clip["start"], clip["end"], edits, duration)
    style = clip.get("caption_style") or "bold_pop"
    if edits.get("translated"):
        phrases = [p for p in edits["translated"] if p["end"] > clip["start"] - 0.05 and p["start"] < clip["end"] + 0.05]
        chunks = cap.translated_chunks(phrases, style, edits)
        srt_chunks = cap.translated_chunks(phrases, "minimal")
    else:
        chunks = cap.chunk_words(kept, edits, style, meta.get("keywords"), tl)
        srt_chunks = cap.phrase_chunks(kept, edits, tl)
    if not cap.toggles_of(edits)["captions"]:
        chunks = []          # burned-in captions off; the SRT sidecar is still written
    return {"kept": kept, "timeline": tl, "chunks": chunks, "srt_chunks": srt_chunks}


def _punch_ins(chunks: list[dict], tl: cap.Timeline) -> list[tuple[float, float]]:
    """105-115% zoom on emphasised words, max one per 4 s, not during the hook headline."""
    out: list[tuple[float, float]] = []
    for c in chunks:
        if not any(w["key"] for w in c["words"]):
            continue
        a = tl.map(c["start"])
        b = min(tl.map(c["end"]) + 0.25, a + 1.6)
        if a < 3.0 or b - a < 0.4 or (out and a - out[-1][0] < 4.0):
            continue
        out.append((round(a, 3), round(b, 3)))
    return out


def logo_overlay(logo: dict | None, out_w: int, out_h: int) -> tuple[str, str, str] | None:
    """(logo file, filter for the logo input, overlay filter) for a brand logo, or None.
    logo = {brand, x, y, scale, opacity}: centre position and width as fractions of the output frame."""
    from .. import brands
    if not logo or not logo.get("brand"):
        return None
    path = brands.logo_path(str(logo["brand"]))
    if not path.exists():
        return None
    lg = brands.clean_logo(logo)
    w = max(8, int(out_w * lg["scale"]) // 2 * 2)
    prep = f"scale={w}:-2,format=rgba,colorchannelmixer=aa={lg['opacity']:.2f}"
    ov = (f"overlay=x='min(max(0,{lg['x']:.4f}*W-w/2),W-w)':y='min(max(0,{lg['y']:.4f}*H-h/2),H-h)'"
          ":shortest=1:format=auto")
    return str(path), prep, ov


def render_final(source: dict, clip: dict, words: list[dict], out_dir: Path,
                 progress: Callable[[float], None] = lambda p: None, opts: dict | None = None) -> dict:
    opts = opts or {}
    OUT_W, OUT_H, mbps = RESOLUTIONS.get(int(opts.get("height") or 1080), RESOLUTIONS[1080])
    audio_kbps = int(opts.get("audio_kbps") or 192)
    audio_kbps = audio_kbps if audio_kbps in AUDIO_KBPS else 192
    ext = opts.get("container") if opts.get("container") in CONTAINERS else "mp4"
    out_name = f"clip.{ext}"
    out_dir.mkdir(parents=True, exist_ok=True)
    edits = clip.get("edits") or {}
    meta = clip.get("meta") or {}
    tog = cap.toggles_of(edits)
    data = clip_caption_data(clip, words, source["duration_s"])
    tl: cap.Timeline = data["timeline"]
    if tl.duration < 1.0:
        raise MediaError("Nothing left to render: every word in this clip is cut.")
    hook = (edits.get("hook_text") if edits.get("hook_text") is not None else meta.get("on_screen_hook_text")) if tog["hook_text"] else None
    style = clip.get("caption_style") or "bold_pop"
    (out_dir / "captions.ass").write_text(cap.build_ass(data["chunks"], tl, style, hook, edits), encoding="utf-8")
    (out_dir / "captions.srt").write_text(cap.build_srt(data["srt_chunks"], tl), encoding="utf-8")

    seg0, seg1 = min(a for a, _ in tl.segments), max(b for _, b in tl.segments)
    in_start = max(0.0, seg0 - 0.5)
    visual = _visual_for(clip, source, seg0, seg1)
    visual["react"] = (clip.get("layout") or {}).get("react")       # exactly what the preview showed
    layout = {**resolve_layout(clip, source, visual, seg0, seg1), "timed": True}
    dedup = output_keys(layout["keys"], tl)
    fps = 60 if source.get("fps", 30) >= 50 else 30

    if layout["mode"] == "react":
        layout |= {"fps": fps, "segs": react.output_segments(layout["segs"], tl)}

    n = len(tl.segments)
    g = [f"[0:v]fps={fps},split={n}" + "".join(f"[vs{k}]" for k in range(n)),
         f"[0:a]aresample=48000,asplit={n}" + "".join(f"[as{k}]" for k in range(n))]
    for k, ((a, b), sp) in enumerate(zip(tl.segments, tl.speeds)):
        g.append(f"[vs{k}]trim=start={a - in_start:.3f}:end={b - in_start:.3f},setpts=(PTS-STARTPTS)/{sp:.4f}[v{k}]")
        g.append(f"[as{k}]atrim=start={a - in_start:.3f}:end={b - in_start:.3f},asetpts=PTS-STARTPTS{atempo(sp)}[a{k}]")
    g.append("".join(f"[v{k}][a{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")

    chain = ([f"fps={fps}"] if tl.custom else []) + [_frame_filters(layout, source["width"], source["height"], OUT_W, OUT_H, dedup)]
    grade = grade_filters(edits.get("adjust"), tog["color"])
    if grade:
        chain.append(grade)
    zooms = _punch_ins(data["chunks"], tl) if tog["punch_in"] else []
    if layout["mode"] == "react":      # no zoom on the split picture
        zooms = [(a, b) for a, b in zooms if not any(s["kind"] in ("split", "content") and s["a"] < b and s["b"] > a for s in layout["segs"])]
    if zooms:
        z = "1+0.1*(" + "+".join(f"between(in_time,{a},{b})" for a, b in zooms) + ")"
        chain.append(f"zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={OUT_W}x{OUT_H}:fps={fps}")
    fonts = ":fontsdir=fonts" if studio.fonts_dir(out_dir) else ""
    g.append("[vc]" + ",".join(chain) + "[vf]")
    last = "[vf]"
    logo_in: list[str] = []
    logo = logo_overlay(edits.get("logo"), OUT_W, OUT_H)
    doc = edits.get("studio") or {}
    extra_in: list[str] = []
    next_in = 1 + (1 if logo else 0)
    last, next_in = video_overlays(g, last, doc.get("layers") or [], tl.duration, OUT_W, OUT_H, fps, extra_in, next_in)
    if data["chunks"] or hook:
        g.append(f"{last}ass=captions.ass{fonts}[vt]")
        last = "[vt]"
    if logo:
        logo_in = ["-loop", "1", "-framerate", str(fps), "-i", logo[0]]
        g.append(f"[1:v]{logo[1]}[lg]")
        g.append(f"{last}[lg]{logo[2]}[vl]")
        last = "[vl]"
    last, n_in = studio_overlays(g, last, doc.get("layers") or [], out_dir, OUT_W, OUT_H, fps, fonts, extra_in, next_in)
    if tog["progress_bar"]:
        g.append(f"color=c=0xFFE600:s={OUT_W}x{max(6, OUT_H // 192)}:r={fps}:d={tl.duration + 1:.2f}[bar]")
        g.append(f"{last}[bar]overlay=x='-W+W*t/{tl.duration:.3f}':y=0:shortest=1[vp]")
        last = "[vp]"
    g.append(f"{last}format=yuv420p[v]")
    # light noise reduction on the speech, the Studio's music and sounds mixed in, then -14 LUFS with a -1 dBTP limiter
    vol = float(doc.get("volume", 1.0))
    g.append(f"[ac]afftdn=nr=6:nf=-45,aformat=channel_layouts=stereo,volume={vol:.3f}[voice]")
    mix = ["[voice]"]
    for j, snd in enumerate(doc.get("audio") or []):
        path = studio.asset_path(snd["asset"])
        if path is None or snd["start"] >= tl.duration:
            continue
        extra_in += ["-i", str(path)]
        ms = int(snd["start"] * 1000)
        f = (f"[{n_in}:a]atrim=start={snd['in']:.3f}:end={snd['in'] + snd['dur']:.3f},asetpts=PTS-STARTPTS,"
             f"aresample=48000,aformat=channel_layouts=stereo,volume={snd['volume']:.3f}")
        if snd.get("fade_in"):
            f += f",afade=t=in:st=0:d={snd['fade_in']:.3f}"
        if snd.get("fade_out"):
            f += f",afade=t=out:st={max(0.0, snd['dur'] - snd['fade_out']):.3f}:d={snd['fade_out']:.3f}"
        g.append(f + f",adelay={ms}|{ms}[m{j}]")
        mix.append(f"[m{j}]")
        n_in += 1
    if len(mix) > 1:
        g.append("".join(mix) + f"amix=inputs={len(mix)}:normalize=0:duration=first:dropout_transition=0[mx]")
    g.append(f"{'[mx]' if len(mix) > 1 else '[voice]'}loudnorm=I=-14:TP=-1:LRA=11,aresample=48000[a]")

    (out_dir / "graph.txt").write_text(";\n".join(g))
    _run_ffmpeg(["-ss", f"{in_start:.3f}", "-t", f"{seg1 - in_start + 0.5:.3f}", "-i", source["path"], *logo_in, *extra_in,
                 "-filter_complex", ";".join(g), "-map", "[v]", "-map", "[a]", "-r", str(fps), *_venc(False, mbps),
                 "-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ar", "48000", "-ac", "2", "-t", f"{tl.duration:.3f}",
                 "-movflags", "+faststart", out_name], out_dir, tl.duration, progress)

    grab_frame(out_dir / out_name, min(1.2, tl.duration / 2), out_dir / "cover.jpg", width=1080)
    title = meta.get("title") or "clip"
    tags = " ".join(meta.get("hashtags") or [])
    hook_line = meta.get("hook_line") or ""
    post = (
        "=== YouTube Shorts ===\n"
        f"Title: {title[:95]}\nDescription: {hook_line}\n{tags} #Shorts\n\n"
        "=== TikTok ===\n"
        f"{hook_line or title} {tags}\n\n"
        "=== Instagram Reels ===\n"
        f"{title}\n.\n{hook_line}\n.\n{tags}\n"
    )
    (out_dir / "post.txt").write_text(post, encoding="utf-8")
    metadata = {"title": title, "hook_line": hook_line, "on_screen_hook_text": hook, "hashtags": meta.get("hashtags") or [],
                "caption_language": clip.get("caption_lang"), "duration_s": round(tl.duration, 2),
                "source_start": clip["start"], "source_end": clip["end"], "score": meta.get("total"),
                "scores": meta.get("scores"), "why": meta.get("why"), "layout": layout["mode"],
                "format": {"width": OUT_W, "height": OUT_H, "fps": fps, "container": ext, "video": "H.264 High yuv420p",
                           "audio": f"AAC 48 kHz stereo {audio_kbps}k, -14 LUFS"}}
    (out_dir / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    slug = re.sub(r"[^\w\-]+", "_", title, flags=re.UNICODE).strip("_")[:50] or "clip"
    kit = out_dir / f"{slug}_posting_kit.zip"
    with zipfile.ZipFile(kit, "w", zipfile.ZIP_STORED) as z:
        for name in (out_name, "captions.srt", "captions.ass", "cover.jpg", "post.txt", "metadata.json"):
            z.write(out_dir / name, f"{slug}/{name if name != out_name else slug + '.' + ext}")
    return {"path": str(out_dir / out_name), "kit_path": str(kit), "duration_s": round(tl.duration, 2),
            "size_bytes": (out_dir / out_name).stat().st_size, "slug": slug, "ext": ext,
            "has_captions": bool(data["srt_chunks"])}


def atempo(speed: float) -> str:
    """Audio speed change that keeps the pitch (atempo takes 0.5-2 per stage)."""
    if abs(speed - 1) < 1e-6:
        return ""
    stages, s = [], speed
    while s > 2:
        stages.append(2.0)
        s /= 2
    while s < 0.5:
        stages.append(0.5)
        s /= 0.5
    stages.append(s)
    return "," + ",".join(f"atempo={x:.4f}" for x in stages)


def _interp(keys: list[tuple[float, float]], t: float) -> float:
    if t <= keys[0][0]:
        return keys[0][1]
    for (ta, xa), (tb, xb) in zip(keys, keys[1:]):
        if ta <= t <= tb:
            return xa + (xb - xa) * (t - ta) / max(1e-6, tb - ta)
    return keys[-1][1]


def output_keys(keys: list[tuple[float, float]], tl: cap.Timeline) -> list[tuple[float, float]]:
    """Crop keys (source time) moved onto the output timeline, piece by piece, so cuts, reordered pieces and
    speed changes all keep the crop on the right face. At a cut the crop holds, then jumps 1 ms later."""
    if not keys:
        return []
    pts: list[tuple[float, float]] = []
    for (a, b), off, sp in zip(tl.segments, tl.offsets, tl.speeds):
        inside = [(a, _interp(keys, a))] + [(t, x) for t, x in keys if a < t < b] + [(b, _interp(keys, b))]
        pts += [(round(off + (t - a) / sp, 3), x) for t, x in inside]
    dedup: list[tuple[float, float]] = []
    for t, x in pts:
        if dedup and t - dedup[-1][0] < 0.0005:
            if abs(x - dedup[-1][1]) > 0.002:
                dedup.append((dedup[-1][0] + 0.001, x))
            continue
        dedup.append((t, x))
    return dedup


def _ass_text_layers(layers: list[dict]) -> str:
    """ASS file for Studio text layers. Same placement rules as the web preview: (x, y) is the anchor point
    (centre, or the left/right edge for left/right aligned text), size is in pixels of a 1080-wide frame."""
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {cap.W}\nPlayResY: {cap.H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n")
    styles, events = [], []
    for n, ly in enumerate(layers):
        a = int(round((1 - ly["opacity"]) * 255))
        size = round(ly["size"])
        primary = cap._ass_color(ly["color"], a)
        if ly.get("bg"):
            box_a = int(round((1 - ly["bg_opacity"] * ly["opacity"]) * 255))
            border, outline, out_col, back, shadow = 3, round(size * 0.18), cap._ass_color(ly["bg"], box_a), cap._ass_color(ly["bg"], box_a), 0
        else:
            border, outline, out_col = 1, ly["outline"], cap._ass_color(ly["outline_color"], a)
            back = cap._ass_color("#000000", min(255, a + 0x60))
            shadow = round(size * 0.06) if ly.get("shadow") else 0
        an = {"left": 4, "center": 5, "right": 6}[ly["align"]]
        styles.append(f"Style: L{n},{ly['font']},{size},{primary},{primary},{out_col},{back},{-1 if ly['bold'] else 0},"
                      f"{-1 if ly['italic'] else 0},0,0,100,100,0,0,{border},{outline},{shadow},{an},0,0,0,1")
        text = "\\N".join(cap._esc(line) for line in ly["text"].split("\n"))
        x, y = round(ly["x"] * cap.W), round(ly["y"] * cap.H)
        rot = f"\\frz{-ly['rotation']:.1f}" if ly["rotation"] else ""
        events.append(f"Dialogue: {n},{cap._ts(ly['start'])},{cap._ts(ly['end'])},L{n},,0,0,0,,{{\\pos({x},{y}){rot}}}{text}")
    return head + "\n".join(styles) + "\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(events) + "\n"


def video_overlays(g: list[str], last: str, layers: list[dict], duration: float, out_w: int, out_h: int, fps: int,
                   inputs: list[str], next_in: int) -> tuple[str, int]:
    """Draw the Studio's video layers (B-roll) over the picture and under the captions. Footage that is too short loops."""
    for k, ly in enumerate(x for x in layers if x["kind"] == "video"):
        path = studio.asset_path(ly["asset"])
        length = min(ly["end"], duration) - ly["start"]
        if path is None or length <= 0.02:
            continue
        inputs += ["-stream_loop", "-1", "-t", f"{ly['in'] + length + 1:.3f}", "-i", str(path)]
        f = (f"[{next_in}:v]fps={fps},trim=start={ly['in']:.3f}:duration={length:.3f},setpts=PTS-STARTPTS+{ly['start']:.3f}/TB,"
             f"scale={max(2, math.ceil(round(out_w * ly['w'], 2) / 2) * 2)}:-2,setsar=1")
        if ly["opacity"] < 1 or ly["rotation"]:
            f += f",format=rgba,colorchannelmixer=aa={ly['opacity']:.3f}"
        if ly["rotation"]:
            r = f"{ly['rotation'] * 3.141592653589793 / 180:.5f}"
            f += f",rotate={r}:c=none:ow=rotw({r}):oh=roth({r})"
        g.append(f + f"[bi{k}]")
        g.append(f"{last}[bi{k}]overlay=x='{ly['x'] * out_w:.1f}-w/2':y='{ly['y'] * out_h:.1f}-h/2':"
                 f"enable='between(t,{ly['start']:.3f},{ly['start'] + length:.3f})':eof_action=pass:format=auto[bv{k}]")
        last, next_in = f"[bv{k}]", next_in + 1
    return last, next_in


def studio_overlays(g: list[str], last: str, layers: list[dict], out_dir: Path, out_w: int, out_h: int, fps: int,
                    fonts: str, inputs: list[str], next_in: int) -> tuple[str, int]:
    """Draw the Studio's text and image layers bottom to top. Runs of text layers become one ASS pass, so the
    stacking order between text and pictures is kept. Appends filters to g and input files to inputs."""
    run: list[dict] = []
    k = 0

    def flush_text() -> None:
        nonlocal last, run, k
        if not run:
            return
        name = f"layers_{k}.ass"
        (out_dir / name).write_text(_ass_text_layers(run), encoding="utf-8")
        g.append(f"{last}ass={name}{fonts}[ly{k}]")
        last, run, k = f"[ly{k}]", [], k + 1

    for ly in layers:
        if ly["kind"] == "text":
            run.append(ly)
            continue
        if ly["kind"] == "video":         # drawn earlier, under the captions
            continue
        flush_text()
        path = studio.asset_path(ly["asset"])
        if path is None:
            continue
        inputs += (["-stream_loop", "-1"] if path.suffix.lower() == ".gif" else ["-loop", "1", "-framerate", str(fps)]) + ["-i", str(path)]
        w = max(2, int(out_w * ly["w"]) // 2 * 2)
        f = f"[{next_in}:v]scale={w}:-2,format=rgba"
        if ly["opacity"] < 1:
            f += f",colorchannelmixer=aa={ly['opacity']:.3f}"
        if ly["rotation"]:
            r = f"{ly['rotation'] * 3.141592653589793 / 180:.5f}"
            f += f",rotate={r}:c=none:ow=rotw({r}):oh=roth({r})"
        g.append(f + f"[im{k}]")
        g.append(f"{last}[im{k}]overlay=x='{ly['x'] * out_w:.1f}-w/2':y='{ly['y'] * out_h:.1f}-h/2':"
                 f"enable='between(t,{ly['start']:.3f},{ly['end']:.3f})':shortest=1:format=auto[ly{k}]")
        last, k, next_in = f"[ly{k}]", k + 1, next_in + 1
    flush_text()
    return last, next_in


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
