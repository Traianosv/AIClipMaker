"""Speech-to-text with word timestamps.

Engines (ASR_ENGINE on the Settings page, default "auto"):
- Cohere Transcribe 2 / Nano, local, open weights: the most accurate and, on a Mac, by far the fastest.
- Groq whisper-large-v3 (cloud, free tier, needs GROQ_API_KEY, never used for private jobs).
- local Whisper large-v3 (mlx-whisper on Apple Silicon, faster-whisper elsewhere): the fallback.
auto = Cohere when its packages are installed, otherwise Groq if a key is set, otherwise local Whisper.
"""
from __future__ import annotations

import logging
import math
import re
import tempfile
import threading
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


def _chunked(wav: Path, language: str | None, tag: str, fn: Callable, progress: Callable[[float], None],
             ranges: list[tuple[float, float]] | None) -> dict:
    """Run a local engine over ~5 minute pieces (or only the given ranges), caching each finished piece on disk.

    One piece at a time keeps memory flat on long files, and a restart (or a second project using the same audio)
    picks up where it stopped. fn(audio float32 16 kHz, language) -> {"language", "words"}."""
    import hashlib
    import json
    import wave

    import numpy as np

    from ..settings import DATA

    with wave.open(str(wav), "rb") as f:
        rate = f.getframerate()
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
    digest = hashlib.sha1(pcm[: rate * 120].tobytes() + str(len(pcm)).encode() + tag.encode()).hexdigest()[:16]
    cache = DATA / "asr_cache" / f"{digest}_{language or 'auto'}"
    cache.mkdir(parents=True, exist_ok=True)
    if ranges:     # only these stretches (long streams: the windows around hype peaks)
        bounds = [(max(0, int(a * rate)), min(len(pcm), int(b * rate))) for a, b in ranges]
        bounds = [(a, b) for a, b in bounds if b - a > rate]
    else:
        bounds = _chunk_bounds(pcm, rate)
    words: list[dict] = []
    seen = None
    for i, (a, b) in enumerate(bounds):
        part = cache / (f"r_{a}_{b}.json" if ranges else f"chunk_{i:03d}.json")
        if part.exists():
            res = json.loads(part.read_text())
        else:
            res = fn(pcm[a:b].astype(np.float32) / 32768.0, language)
            part.write_text(json.dumps(res, ensure_ascii=False))
        seen = seen or res.get("language")
        if not language and res.get("language") != "other":      # detect once, then keep it for the whole file
            language = res.get("language")
        off = a / rate
        words += [{**w, "start": w["start"] + off, "end": w["end"] + off} for w in res["words"]]
        progress((i + 1) / len(bounds))
    return {"engine": tag, "language": language or seen, "words": words}


def _mlx(wav: Path, language: str | None, progress: Callable[[float], None] = lambda p: None,
         ranges: list[tuple[float, float]] | None = None) -> dict:
    """Local Whisper on Apple silicon.

    Transcribing a long file in a single call makes MLX hold on to many GB of buffers (a 45 minute file
    pushed a 16 GB Mac deep into swap), so memory is released after every chunk."""
    import mlx.core as mx
    import mlx_whisper

    repo = models_config()["asr"]["mlx_model"]
    try:
        mx.set_cache_limit(1024 ** 3)
    except AttributeError:
        pass

    def one(audio, lang):
        out = mlx_whisper.transcribe(audio, path_or_hf_repo=repo, word_timestamps=True, language=lang,
                                     condition_on_previous_text=False, verbose=None)
        res = {"language": out.get("language"),
               "words": [{"word": w["word"], "start": float(w["start"]), "end": float(w["end"]),
                          "probability": float(w.get("probability", 1.0))}
                         for seg in out.get("segments", []) for w in seg.get("words", [])]}
        del out
        mx.clear_cache()
        return res
    return _chunked(wav, language, f"mlx/{repo}", one, progress, ranges)


# ---- Cohere Transcribe 2 (open weights, Apache-2.0): more accurate than Whisper, and much faster locally ----

_cohere_lock = threading.Lock()
_cohere_loaded: dict = {}
_EN_COMMON = set("the a an and to of in is it you i that this was for on with be are we have so but not my they what "
                 "just like at it's i'm do your if me can there all one about he she his her our from".split())


def cohere_available() -> bool:
    try:
        import torch  # noqa: F401
        import torchaudio.functional  # noqa: F401   word timings
        from transformers import AutoModelForSpeechSeq2Seq  # noqa: F401
        import transformers
        major, minor = (int(x) for x in transformers.__version__.split(".")[:2])
        return (major, minor) >= (5, 27)
    except Exception:
        return False


def _cohere_model(repo: str):
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
    with _cohere_lock:
        if _cohere_loaded.get("repo") != repo:
            _cohere_loaded.clear()
            if torch.backends.mps.is_available():
                dev, dtype = "mps", torch.float16
            elif torch.cuda.is_available():
                dev, dtype = "cuda", torch.bfloat16
            else:
                dev, dtype = "cpu", torch.float32
            log.info("loading %s on %s (first use downloads it)", repo, dev)
            proc = AutoProcessor.from_pretrained(repo)
            model = AutoModelForSpeechSeq2Seq.from_pretrained(repo, dtype=dtype).to(dev).eval()
            _cohere_loaded.update(repo=repo, proc=proc, model=model, dev=dev, dtype=dtype)
        return _cohere_loaded


