"""Speech-to-text with word timestamps.

Order: Groq whisper-large-v3 (free, needs GROQ_API_KEY, skipped for private jobs)
-> local Whisper (mlx-whisper on Apple Silicon, faster-whisper elsewhere).
"""
from __future__ import annotations

import logging
import math
import tempfile
from pathlib import Path
from typing import Callable

import httpx

from ..settings import FFMPEG, env, models_config
from .media import run

log = logging.getLogger("asr")
SUPPORTED = {"en": "en", "english": "en", "el": "el", "greek": "el"}


class UnsupportedLanguage(RuntimeError):
    def __init__(self, language: str):
        super().__init__(f"Not supported yet: detected language '{language}'. Only English and Greek work in v1.")
        self.language = language


class NoSpeech(RuntimeError):
    pass


def _clean(words: list[dict]) -> list[dict]:
    out = []
    for w in words:
        text = (w.get("word") or w.get("text") or "").strip()
        if not text:
            continue
        start, end = float(w["start"]), float(w["end"])
        if end <= start:
            end = start + 0.05
        out.append({"text": text, "start": round(start, 3), "end": round(end, 3),
                    "confidence": round(float(w.get("probability", w.get("confidence", 1.0)) or 0), 3)})
    out.sort(key=lambda w: w["start"])
    for i, w in enumerate(out):
        w["i"] = i
    return out


def _groq(wav: Path, duration: float, language: str | None, progress: Callable[[float], None]) -> dict:
    """10-minute 64 kbps mono MP3 chunks (~5 MB each, under Groq's 25 MB limit)."""
    key = env("GROQ_API_KEY")
    model = models_config()["asr"]["groq_model"]
    chunk = 600
    n = max(1, math.ceil(duration / chunk))
    words: list[dict] = []
    detected = language
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(n):
            mp3 = Path(tmp) / f"chunk_{i}.mp3"
            run([FFMPEG, "-y", "-v", "error", "-ss", str(i * chunk), "-t", str(chunk), "-i", str(wav),
                 "-ac", "1", "-b:a", "64k", str(mp3)])
            data = {"model": model, "response_format": "verbose_json", "timestamp_granularities[]": "word"}
            if language:
                data["language"] = language
            for attempt in range(4):
                with open(mp3, "rb") as f:
                    r = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions",
                                   headers={"Authorization": f"Bearer {key}"}, data=data,
                                   files={"file": (mp3.name, f, "audio/mpeg")}, timeout=600)
                if r.status_code == 429 and attempt < 3:
                    import time
                    time.sleep(min(60.0, float(r.headers.get("retry-after", 10 * (attempt + 1)))))
                    continue
                r.raise_for_status()
                break
            body = r.json()
            detected = detected or body.get("language")
            for w in body.get("words") or []:
                words.append({"word": w["word"], "start": w["start"] + i * chunk, "end": w["end"] + i * chunk})
            progress((i + 1) / n)
    return {"engine": f"groq/{model}", "language": detected, "words": words}


LOCAL_CHUNK_S = 300


def _chunk_bounds(samples, rate: int) -> list[tuple[int, int]]:
    """Split long audio into ~5 minute pieces, cutting at the quietest spot within 8 s of each boundary
    so no word is sliced in half."""
    import numpy as np
    n = len(samples)
    step, search, win = LOCAL_CHUNK_S * rate, 8 * rate, rate // 5
    bounds, start = [], 0
    while n - start > step * 1.3:
        lo, hi = start + step - search, start + step + search
        seg = samples[lo:hi].astype(np.float32)
        frames = len(seg) // win
        rms = np.sqrt((seg[: frames * win].reshape(frames, win) ** 2).mean(axis=1))
        cut = lo + int(np.argmin(rms)) * win + win // 2
        bounds.append((start, cut))
        start = cut
    bounds.append((start, n))
    return bounds


