"""ffprobe, audio extraction and local signal features (audio energy, faces, blur, scene cuts)."""
from __future__ import annotations

import json
import subprocess
import wave
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..settings import FFMPEG, FFPROBE


class MediaError(RuntimeError):
    pass


def run(cmd: list[str], cwd: str | Path | None = None) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, cwd=cwd)
    if p.returncode != 0:
        tail = p.stderr.decode("utf-8", "replace")[-1500:]
        raise MediaError(f"{Path(cmd[0]).name} failed: {tail}")
    return p


def probe(path: str | Path) -> dict:
    out = run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]).stdout
    info = json.loads(out)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v is None:
        raise MediaError("No video stream found in this file.")
    num, _, den = (v.get("avg_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    width, height = int(v["width"]), int(v["height"])
    rotation = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rotation = int(sd["rotation"])
    if abs(rotation) in (90, 270):
        width, height = height, width
    duration = float(info.get("format", {}).get("duration") or v.get("duration") or 0)
    return {"duration_s": duration, "fps": round(fps or 30.0, 3), "width": width, "height": height,
            "has_audio": a is not None, "vcodec": v.get("codec_name")}


def extract_audio(src: str | Path, wav_out: Path) -> None:
    """16 kHz mono WAV for ASR and energy analysis."""
    run([FFMPEG, "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_out)])


def audio_energy(wav_path: Path, hop_s: float = 0.25) -> dict:
    """RMS energy per hop, as z-scores, plus peak times (loud bursts: laughs, emphasis)."""
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        hop = int(sr * hop_s)
        rms = []
        while True:
            buf = w.readframes(hop * 240)  # ~1 minute per read
            if not buf:
                break
            x = np.frombuffer(buf, dtype=np.int16).astype(np.float32) / 32768.0
            usable = (len(x) // hop) * hop
            if usable:
                rms.extend(np.sqrt((x[:usable].reshape(-1, hop) ** 2).mean(axis=1)).tolist())
    e = np.array(rms, dtype=np.float32)
    if len(e) == 0:
        return {"hop_s": hop_s, "z": [], "peaks": [], "speech_level": 0.0}
    db = 20 * np.log10(e + 1e-6)
    voiced = db[db > -50]
    mu, sd = (float(voiced.mean()), float(voiced.std() + 1e-6)) if len(voiced) > 10 else (float(db.mean()), float(db.std() + 1e-6))
    z = (db - mu) / sd
    k = max(1, int(1.0 / hop_s))
    smooth = np.convolve(z, np.ones(k) / k, mode="same")
    peaks: list[float] = []
    last = -99.0
    for i in np.argsort(-smooth):
        if smooth[i] < 1.3:
            break
        t = float(i * hop_s)
        if all(abs(t - p) > 8 for p in peaks):
            peaks.append(t)
        if len(peaks) >= max(10, int(n / sr / 60)):  # ~1 per minute
            break
    del last
    return {"hop_s": hop_s, "z": [round(float(v), 2) for v in z], "peaks": sorted(round(p, 2) for p in peaks),
            "speech_level": mu}


def energy_between(energy: dict, start: float, end: float) -> float:
    z = energy.get("z") or []
    if not z:
        return 0.0
    a, b = int(start / energy["hop_s"]), max(int(end / energy["hop_s"]), int(start / energy["hop_s"]) + 1)
    seg = [v for v in z[a:b] if v > -3]
    return round(float(np.mean(seg)), 2) if seg else 0.0


# ------------------------------------------------------------------ vision

_det = threading.local()   # OpenCV detectors are not thread-safe: one per thread (previews render in parallel)
_YUNET_MODEL = Path(__file__).resolve().parents[2] / "models" / "face_detection_yunet_2023mar.onnx"


def _faces(bgr: np.ndarray) -> list[tuple]:
    """Faces as (x, y, w, h, mouth_x, mouth_y). YuNet when its model file is present (handles profiles, sunglasses and
    small faces), otherwise the frontal Haar cascade that ships with OpenCV."""
    import cv2
    h, w = bgr.shape[:2]
    if _YUNET_MODEL.exists():
        yunet = getattr(_det, "yunet", None)
        if yunet is None:
            yunet = _det.yunet = cv2.FaceDetectorYN.create(str(_YUNET_MODEL), "", (w, h), 0.6, 0.3, 50)
        yunet.setInputSize((w, h))
        _, found = yunet.detect(bgr)
        out = []
        for f in (found if found is not None else []):
            x, y, fw, fh = (int(v) for v in f[:4])
            if fh >= h * 0.05:
                # landmarks 10..13 are the two mouth corners
                out.append((x, y, fw, fh, float(f[10] + f[12]) / 2, float(f[11] + f[13]) / 2))
        return out
    cascade = getattr(_det, "cascade", None)
    if cascade is None:
        cascade = _det.cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    min_side = max(24, int(h * 0.07))
    found = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(min_side, min_side))
    return [(int(x), int(y), int(fw), int(fh), x + fw / 2, y + fh * 0.78) for x, y, fw, fh in found]


def sample_frames(src: str | Path, start: float, end: float, fps: float | None = 2.0, width: int = 480):
    """Yield (time, BGR frame) between start and end, decoded by one ffmpeg process.
    fps=None keeps every source frame."""
    info = probe(src)
    h = int(round(width * info["height"] / info["width"] / 2) * 2)
    rate = fps or info["fps"] or 30.0
    vf = (f"fps={fps}," if fps else "") + f"scale={width}:{h}"
    cmd = [FFMPEG, "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, end - start):.3f}", "-i", str(src),
           "-an", "-vf", vf, "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = width * h * 3
    i = 0
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield max(0.0, start) + i / rate, np.frombuffer(buf, dtype=np.uint8).reshape(h, width, 3)
            i += 1
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _thumb(bgr: np.ndarray) -> np.ndarray:
    import cv2
    return cv2.resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (32, 18), interpolation=cv2.INTER_AREA).astype(np.int16)


CUT_DIFF = 22.0   # mean absolute difference of 32x18 thumbnails that counts as a camera change


def _refine_cut(src: str | Path, a: float, b: float) -> float:
    """Exact time of the first frame of the new shot, for a cut known to lie in (a, b]."""
    prev = None
    best, best_t = -1.0, b
    for t, frame in sample_frames(src, a, b + 0.05, fps=None, width=160):
        th = _thumb(frame)
        if prev is not None:
            d = float(np.abs(th - prev).mean())
            if d > best:
                best, best_t = d, t
        prev = th
    return round(best_t, 3)


def _patch(gray: np.ndarray, cx: float, cy: float, pw: float, ph: float) -> np.ndarray | None:
    import cv2
    h, w = gray.shape
    x0, x1, y0, y1 = int(cx - pw / 2), int(cx + pw / 2), int(cy - ph / 2), int(cy + ph / 2)
    if x0 < 0 or y0 < 0 or x1 > w or y1 > h or x1 - x0 < 8 or y1 - y0 < 6:
        return None
    return cv2.resize(gray[y0:y1, x0:x1], (40, 28), interpolation=cv2.INTER_AREA).astype(np.float32)


def _aligned_diff(cur: np.ndarray, prev: np.ndarray, m: int = 4) -> float:
    """Mean absolute change between two patches after sliding one over the other by up to m pixels,
    so detector jitter and small head shifts do not count as movement."""
    inner = prev[m:-m, m:-m]
    ih, iw = inner.shape
    return float(min(np.abs(cur[dy:dy + ih, dx:dx + iw] - inner).mean()
                     for dy in range(2 * m + 1) for dx in range(2 * m + 1)))


def _group_faces(shot: list[tuple[float, np.ndarray, list]], w: int, h: int, gap: float) -> list[dict]:
    """Group one shot's detections into people (each face joins the person last seen nearest to it) and
    measure how much the lower half of each face moves between samples. On real footage the person who
    is talking moves their mouth and jaw 2-3x more than the people listening."""
    groups: list[dict] = []
    for t, gray, faces in shot:
        for x, y, fw, fh, mx, my in faces:
            cx = (x + fw / 2) / w
            near = [g for g in groups if abs(g["cx"] - cx) < 0.09]
            g = min(near, key=lambda g: abs(g["cx"] - cx)) if near else None
            if g is None:
                g = {"cx": cx, "score": 0.0, "pts": {}, "prev": None}
                groups.append(g)
            area = fw * fh / (w * h)
            if t in g["pts"] and area <= g["pts"][t]["area"]:
                continue
            g["cx"] = cx
            mouth = _patch(gray, mx, my + fh * 0.06, fw * 0.7, fh * 0.42)
            act = None
            prev = g["prev"]
            if prev and mouth is not None and t - prev[0] <= gap:
                act = _aligned_diff(mouth, prev[1])
            g["prev"] = (t, mouth) if mouth is not None else None
            g["pts"][t] = {"area": area, "cx": cx, "cy": (y + fh / 2) / h, "size": fh / h, "act": act}
            g["score"] += area
    for g in groups:
        g.pop("prev")
    return groups


SPEAKER_HOLD_S = 2.5      # shortest time the crop stays on one person inside a shot
SPEAKER_MARGIN = 1.6      # how much more movement another person needs to take the frame
SPEAKER_FLOOR = 5.0       # movement below this is a listener (breathing, nodding, video noise)


def _shot_track(shot: list[tuple[float, np.ndarray, list]], w: int, h: int, gap: float) -> tuple[list[dict], list[float]]:
    """One shot -> (track of the person to frame, times where the framing switches person).

    With several people in the shot, the one who is talking is framed. Face movement is averaged over
    two seconds, and the crop only changes person when someone else clearly out-moves the current one
    for a second and the current one has had the frame for at least 2.5 s. When nobody stands out, the
    biggest, longest-visible face wins."""
    groups = _group_faces(shot, w, h, gap)
    if not groups:
        return [], []
    times = [t for t, _, _ in shot]
    biggest = max(g["score"] for g in groups)
    by_size = max(groups, key=lambda g: g["score"])
    # people worth framing: on screen for a good part of the shot and not a tiny background face
    cands = [g for g in groups if len(g["pts"]) >= 0.4 * len(times) and g["score"] >= 0.2 * biggest]
    chosen = [by_size] * len(times)
    if len(cands) >= 2 and times[-1] - times[0] >= 2.0:
        series = []
        for g in cands:
            ts = np.array(sorted(u for u, p in g["pts"].items() if p["act"] is not None))
            av = np.array([g["pts"][u]["act"] for u in ts])
            series.append((ts, av))

        def level(k: int, t: float, half: float = 1.0) -> float:
            ts, av = series[k]
            sel = av[(ts >= t - half) & (ts <= t + half)]
            return float(sel.mean()) if len(sel) else 0.0

        overall = [float(av.mean()) if len(av) else 0.0 for _, av in series]
        order = sorted(range(len(cands)), key=lambda k: -overall[k])
        cur = order[0] if overall[order[0]] > max(SPEAKER_FLOOR, 1.3 * overall[order[1]]) else \
            (cands.index(by_size) if by_size in cands else order[0])
        opening = [level(k, times[0] + 1.5, 1.5) for k in range(len(cands))]
        k0 = max(range(len(cands)), key=lambda k: opening[k])
        if opening[k0] > SPEAKER_FLOOR and opening[k0] > SPEAKER_MARGIN * max(v for k, v in enumerate(opening) if k != k0):
            cur = k0
        chosen, last_switch, lead_since, lead = [], times[0], None, None
        for t in times:
            row = [level(k, t) for k in range(len(cands))]
            best = max(range(len(cands)), key=lambda k: row[k])
            if best != cur and row[best] > SPEAKER_FLOOR and row[best] > SPEAKER_MARGIN * row[cur]:
                if lead != best:
                    lead, lead_since = best, t
                if t - lead_since >= 1.0 and t - last_switch >= SPEAKER_HOLD_S and times[-1] - t >= 1.5:
                    cur, last_switch, lead, lead_since = best, t, None, None
            else:
                lead, lead_since = None, None
            chosen.append(cands[cur])
    track, jumps, prev, last_t = [], [], None, -9.0
    for t, g in zip(times, chosen):
        if prev is not None and g is not prev:
            jumps.append(round(t, 2))
        prev = g
        p = g["pts"].get(t)
        if p and t - last_t >= 0.24:          # ~4 points a second is plenty for the crop path
            last_t = t
            track.append({"t": round(t, 2), "cx": round(p["cx"], 4), "cy": round(p["cy"], 4), "size": round(p["size"], 3)})
    return track, jumps


def analyse_visual(src: str | Path, start: float, end: float, fps: float = 8.0, precise_cuts: bool = True,
                   speaker: bool = True) -> dict:
    """Track of the person to frame (per shot, following who talks), blur score and camera cuts.
    "jumps" are moments inside a shot where the framing moves to another person.
    speaker=False is the cheap mode: small frames, biggest face only."""
    import cv2
    width = min(1920, int(probe(src)["width"]) // 2 * 2) if speaker else 480
    cuts: list[float] = []
    sharp: list[float] = []
    shots: list[list[tuple[float, np.ndarray, list]]] = [[]]
    prev_hist = prev_thumb = None
    prev_t = start
    n = with_face = two_faces = 0
    w = h = 1
    for t, frame in sample_frames(src, start, end, fps=fps, width=width):
        n += 1
        h, w = frame.shape[:2]
        k = min(1.0, 960 / w)                  # faces are found on a frame at most 960 px wide
        small = cv2.resize(frame, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA) if k < 1 else frame
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        tiny = cv2.resize(gray, (480, max(2, int(480 * h / w))), interpolation=cv2.INTER_AREA)
        sharp.append(float(cv2.Laplacian(tiny, cv2.CV_64F).var()))
        hist = cv2.calcHist([tiny], [0], None, [32], [0, 256])
        cv2.normalize(hist, hist)
        thumb = _thumb(small)
        if prev_hist is not None and (cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL) < 0.6
                                      or float(np.abs(thumb - prev_thumb).mean()) > CUT_DIFF):
            cut = _refine_cut(src, prev_t - 0.6 / fps, t + 0.6 / fps) if precise_cuts else round(t, 2)
            if not cuts or cut - cuts[-1] > 0.2:      # a cut on a sample boundary shows up twice
                cuts.append(cut)
                shots.append([])
        prev_hist, prev_thumb, prev_t = hist, thumb, t
        faces = sorted((tuple(v / k for v in f) for f in _faces(small)), key=lambda f: -f[2] * f[3])
        if faces:
            with_face += 1
            if len(faces) > 1 and faces[1][2] * faces[1][3] > 0.4 * faces[0][2] * faces[0][3]:
                two_faces += 1
        shots[-1].append((t, gray, faces))
    track: list[dict] = []
    jumps: list[float] = []
    for shot in shots:
        tr, ju = _shot_track(shot, w, h, gap=2.5 / fps if speaker else 0.0)
        track += tr
        jumps += ju
    return {
        "samples": n,
        "face_ratio": round(with_face / n, 2) if n else 0.0,
        "two_face_ratio": round(two_faces / n, 2) if n else 0.0,
        "sharpness": round(float(np.median(sharp)), 1) if sharp else 0.0,
        "cuts": cuts,
        "jumps": jumps,
        "track": track,
    }


QUICK_WORKERS = 4


def quick_visuals(src: str | Path, windows: dict[str, tuple[float, float]], progress=lambda p: None) -> dict[str, dict]:
    """Cheap visual signals for the director: 4 frames across each window. Every frame is fetched with its own
    seek, so a 40 s window costs 4 decoded frames instead of 40 s of video."""
    import cv2
    info = probe(src)
    w, h = 480, int(round(480 * info["height"] / info["width"] / 2) * 2)

    def frame(t: float) -> np.ndarray | None:
        out = run([FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-an", "-frames:v", "1",
                   "-vf", f"scale={w}:{h}", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]).stdout
        return np.frombuffer(out, dtype=np.uint8).reshape(h, w, 3) if len(out) == w * h * 3 else None

    def one(win: tuple[float, float]) -> dict:
        a, b = win
        frames = [f for f in (frame(a + (b - a) * (k + 0.5) / 4) for k in range(4)) if f is not None]
        if not frames:
            return {"face_ratio": 0.0, "sharpness": 0.0}
        sharp = [cv2.Laplacian(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var() for f in frames]
        return {"face_ratio": round(sum(bool(_faces(f)) for f in frames) / len(frames), 2),
                "sharpness": round(float(np.median(sharp)), 1)}

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(QUICK_WORKERS) as pool:
        for n, (key, vis) in enumerate(zip(windows, pool.map(one, windows.values())), 1):
            out[key] = vis
            progress(n / len(windows))
    return out


def grab_frame(src: str | Path, t: float, out: Path, width: int | None = None) -> None:
    vf = ["-vf", f"scale={width}:-2"] if width else []
    run([FFMPEG, "-y", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1", *vf, "-q:v", "2", str(out)])


# ------------------------------------------------------------------ stream facecam

def detect_facecam(src: str | Path, start: float, end: float, samples: int = 14) -> dict | None:
    """Find a streamer's webcam overlay: a small face that stays in the same place in most frames.

    Returns {"x", "y", "w", "h"} as fractions of the source frame, or None. The box edge is refined with the
    overlay's border, which survives in the median of many frames while the gameplay around it averages out.
    """
    import cv2
    dur = max(1.0, end - start)
    frames = list(sample_frames(src, start, end, fps=samples / dur, width=1280))
    if len(frames) < 4:
        return None
    H, W = frames[0][1].shape[:2]
    found = []
    for _, f in frames:
        small = [(x, y, w, h) for x, y, w, h, *_ in _faces(f) if h < H * 0.32]
        found.append(small)
    pts = [(x + w / 2, y + h / 2, w, h) for fs in found for x, y, w, h in fs]
    if not pts:
        return None
    best, best_n = None, 0
    for cx, cy, _, _ in pts:        # the face position shared by the most frames
        n = sum(1 for fs in found if any(abs(x + w / 2 - cx) < W * 0.05 and abs(y + h / 2 - cy) < H * 0.06 for x, y, w, h in fs))
        if n > best_n:
            best, best_n = (cx, cy), n
    if best_n < max(3, 0.45 * len(frames)):
        return None
    near = [(x, y, w, h) for fs in found for x, y, w, h in fs
            if abs(x + w / 2 - best[0]) < W * 0.05 and abs(y + h / 2 - best[1]) < H * 0.06]
    fx, fy, fw, fh = (float(np.median([b[k] for b in near])) for k in range(4))
    # first guess: a 16:9 webcam about 3x the face height, face a little above centre
    ch = min(H * 0.5, fh * 3.0)
    cw = min(W * 0.5, ch * 16 / 9)
    x0 = min(max(0.0, fx + fw / 2 - cw / 2), W - cw)
    y0 = min(max(0.0, fy + fh / 2 - ch * 0.45), H - ch)
    box = [x0, y0, x0 + cw, y0 + ch]
    # refine each side towards the strongest straight edge in the median frame (the overlay border)
    med = np.median(np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for _, f in frames]), axis=0).astype(np.float32)
    gx = np.abs(cv2.Sobel(med, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(med, cv2.CV_32F, 0, 1, ksize=3))
    ya, yb = int(box[1] + ch * 0.2), int(box[3] - ch * 0.2)
    xa, xb = int(box[0] + cw * 0.2), int(box[2] - cw * 0.2)
    def best_line(profile: np.ndarray, guess: float, lo: int, hi: int, keep_if_weak: float) -> float:
        lo, hi = max(1, lo), min(len(profile) - 2, hi)
        if hi <= lo:
            return guess
        seg = profile[lo:hi]
        k = int(np.argmax(seg))
        return float(lo + k) if seg[k] > keep_if_weak else guess
    col = gx[ya:yb].mean(axis=0) if yb > ya else np.zeros(W)
    row = gy[:, xa:xb].mean(axis=1) if xb > xa else np.zeros(H)
    strong_c, strong_r = float(np.percentile(col, 99)) * 0.8, float(np.percentile(row, 99)) * 0.8
    span_x, span_y = int(cw * 0.6), int(ch * 0.5)
    left = best_line(col, box[0], int(box[0]) - span_x, int(min(box[0] + span_x, fx)), strong_c) if box[0] > 2 else 0.0
    right = best_line(col, box[2], int(max(box[2] - span_x, fx + fw)), int(box[2]) + span_x, strong_c) if box[2] < W - 2 else float(W)
    top = best_line(row, box[1], int(box[1]) - span_y, int(min(box[1] + span_y, fy)), strong_r) if box[1] > 2 else 0.0
    bottom = best_line(row, box[3], int(max(box[3] - span_y, fy + fh)), int(box[3]) + span_y, strong_r) if box[3] < H - 2 else float(H)
    if right - left < fw * 1.5 or bottom - top < fh * 1.5:
        left, top, right, bottom = box
    # overlays that nearly touch the frame edge: take the edge (a few px of game are better than a cut cam)
    left = 0.0 if left < W * 0.03 else left
    top = 0.0 if top < H * 0.03 else top
    right = float(W) if right > W * 0.97 else right
    bottom = float(H) if bottom > H * 0.97 else bottom
    return {"x": round(left / W, 4), "y": round(top / H, 4), "w": round((right - left) / W, 4), "h": round((bottom - top) / H, 4),
            "face_frames": round(best_n / len(frames), 2)}