def guess_language(text: str) -> str | None:
    """Cohere does not report the language it detected: tell Greek and English apart from the text itself."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    if sum("\u0370" <= c <= "\u03ff" or "\u1f00" <= c <= "\u1fff" for c in letters) / len(letters) > 0.3:
        return "el"
    words = re.findall(r"[a-z']+", text.lower())
    if words and sum(w in _EN_COMMON for w in words) / len(words) >= 0.12:
        return "en"
    return "other"


def _cohere(wav: Path, language: str | None, repo: str, progress: Callable[[float], None] = lambda p: None,
            ranges: list[tuple[float, float]] | None = None) -> dict:
    import torch

    m = _cohere_model(repo)
    proc, model, dev, dtype = m["proc"], m["model"], m["dev"], m["dtype"]

    def one(audio, lang):
        if len(audio) < 16000 * 0.5:
            return {"language": lang, "words": []}
        inputs = proc.apply_transcription_request(audio, language=lang).to(dev, dtype=dtype)
        with _cohere_lock, torch.inference_mode():
            out = model.generate(**inputs, return_alignment_logits=True)
        texts = proc.decode(out.sequences, skip_special_tokens=True, audio_chunk_index=inputs["audio_chunk_index"])
        text = texts[0] if isinstance(texts, list) else texts
        detected = lang or guess_language(text)
        timed = proc.align_word_timestamps([text], out.alignment_logits, inputs["attention_mask"],
                                           language=detected if detected in SUPPORTED.values() else None,
                                           audio_chunk_index=inputs["audio_chunk_index"])
        timed = timed[0] if isinstance(timed, list) else timed
        words = [{"word": c["text"], "start": float(c["timestamp"][0]), "end": float(c["timestamp"][1])}
                 for c in timed["chunks"] if c.get("timestamp") and c["timestamp"][0] is not None]
        del out, inputs
        if dev == "mps":
            torch.mps.empty_cache()
        return {"language": detected, "words": words}
    return _chunked(wav, language, f"cohere/{repo}", one, progress, ranges)


def _faster_whisper(wav: Path, language: str | None) -> dict:
    from faster_whisper import WhisperModel
    name = models_config()["asr"]["faster_whisper_model"]
    model = WhisperModel(name, device="auto", compute_type="auto")
    segments, info = model.transcribe(str(wav), word_timestamps=True, language=language, vad_filter=True)
    words = [{"word": w.word, "start": w.start, "end": w.end, "probability": w.probability}
             for seg in segments for w in (seg.words or [])]
    return {"engine": f"faster-whisper/{name}", "language": info.language, "words": words}


ENGINES = ("auto", "cohere-nano", "cohere", "whisper", "groq")


def engine_choice() -> str:
    """ASR_ENGINE from Settings: auto (Cohere Transcribe 2 when installed, else Groq/Whisper), cohere-nano, cohere,
    whisper (local) or groq (cloud)."""
    v = (env("ASR_ENGINE") or "auto").strip().lower()
    return v if v in ENGINES else "auto"


def seconds_per_second() -> float:
    """Rough seconds of work per second of audio on an Apple M-series Mac (for the progress estimate)."""
    choice = engine_choice()
    if choice in ("auto", "cohere", "cohere-nano") and cohere_available():
        return 0.06 if choice == "cohere" else 0.02
    if choice == "groq" and env("GROQ_API_KEY"):
        return 0.1
    return 0.4


def _local(wav: Path, language: str | None, progress, ranges=None) -> dict:
    cfg = models_config()["asr"]
    choice = engine_choice()
    if choice in ("auto", "cohere", "cohere-nano") and cohere_available():
        repo = cfg["cohere_model"] if choice == "cohere" else cfg["cohere_nano_model"] if choice == "cohere-nano" \
            else cfg.get("cohere_default", cfg["cohere_nano_model"])
        try:
            return _cohere(wav, language, repo, progress, ranges)
        except Exception as e:  # e.g. offline on first use (model not downloaded yet)
            log.warning("Cohere Transcribe failed (%s); falling back to local Whisper", str(e)[:200])
    try:
        import mlx_whisper  # noqa: F401
        return _mlx(wav, language, progress, ranges)
    except ImportError:
        return _faster_whisper(wav, language)


def transcribe(wav: Path, duration: float, language: str | None, private: bool,
               progress: Callable[[float], None] = lambda p: None,
               ranges: list[tuple[float, float]] | None = None, allow_silent: bool = False) -> dict:
    """Returns {"engine", "language", "words": [{i, text, start, end, confidence}]}.
    ranges: transcribe only these (start, end) seconds. allow_silent: gameplay may have almost no speech."""
    language = SUPPORTED.get((language or "").lower()) if language and language != "auto" else None
    choice = engine_choice()
    use_groq = (not ranges and not private and env("GROQ_API_KEY")
                and (choice == "groq" or (choice == "auto" and not cohere_available())))
    result = None
    if use_groq:
        try:
            result = _groq(wav, duration, language, progress)
        except Exception as e:  # fall back to a local engine
            log.warning("Groq ASR failed (%s); falling back to a local engine", str(e)[:200])
    if result is None:
        result = _local(wav, language, progress, ranges)
    detected = SUPPORTED.get(str(result.get("language") or "").lower())
    words = _clean(result["words"])
    if len(words) < 8 and not allow_silent:
        raise NoSpeech("No speech found in this video.")
    if detected is None and allow_silent and len(words) < 8:
        detected = language or "en"
    if detected is None:
        raise UnsupportedLanguage(str(result.get("language")))
    return {"engine": result["engine"], "language": detected, "words": words}
