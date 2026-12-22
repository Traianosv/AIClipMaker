"""Reaction videos: the creator watches something on screen with the webcam in a corner, then talks about it.

Following the face alone hides what is being watched. For these videos every shot gets its own framing:
  split    the screen on top, the webcam below (while something is being watched)
  cam      the webcam alone (the video on screen is paused and the creator talks about it)
  content  the screen alone (the picture shows only what is being watched)
  face     the creator's full camera: the ordinary face-following crop
Only videos where a webcam box is found get this; everything else keeps the ordinary framing."""
from __future__ import annotations

import json
import logging
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..settings import FFMPEG
from . import media

log = logging.getLogger("react")

W = 960                    # analysis width
SAMPLES = 90               # frames looked at across the whole video to find the webcam box
SPLIT = 0.60               # share of the 9:16 frame the screen gets; captions sit on the seam
EDGE = 20.0                # brightness step that counts as an edge
FROZEN_S = 2.5             # the watched video stands still this long: show the creator
MIN_CAM_H = 0.42           # a webcam box smaller than this (of the picture height) is too blurry to fill the frame


# ------------------------------------------------------------------ the webcam box

def _gray(f: np.ndarray) -> np.ndarray:
    import cv2
    return cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)


def _edges(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    import cv2
    g = gray.astype(np.float32)
    return np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) > EDGE, np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)) > EDGE


def _hist(bgr: np.ndarray) -> np.ndarray:
    import cv2
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256])
    return cv2.normalize(h, h, 1.0, 0, cv2.NORM_L1).astype(np.float32)


def _side(profile: np.ndarray, start: int, stop: int, step: int) -> int | None:
    """The first strong straight line going outwards from the face, or None."""
    for k in range(start, stop, step):
        if profile[k] >= 0.7:
            around = range(max(0, k - 2), min(len(profile), k + 3))
            return max(around, key=lambda i: profile[i])
    return None


def box_from_cluster(px: np.ndarray, py: np.ndarray, face: tuple[float, float, float]) -> tuple[int, int, int, int] | None:
    """Webcam box (x0, y0, x1, y1) around a face that keeps its place: px/py say how often each pixel is part of a
    vertical/horizontal edge. An overlay's border is there in every frame; what lies outside keeps changing."""
    h, w = px.shape
    cx, cy, fh = face
    half = fh / 2
    ya, yb = int(max(0, cy - fh * 0.8)), int(min(h, cy + fh * 0.8))
    xa, xb = int(max(0, cx - fh * 0.8)), int(min(w, cx + fh * 0.8))
    cols, rows = px[ya:yb].mean(0), py[:, xa:xb].mean(1)
    x0 = _side(cols, int(cx - half * 1.1), 1, -1)
    x1 = _side(cols, int(cx + half * 1.1), w - 2, 1)
    y0 = _side(rows, int(cy - half * 1.1), 1, -1)
    y1 = _side(rows, int(cy + half * 1.1), h - 2, 1)
    lines = sum(v is not None for v in (x0, x1, y0, y1))
    # a side without a line must be the edge of the picture itself
    x0, y0, x1, y1 = x0 or 0, y0 or 0, x1 or w, y1 or h
    bw, bh = x1 - x0, y1 - y0
    inner = (x0 > w * 0.02) + (y0 > h * 0.02) + (x1 < w * 0.98) + (y1 < h * 0.98)      # sides that are not the picture's own edge
    if lines < 2 or inner < 2 or bw * bh > 0.36 * w * h or not 0.18 <= fh / bh <= 0.8 or not 0.5 <= bw / bh <= 2.6:
        return None
    # the lines must run along the whole side, not just next to the face
    m = 4
    sides = []
    if x0 > 0:
        sides.append(px[y0 + m:y1 - m, max(0, x0 - 1):x0 + 2].max(1).mean())
    if x1 < w:
        sides.append(px[y0 + m:y1 - m, x1 - 1:x1 + 2].max(1).mean())
    if y0 > 0:
        sides.append(py[max(0, y0 - 1):y0 + 2, x0 + m:x1 - m].max(0).mean())
    if y1 < h:
        sides.append(py[y1 - 1:y1 + 2, x0 + m:x1 - m].max(0).mean())
    return (x0, y0, x1, y1) if min(sides) >= 0.55 else None


def _grab(src: str, t: float, w: int, h: int) -> np.ndarray | None:
    out = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-ss", f"{t:.2f}", "-i", src, "-an", "-frames:v", "1", "-vf", f"scale={w}:{h}",
                          "-pix_fmt", "bgr24", "-f", "rawvideo", "-"], capture_output=True).stdout
    return np.frombuffer(out, np.uint8).reshape(h, w, 3) if len(out) == w * h * 3 else None


