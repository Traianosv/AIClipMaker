# Contributing

Thanks for helping! A few guidelines keep things smooth.

## Setup

Follow the Quick start in the [README](README.md). Run the app with `./run.sh`.

## Before opening a pull request

```bash
cd backend && ../.venv/bin/python -m pytest -q     # backend tests
cd frontend && npx tsc --noEmit                    # frontend type check
```

- Keep pull requests focused on one change and describe what you tested.
- Add or update tests for pipeline changes (`backend/tests/`).
- New UI text goes in both languages in `frontend/lib/i18n.tsx` (English and Greek).
- Model IDs belong in `backend/config/models.yaml`, never hard-coded.

## Never commit

- `.env` or any API key, token or OAuth secret
- anything under `data/` (your videos, transcripts, renders, tokens)

## Reporting bugs

Open an issue with your OS, the steps to reproduce and the backend log lines around the error.
Please remove keys and private file paths from logs before posting.
