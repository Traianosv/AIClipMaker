"""Paths, environment and config loading."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=True)  # the project .env wins over stale shell variables

DATA = Path(os.environ.get("CLIPMAKER_DATA", ROOT / "data"))
SOURCES = DATA / "sources"
JOBS = DATA / "jobs"
CLIPS = DATA / "clips"
UPLOADS = DATA / "uploads"
FONTS = ROOT / "assets" / "fonts"
for _p in (SOURCES, JOBS, CLIPS, UPLOADS):
    _p.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA / "app.db"
MODELS_YAML = Path(os.environ.get("CLIPMAKER_MODELS", ROOT / "backend" / "config" / "models.yaml"))

def _find_bin(name: str) -> str:
    """Prefer Homebrew's ffmpeg-full: the default `ffmpeg` formula ships without libass,
    which the caption burn-in needs."""
    override = os.environ.get(name.upper())
    if override:
        return override
    for prefix in ("/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin"):
        if (Path(prefix) / name).exists():
            return str(Path(prefix) / name)
    return shutil.which(name) or name


FFMPEG = _find_bin("ffmpeg")
FFPROBE = _find_bin("ffprobe")


def env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def models_config() -> dict:
    with open(MODELS_YAML, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# Section 6: length presets (min, max seconds) and candidate target lengths.
LENGTH_PRESETS = {
    "punchy": {"min": 10, "max": 20, "targets": [12, 18]},
    "standard": {"min": 15, "max": 45, "targets": [18, 28, 40], "soft_max": 60},
    "story": {"min": 30, "max": 90, "targets": [35, 55, 80]},
    "auto": {"min": 10, "max": 90, "targets": [15, 28, 45, 70]},
}
HARD_MIN_S = 10.0
SILENCE_CUT_S = 0.7

# Section 5: rubric weights (sum = 100).
WEIGHTS = {
    "hook": 25, "clarity": 15, "payoff": 15, "emotion": 10,
    "pacing": 10, "value": 10, "loop": 5, "visual": 10,
}
VETO = {"hook": 40, "clarity": 40}