def find_overlay(src: str, duration: float, src_w: int, src_h: int) -> dict | None:
    """The webcam box used through the video, with what is needed to recognise it in a single frame."""
    h = int(round(W * src_h / src_w / 2) * 2)
    with ThreadPoolExecutor(4) as pool:
        frames = [f for f in pool.map(lambda k: _grab(src, (k + 0.5) * duration / SAMPLES, W, h), range(SAMPLES)) if f is not None]
    groups: list[list[tuple[int, tuple[float, float, float]]]] = []
    for i, f in enumerate(frames):
        for x, y, fw, fh, *_ in media._faces(f):
            c = (x + fw / 2, y + fh / 2, float(fh))
            if fh > h * 0.34:
                continue
            for g in groups:
                mx, my, mh = (float(np.median([p[1][k] for p in g])) for k in range(3))
                if abs(mx - c[0]) < 0.07 * W and abs(my - c[1]) < 0.09 * h and 0.65 < c[2] / mh < 1.5:
                    g.append((i, c))
                    break
            else:
                groups.append([(i, c)])
    for g in sorted(groups, key=len, reverse=True)[:4]:
        idx = sorted({i for i, _ in g})
        if len(idx) < max(4, 0.05 * len(frames)):
            break
        grays = [_gray(frames[i]) for i in idx]
        e = [_edges(a) for a in grays]
        px, py = (np.mean([v[k] for v in e], axis=0) for k in (0, 1))
        box = box_from_cluster(px, py, tuple(float(np.median([p[1][k] for p in g])) for k in range(3)))
        if not box:
            continue
        x0, y0, x1, y1 = box
        stack = np.stack(grays).astype(np.float32)
        std = stack.std(0)
        outside = np.ones_like(std, bool)
        outside[y0:y1, x0:x1] = False
        if std[outside].mean() < 8:              # nothing ever changes around it: a wall with a picture frame, not a screen
            continue
        return {"box": [x0 / W, y0 / h, x1 / W, y1 / h], "seen": round(len(idx) / len(frames), 2),
                "median": np.median(stack[:, y0:y1, x0:x1], axis=0).astype(np.uint8), "std": std[y0:y1, x0:x1],
                "hist": np.mean([_hist(frames[i][y0:y1, x0:x1]) for i in idx], axis=0)}
    return None


def overlay_for(source: dict, cache_dir: Path) -> dict | None:
    """find_overlay, remembered next to the video (looked for again when a live recording has grown a lot)."""
    f = cache_dir / "overlay.npz"
    dur = float(source["duration_s"])
    try:
        with np.load(f) as z:
            if dur <= float(z["duration"]) * 1.3:
                return {**json.loads(str(z["info"])), **{k: z[k] for k in ("median", "std", "hist")}} if "info" in z else None
    except (OSError, ValueError, KeyError):
        pass
    ov = find_overlay(source["path"], dur, source["width"], source["height"])
    data = {"duration": dur}
    if ov:
        data |= {"info": json.dumps({"box": ov["box"], "seen": ov["seen"]}), "median": ov["median"], "std": ov["std"], "hist": ov["hist"]}
    try:
        tmp = cache_dir / f"overlay.{id(data)}.npz"
        np.savez_compressed(tmp, **data)
        tmp.replace(f)
    except OSError as e:
        log.warning("could not remember the webcam box: %s", e)
    return ov


# ------------------------------------------------------------------ what each moment shows