def _mlx(wav: Path, language: str | None, progress: Callable[[float], None] = lambda p: None,
         ranges: list[tuple[float, float]] | None = None) -> dict:
    """Local Whisper on Apple silicon, one ~5 minute chunk at a time.

    Transcribing a long file in a single call makes MLX hold on to many GB of buffers (a 45 minute file
    pushed a 16 GB Mac deep into swap), so memory is released after every chunk. Finished chunks are
    cached on disk: a restart, or a second project using the same audio, picks up where it stopped."""
    import hashlib
    import json
    import wave

    import mlx.core as mx
    import mlx_whisper
    import numpy as np

    from ..settings import DATA

    repo = models_config()["asr"]["mlx_model"]
    with wave.open(str(wav), "rb") as f:
        rate = f.getframerate()
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
    digest = hashlib.sha1(pcm[: rate * 120].tobytes() + str(len(pcm)).encode() + repo.encode()).hexdigest()[:16]
    cache = DATA / "asr_cache" / f"{digest}_{language or 'auto'}"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        mx.set_cache_limit(1024 ** 3)
    except AttributeError:
        pass
    if ranges:     # only these stretches (long streams: the windows around hype peaks)
        bounds = [(max(0, int(a * rate)), min(len(pcm), int(b * rate))) for a, b in ranges]
        bounds = [(a, b) for a, b in bounds if b - a > rate]
    else:
        bounds = _chunk_bounds(pcm, rate)
    words: list[dict] = []
    for i, (a, b) in enumerate(bounds):
        part = cache / (f"r_{a}_{b}.json" if ranges else f"chunk_{i:03d}.json")
        if part.exists():
            res = json.loads(part.read_text())
        else:
            audio = pcm[a:b].astype(np.float32) / 32768.0
            out = mlx_whisper.transcribe(audio, path_or_hf_repo=repo, word_timestamps=True, language=language,
                                         condition_on_previous_text=False, verbose=None)
            res = {"language": out.get("language"),
                   "words": [{"word": w["word"], "start": float(w["start"]), "end": float(w["end"]),
                              "probability": float(w.get("probability", 1.0))}
                             for seg in out.get("segments", []) for w in seg.get("words", [])]}
            part.write_text(json.dumps(res, ensure_ascii=False))
            del out, audio
            mx.clear_cache()
        language = language or res.get("language")      # detect once, then keep it for the whole file
        off = a / rate
        words += [{**w, "start": w["start"] + off, "end": w["end"] + off} for w in res["words"]]
        progress((i + 1) / len(bounds))
    return {"engine": f"mlx/{repo}", "language": language, "words": words}


def _faster_whisper(wav: Path, language: str | None) -> dict:
    from faster_whisper import WhisperModel
    name = models_config()["asr"]["faster_whisper_model"]
    model = WhisperModel(name, device="auto", compute_type="auto")
    segments, info = model.transcribe(str(wav), word_timestamps=True, language=language, vad_filter=True)
    words = [{"word": w.word, "start": w.start, "end": w.end, "probability": w.probability}
             for seg in segments for w in (seg.words or [])]
    return {"engine": f"faster-whisper/{name}", "language": info.language, "words": words}


def transcribe(wav: Path, duration: float, language: str | None, private: bool,
               progress: Callable[[float], None] = lambda p: None,
               ranges: list[tuple[float, float]] | None = None, allow_silent: bool = False) -> dict:
    """Returns {"engine", "language", "words": [{i, text, start, end, confidence}]}.
    ranges: transcribe only these (start, end) seconds. allow_silent: gameplay may have almost no speech."""
    language = SUPPORTED.get((language or "").lower()) if language and language != "auto" else None
    result = None
    if ranges:
        try:
            import mlx_whisper  # noqa: F401
            result = _mlx(wav, language, progress, ranges)
        except ImportError:
            result = None
    if result is None and env("GROQ_API_KEY") and not private:
        try:
            result = _groq(wav, duration, language, progress)
        except Exception as e:  # fall back to local Whisper
            log.warning("Groq ASR failed (%s); falling back to local Whisper", str(e)[:200])
    if result is None:
        try:
            import mlx_whisper  # noqa: F401
            result = _mlx(wav, language, progress)
        except ImportError:
            result = _faster_whisper(wav, language)
    detected = SUPPORTED.get(str(result.get("language") or "").lower())
    words = _clean(result["words"])
    if len(words) < 8 and not allow_silent:
        raise NoSpeech("No speech found in this video.")
    if detected is None and allow_silent and len(words) < 8:
        detected = language or "en"
    if detected is None:
        raise UnsupportedLanguage(str(result.get("language")))
    return {"engine": result["engine"], "language": detected, "words": words}
