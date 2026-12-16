"""Transcription engines: choice from Settings, language guess for Cohere, chunking and caching."""
import wave

import numpy as np
import pytest

from app import keys
from app.pipeline import asr


def test_guess_language():
    assert asr.guess_language("Καλησπέρα σε όλους και καλώς ήρθατε στο κανάλι") == "el"
    assert asr.guess_language("Welcome back to the show, today I want to talk about the one habit") == "en"
    assert asr.guess_language("Hola a todos y bienvenidos al programa de hoy") == "other"
    assert asr.guess_language("") is None


def test_engine_choice_defaults_to_auto(monkeypatch):
    monkeypatch.delenv("ASR_ENGINE", raising=False)
    assert asr.engine_choice() == "auto"
    monkeypatch.setenv("ASR_ENGINE", "Cohere")
    assert asr.engine_choice() == "cohere"
    monkeypatch.setenv("ASR_ENGINE", "nonsense")
    assert asr.engine_choice() == "auto"


def test_asr_engine_setting_is_validated_and_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(keys, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("ASR_ENGINE", raising=False)
    with pytest.raises(ValueError):
        keys.save({"ASR_ENGINE": "whisper-tiny"})
    keys.save({"ASR_ENGINE": "whisper"})
    row = next(k for k in keys.status() if k["name"] == "ASR_ENGINE")
    assert row["value"] == "whisper" and row["choices"][0] == "auto"
    keys.save({"ASR_ENGINE": None})
    assert next(k for k in keys.status() if k["name"] == "ASR_ENGINE")["value"] == "auto"


def test_chunked_offsets_detects_once_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(asr, "LOCAL_CHUNK_S", 10)
    monkeypatch.setattr("app.settings.DATA", tmp_path)
    rate = 16000
    pcm = (np.random.default_rng(0).standard_normal(rate * 30) * 3000).astype(np.int16)
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate); f.writeframes(pcm.tobytes())
    calls = []

    def fake(audio, lang):
        calls.append(lang)
        return {"language": lang or "el", "words": [{"word": "λέξη", "start": 0.1, "end": 0.3}]}

    out = asr._chunked(wav, None, "fake/1", fake, lambda p: None, None)
    assert out["language"] == "el"
    assert calls[0] is None and all(c == "el" for c in calls[1:])      # detected once, then passed on
    starts = [w["start"] for w in out["words"]]
    assert starts == sorted(starts) and starts[0] == pytest.approx(0.1) and starts[-1] > 15
    n = len(calls)
    asr._chunked(wav, None, "fake/1", fake, lambda p: None, None)
    assert len(calls) == n                                               # second run: all from cache
