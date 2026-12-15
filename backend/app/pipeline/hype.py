"""Gaming / stream moment detection: a per-second "hype" curve from loudness spikes, on-screen action,
live-chat activity and shouted reactions, then clip windows built around its peaks (build-up + payoff).

Everything here is cheap enough for a 6-hour stream: audio energy is already computed, motion only decodes
keyframes, chat comes from the replay file yt-dlp saves next to the video.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path

import numpy as np

from ..greek import bare
from ..settings import FFMPEG, LENGTH_PRESETS

log = logging.getLogger("hype")

# Shouted / excited reactions (English + Greek + common gamer slang), compared on accent-free lowercase words.
REACTIONS = {
    "no", "nooo", "noo", "yes", "yesss", "what", "wait", "omg", "wtf", "bro", "bruh", "dude", "lets", "go", "gg", "ez",
    "oh", "ohh", "ohhh", "god", "damn", "holy", "insane", "crazy", "wow", "run", "help", "dead", "died", "clutch",
    "way", "hahaha", "haha", "lol", "lmao", "yo", "sheesh", "boom", "nice",
    "ωχ", "ελα", "τι", "ρε", "μαλακα", "γαμω", "παναγια", "θεε", "ναι", "οχι", "φυγε", "τρεχα", "αμαν", "ουαου", "χαχα", "χαχαχα",
}


def _robust_z(x: np.ndarray, base_s: int) -> np.ndarray:
    """How far each second sits above its local baseline (rolling median over base_s), in robust units."""
    if len(x) == 0:
        return x
    pad = base_s // 2
    xp = np.pad(x, pad, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(xp, base_s)[: len(x)]
    med = np.median(windows, axis=1)
    mad = np.median(np.abs(windows - med[:, None]), axis=1) + 1e-6
    return (x - med) / (1.4826 * mad)


def _smooth(x: np.ndarray, k: int) -> np.ndarray:
    return np.convolve(x, np.ones(k) / k, mode="same") if len(x) else x


def loudness_series(energy: dict, duration: float) -> np.ndarray:
    """Per-second loudness (dB-like z from audio_energy), averaged from 0.25 s hops."""
    z = np.asarray(energy.get("z") or [], dtype=np.float32)
    hop = energy.get("hop_s", 0.25)
    n = int(duration) + 1
    per = max(1, int(round(1 / hop)))
    usable = (len(z) // per) * per
    sec = z[:usable].reshape(-1, per).max(axis=1) if usable else np.zeros(0)
    out = np.zeros(n, dtype=np.float32)
    out[: min(n, len(sec))] = sec[:n]
    return out


def motion_series(src: str, duration: float) -> np.ndarray:
    """On-screen action per second from keyframes only (fast even for hours of video): mean absolute
    difference between consecutive 64x36 grey keyframes, spread over the seconds between them."""
    n = int(duration) + 1
    out = np.zeros(n, dtype=np.float32)
    cmd = [FFMPEG, "-v", "info", "-nostdin", "-skip_frame", "nokey", "-i", src, "-an",
           "-vf", "scale=64:36,format=gray,showinfo", "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("motion analysis skipped: %s", e)
        return out
    frames = np.frombuffer(p.stdout, dtype=np.uint8)
    size = 64 * 36
    frames = frames[: (len(frames) // size) * size].reshape(-1, size).astype(np.float32)
    times = [float(m) for m in re.findall(rb"pts_time:([\d.]+)", p.stderr)]
    k = min(len(frames), len(times))
    for i in range(1, k):
        d = float(np.abs(frames[i] - frames[i - 1]).mean())
        a, b = int(times[i - 1]), int(times[i])
        out[max(0, a): min(n, b + 1)] = np.maximum(out[max(0, a): min(n, b + 1)], d)
    return out


def chat_series(chat_file: Path | None, duration: float) -> np.ndarray | None:
    """Chat messages per second from a YouTube live-chat replay (.live_chat.json, one JSON object per line)."""
    if not chat_file or not chat_file.exists():
        return None
    n = int(duration) + 1
    out = np.zeros(n, dtype=np.float32)
    count = 0
    with open(chat_file, encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = re.search(r'"videoOffsetTimeMsec"\s*:\s*"?(\d+)', line)
            if m:
                t = int(m.group(1)) // 1000
                if 0 <= t < n:
                    out[t] += 1
                    count += 1
    return out if count >= 50 else None


def reaction_series(words: list[dict], duration: float) -> np.ndarray:
    """Shouted reactions: reaction words, '!' and fast bursts of short words."""
    n = int(duration) + 1
    out = np.zeros(n, dtype=np.float32)
    for w in words:
        t = int(w["start"])
        if not 0 <= t < n:
            continue
        b = bare(w["text"])
        score = 1.0 if b in REACTIONS else 0.0
        if "!" in w["text"]:
            score += 0.5
        if b and len(set(b)) <= 2 and len(b) >= 3:      # "nooooo", "αααα"
            score += 0.7
        out[t] += score
    return out


def hype_curve(energy: dict, duration: float, src: str, chat_file: Path | None,
               words: list[dict] | None = None, motion: np.ndarray | None = None) -> dict:
    """Combine the signals into one per-second curve. Returns {"hype", "parts", "has_chat"} (lists for JSON)."""
    loud = _robust_z(loudness_series(energy, duration), 61)
    mot = motion if motion is not None else motion_series(src, duration)
    mot_z = _robust_z(mot, 121)
    chat = chat_series(chat_file, duration)
    parts = {"loud": np.clip(_smooth(loud, 3), -2, 6), "motion": np.clip(_smooth(mot_z, 5), -2, 6)}
    weights = {"loud": 0.45, "motion": 0.2}
    if chat is not None:
        # chat reacts a few seconds late: shift it back ~6 s
        shifted = np.concatenate([chat[6:], np.zeros(6, dtype=np.float32)])
        parts["chat"] = np.clip(_smooth(_robust_z(shifted, 121), 5), -2, 6)
        weights["chat"] = 0.35
    if words:
        parts["react"] = np.clip(_smooth(reaction_series(words, duration), 4) * 2.0, 0, 6)
        weights["react"] = 0.15
    total = sum(weights.values())
    hype = sum(parts[k] * (w / total) for k, w in weights.items())
    return {"hype": [round(float(v), 3) for v in _smooth(hype, 3)],
            "parts": {k: [round(float(v), 2) for v in arr] for k, arr in parts.items()},
            "motion_raw": [round(float(v), 2) for v in mot], "has_chat": chat is not None}


def peaks(hype: list[float], count: int, min_gap: float = 40.0, floor: float = 0.6) -> list[tuple[int, float]]:
    """Highest local maxima at least min_gap seconds apart."""
    h = np.asarray(hype)
    out: list[tuple[int, float]] = []
    for i in np.argsort(-h):
        if h[i] < floor or len(out) >= count:
            break
        if all(abs(int(i) - p) >= min_gap for p, _ in out):
            out.append((int(i), float(h[i])))
    return sorted(out)


def windows(peak_list: list[tuple[int, float]], preset: str, duration: float, words: list[dict] | None = None) -> list[dict]:
    """Clip windows around each peak: ~65% build-up before, payoff after. Edges move off words so no word is cut."""
    cfg = LENGTH_PRESETS.get(preset, LENGTH_PRESETS["standard"])
    targets = cfg["targets"][:2] if len(cfg["targets"]) > 2 else cfg["targets"]
    out = []
    for t, score in peak_list:
        for L in targets:
            a = max(0.0, t - 0.65 * L)
            b = min(duration, a + L)
            a = max(0.0, b - L)
            if words:
                for w in words:          # never start or end inside a word
                    if w["start"] < a < w["end"]:
                        a = w["start"]
                    if w["start"] < b < w["end"]:
                        b = w["end"]
            out.append({"start": round(a, 2), "end": round(b, 2), "peak": t, "hype": round(score, 2), "origin": "hype"})
    return out
