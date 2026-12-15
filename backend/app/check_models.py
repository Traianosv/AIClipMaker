"""Weekly check: warn if a model ID configured in models.yaml disappeared from OpenRouter.

    python -m app.check_models
"""
from __future__ import annotations

import sys

import httpx

from .settings import models_config


def main() -> int:
    live = {m["id"] for m in httpx.get("https://openrouter.ai/api/v1/models", timeout=30).json()["data"]}
    free = sorted(m for m in live if m.endswith(":free"))
    missing = 0
    for role, cfg in models_config()["roles"].items():
        if cfg.get("provider") != "openrouter":
            continue
        for model in cfg["models"]:
            if model.startswith("gemini:"):
                continue      # Google AI Studio, not OpenRouter
            ok = model in live
            missing += not ok
            print(f"{'OK     ' if ok else 'MISSING'} {role:10s} {model}")
    print(f"\n{len(free)} free models available today:\n  " + "\n  ".join(free))
    if missing:
        print(f"\nWARNING: {missing} configured model(s) no longer exist. Edit backend/config/models.yaml.")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