def _has_overlay(gray: np.ndarray, ov: dict, box: tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = box
    still = ov["std"] < max(6.0, float(np.percentile(ov["std"], 35)))
    diff = np.abs(gray[y0:y1, x0:x1].astype(np.float32) - ov["median"])
    return float(np.median(diff[still])) < 12.0


def _trim(gray: np.ndarray, region: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Cut empty (single-colour) margins off a region."""
    x0, y0, x1, y1 = region
    g = gray[y0:y1, x0:x1].astype(np.float32)
    cols, rows = np.where(g.std(0) > 6)[0], np.where(g.std(1) > 6)[0]
    if len(cols) < (x1 - x0) * 0.15 or len(rows) < (y1 - y0) * 0.15:
        return region
    return x0 + int(cols[0]), y0 + int(rows[0]), x0 + int(cols[-1]) + 1, y0 + int(rows[-1]) + 1


def content_box(grays: list[np.ndarray], cam: tuple[int, int, int, int] | None) -> tuple[tuple[int, int, int, int], np.ndarray | None]:
    """The part of the screen being watched, and its mask of moving pixels: the video that plays if there is one,
    else the largest area beside the webcam."""
    import cv2
    h, w = grays[0].shape
    free = (0, 0, w, h)
    if cam:
        x0, y0, x1, y1 = cam
        free = max([(0, 0, x0, h), (x1, 0, w, h), (0, 0, w, y0), (0, y1, w, h)], key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
    med = np.median(np.stack(grays[:: max(1, len(grays) // 12)]), axis=0).astype(np.uint8)
    if len(grays) >= 3:
        move = np.mean([np.abs(a.astype(np.int16) - b) > 7 for a, b in zip(grays[1:], grays)], axis=0).astype(np.float32)
        if cam:
            move[max(0, cam[1] - 3):cam[3] + 3, max(0, cam[0] - 3):cam[2] + 3] = 0
        mask = (cv2.blur(move, (9, 9)) > 0.10).astype(np.uint8)
        whole = _picture(med, mask, cam)
        if whole:
            return whole, mask[whole[1]:whole[3], whole[0]:whole[2]] > 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((21, 21), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        if n > 1:
            k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            x, y, bw, bh, area = (int(v) for v in stats[k])
            if area > 0.045 * w * h and bw > 0.08 * w and bh > 0.2 * h:
                box = _clear(_snap(med, (x, y, x + bw, y + bh)), cam)
                return box, mask[box[1]:box[3], box[0]:box[2]] > 0
    return _trim(med, free), None


def _picture(gray: np.ndarray, moving: np.ndarray, cam: tuple[int, int, int, int] | None) -> tuple[int, int, int, int] | None:
    """The whole picture in which most of the movement happens, still parts included: everything that stands out from
    the page's background colour and hangs together. None when no single picture holds most of the movement."""
    import cv2
    h, w = gray.shape
    look = np.ones_like(gray, bool)
    if cam:
        look[max(0, cam[1] - 3):cam[3] + 3, max(0, cam[0] - 3):cam[2] + 3] = False
    total = int(moving[look].sum())
    if total < 0.01 * w * h:
        return None
    page = int(np.bincount(gray[look], minlength=256).argmax())
    fg = ((np.abs(gray.astype(np.int16) - page) > 9) & look).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(fg)
    if n < 2:
        return None
    mass = np.bincount(labels[(moving > 0) & look], minlength=n)
    mass[0] = 0
    k = int(mass.argmax())
    x, y, bw, bh, _ = (int(v) for v in stats[k])
    if mass[k] < 0.5 * total or bw * bh < 0.045 * w * h or bh < 0.2 * h:
        return None
    return _clear((x, y, x + bw, y + bh), cam)


def _clear(box: tuple[int, int, int, int], cam: tuple[int, int, int, int] | None) -> tuple[int, int, int, int]:
    """Keep the webcam out of the content box: when they overlap, the largest part beside the webcam is left."""
    if not cam:
        return box
    x0, y0, x1, y1 = box
    if min(x1, cam[2]) <= max(x0, cam[0]) or min(y1, cam[3]) <= max(y0, cam[1]):
        return box
    parts = [(x0, y0, min(x1, cam[0]), y1), (max(x0, cam[2]), y0, x1, y1), (x0, y0, x1, min(y1, cam[1])), (x0, max(y0, cam[3]), x1, y1)]
    return max(parts, key=lambda r: max(0, r[2] - r[0]) * max(0, r[3] - r[1]))


def _snap(gray: np.ndarray, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Grow (or tighten a little) a rough box of movement to the straight borders of the player around it."""
    h, w = gray.shape
    ex, ey = _edges(gray)
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    rows, cols = slice(y0 + bh // 6, y1 - bh // 6), slice(x0 + bw // 6, x1 - bw // 6)
    px, py = ex[rows].mean(0), ey[:, cols].mean(1)

    def find(p: np.ndarray, at: int, out: int, size: int, end: int) -> int:
        reach, back = int(size * 0.45), int(size * 0.08)
        lo, hi = (at - reach, at + back) if out < 0 else (at - back, at + reach)
        lo, hi = max(1, lo), min(len(p) - 1, hi)
        if hi > lo and p[lo:hi].max() >= 0.45:
            return lo + int(np.argmax(p[lo:hi]))
        return end if abs(at - end) < size * 0.12 else at
    return find(px, x0, -1, bw, 0), find(py, y0, -1, bh, 0), find(px, x1, 1, bw, w), find(py, y1, 1, bh, h)


def frozen_spans(motion: list[tuple[float, float]], end: float, floor: float = 0.6) -> list[tuple[float, float]]:
    """Stretches where a video that was playing stands still: [(from, to)]. A page that never moved is not paused."""
    out, since, moved = [], None, 0
    for t, m in motion + [(end, 1e9)]:
        if m > floor:
            if since is not None and moved >= 3 and t - since >= FROZEN_S:
                out.append((since + 0.5, t))
            since = None
            moved += 1
        elif since is None:
            since = t
    return out


def plan(source: dict, ov: dict, visual: dict, t0: float, t1: float, fps: float = 4.0) -> list[dict] | None:
    """Framing of every moment between t0 and t1: [{"a", "b", "kind", "content"?}] in source seconds, boxes as
    fractions of the picture. None when the creator's camera fills the picture all along."""
    h = int(round(W * source["height"] / source["width"] / 2) * 2)
    bx = ov["box"]
    cam = (round(bx[0] * W), round(bx[1] * h), round(bx[0] * W) + ov["median"].shape[1], round(bx[1] * h) + ov["median"].shape[0])
    seq = []
    for t, f in media.sample_frames(source["path"], t0, t1, fps=fps, width=W):
        g = _gray(f)
        on = _has_overlay(g, ov, cam)
        seq.append((t, g, on, 1.0 if on else float(np.minimum(_hist(f), ov["hist"]).sum())))
    cuts = sorted(c for c in visual.get("cuts") or [] if t0 < c < t1)
    for p, q in zip(seq, seq[1:]):         # the webcam box coming or going is a cut, even between two dark pictures
        if p[2] != q[2] and not any(p[0] - 0.2 <= c <= q[0] + 0.2 for c in cuts):
            cuts.append(media._refine_cut(source["path"], p[0] - 0.05, q[0] + 0.05))
    out: list[dict] = []
    bounds = [t0, *sorted(cuts), t1]
    for a, b in zip(bounds, bounds[1:]):
        if b - a < 0.05:
            continue
        shot = [s for s in seq if a + 0.02 <= s[0] < b - 0.02] or [min(seq, key=lambda s: abs(s[0] - (a + b) / 2))]
        on = sum(s[2] for s in shot) * 2 >= len(shot)
        if not on:
            like = float(np.median([s[3] for s in shot]))
            faces = [p for p in visual.get("track") or [] if a <= p["t"] < b]
            if like >= SAME_ROOM and faces:
                out.append({"a": a, "b": b, "kind": "face"})
                continue
        grays = [s[1] for s in shot]
        box, mask = content_box(grays, cam if on else None)
        if not on and len(faces) >= 2 * (b - a) and box[2] - box[0] > 0.95 * W and box[3] - box[1] > 0.9 * h:
            out.append({"a": a, "b": b, "kind": "face"})       # someone talking, filling the picture: another set, not a screen
            continue
        seg = {"a": a, "b": b, "kind": "split" if on else "content", "content": [box[0] / W, box[1] / h, box[2] / W, box[3] / h]}
        paused = []
        if on and mask is not None and bx[3] - bx[1] >= MIN_CAM_H:
            part = [g[box[1]:box[3], box[0]:box[2]].astype(np.int16) for g in grays]
            paused = frozen_spans([(s[0], float(np.abs(q - p)[mask].mean())) for s, p, q in zip(shot[1:], part, part[1:])], b)
        at = a
        for u, v in paused:
            out += [{**seg, "a": at, "b": u}, {"a": u, "b": v, "kind": "cam"}]
            at = v
        if b - at > 0.05:
            out.append({**seg, "a": at, "b": b})
    return _steady(out) if any(s["kind"] != "face" for s in out) else None


SAME_ROOM = 0.45           # colours in common between the webcam box and a full-screen shot of the same person


def _steady(segs: list[dict]) -> list[dict]:
    """Join neighbours that look the same, and give shots of the same player the same box so it does not jump about."""
    def same(p: list[float], q: list[float], tol: float) -> bool:
        return all(abs(x - y) < tol for x, y in zip(p, q))
    boxes: list[list] = []           # [box, seconds]
    for s in sorted((s for s in segs if "content" in s), key=lambda s: s["a"] - s["b"]):
        hit = next((b for b in boxes if same(b[0], s["content"], 0.045)), None)
        if hit:
            s["content"] = hit[0]
        else:
            boxes.append([s["content"], s["b"] - s["a"]])
    out: list[dict] = []
    for s in segs:
        s = {**s, "a": round(s["a"], 3), "b": round(s["b"], 3)}
        if "content" in s:
            s["content"] = [round(v, 4) for v in s["content"]]
        if out and out[-1]["kind"] == s["kind"] and out[-1].get("content") == s.get("content"):
            out[-1]["b"] = s["b"]
        else:
            out.append(s)
    return out


# ------------------------------------------------------------------ rendering

def output_segments(segs: list[dict], tl) -> list[dict]:
    """The plan moved from source time onto the output timeline (cuts, reordered pieces and speed changes)."""
    out: list[dict] = []
    for (a, b), off, sp in zip(tl.segments, tl.offsets, tl.speeds):
        for s in segs:
            u, v = max(a, s["a"]), min(b, s["b"])
            if v - u > 1e-3:
                out.append({**s, "a": off + (u - a) / sp, "b": off + (v - a) / sp})
    return out


def filters(segs: list[dict], cam: list[float], face: str, sw: int, sh: int, w: int, h: int, fps: int) -> str:
    """Filter graph [in] -> [framed] for a plan that covers the whole clip."""
    even = lambda v: max(2, int(v / 2) * 2)

    def crop(box: list[float], aspect: float | None = None, up: float = 0.5) -> str:
        x, y, bw, bh = box[0] * sw, box[1] * sh, (box[2] - box[0]) * sw, (box[3] - box[1]) * sh
        if aspect and bw / bh > aspect:
            x, bw = x + (bw - bh * aspect) / 2, bh * aspect
        elif aspect:
            y, bh = y + (bh - bw / aspect) * up, bw / aspect
        return f"crop={even(bw)}:{even(bh)}:{int(x / 2) * 2}:{int(y / 2) * 2}"

    # stay clear of the webcam's own border line
    inset = 3 / W
    cam = [cam[0] + inset * (cam[0] > 0), cam[1] + inset * (cam[1] > 0), cam[2] - inset * (cam[2] < 1), cam[3] - inset * (cam[3] < 1)]

    def panel(box: list[float], ph: int, tag: str) -> str:
        """The watched content in a w x ph panel: filled when the shapes are close, else whole over its own blur."""
        shape = ((box[2] - box[0]) * sw) / ((box[3] - box[1]) * sh)
        ratio = shape / (w / ph)
        if 0.78 <= ratio <= 1.3:
            return f"{crop(box, w / ph)},scale={w}:{ph},setsar=1"
        k = min(1.12, max(ratio, 1 / ratio))          # a little larger than a strict fit
        fw, fh = (w, w / shape) if ratio > 1 else (ph * shape, ph)
        fw, fh = even(fw * k), even(fh * k)
        fill = f"crop='min(iw,{w})':'min(ih,{ph})'"
        return (f"{crop(box)},split[{tag}b][{tag}f];"
                f"[{tag}b]scale={even(w / 4)}:{even(ph / 4)}:force_original_aspect_ratio=increase,crop={even(w / 4)}:{even(ph / 4)},"
                f"boxblur={max(1, min(10, w // 50))}:2,eq=brightness=-0.15,scale={w}:{ph},setsar=1[{tag}bb];"
                f"[{tag}f]scale={fw}:{fh},{fill},setsar=1[{tag}ff];[{tag}bb][{tag}ff]overlay=(W-w)/2:(H-h)/2")

    # whole frames: every segment is cut out on its own, framed, and joined to the next
    parts: list[tuple[int, dict]] = []
    for s in segs:
        at = round(s["a"] * fps)
        if parts and at <= parts[-1][0]:
            parts[-1] = (parts[-1][0], s)
        else:
            parts.append((at if parts else 0, s))
    top = even(h * SPLIT)
    n = len(parts)
    g = [f"split={n}" + "".join(f"[r{k}]" for k in range(n))]
    for k, (at, s) in enumerate(parts):
        end = f":end_frame={parts[k + 1][0]}" if k + 1 < n else ""
        pick, done = f"[r{k}]trim=start_frame={at}{end}", f"setsar=1,setpts=PTS-STARTPTS[l{k}]"
        if s["kind"] == "face":
            g.append(f"{pick},{face},{done}")
        elif s["kind"] == "cam":
            g.append(f"{pick},{crop(cam, w / h)},scale={w}:{h},{done}")
        elif s["kind"] == "content":
            g.append(f"{pick},{panel(s['content'], h, f'p{k}')},{done}")
        else:
            g.append(f"{pick},split[s{k}][c{k}];[s{k}]{panel(s['content'], top, f'p{k}')}[st{k}];"
                     f"[c{k}]{crop(cam, w / (h - top), 0.35)},scale={w}:{h - top},setsar=1[sc{k}];[st{k}][sc{k}]vstack,{done}")
    g.append("".join(f"[l{k}]" for k in range(n)) + f"concat=n={n}:v=1:a=0,setpts=N/({fps}*TB)")
    return ";".join(g)
