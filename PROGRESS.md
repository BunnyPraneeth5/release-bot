# PROGRESS

## Session 1 (2026-12-01)

### Done
- **T0.1 Repo scaffold** (commit `6ee4240`)
  - `git init`, folder layout from ARCHITECTURE.md.
  - `app/`, `scripts/` and `poll.py` are stub files with a docstring only. Nothing is implemented yet; each stub names the task that fills it in.
  - `requirements.txt` (fastapi, uvicorn, httpx, feedparser, defusedxml, google-genai, pydantic-settings, pytest), `.env.example` (all vars from ARCHITECTURE.md, empty values), `.gitignore` (`.env`, `__pycache__`, `.venv`, pytest cache), `pytest.ini`, `data/posted.json` = `{}`.
  - `.github/workflows/` has only `.gitkeep`. `poll.yml` comes in T1.8 and `ping.yml` in T4.3 (empty workflow files would fail on GitHub).
  - Acceptance: `pip install -r requirements.txt` works in a Python 3.12 venv; `pytest` runs, 0 tests collected (exit code 5 = "no tests", expected); no `.env` and no secrets tracked.

### In progress
- Nothing.

### Blockers / notes
- No Supabase client in requirements yet (optional, T4.1). Will ask before adding any dependency.
- Design review done: DECISIONS #12-17 added (push is a signal + RSS lookup, secret required, Premiere testing, v1 manual-only once v2 is live, both platforms always on, `POST_TYPES` videos/shorts/both with labels and retry-on-unknown). ARCHITECTURE.md, TASKS.md and `.env.example` updated to match. The JsonStore lock is now stdlib (`threading.Lock` + `os.replace`).
- Captions switched from Gemini to Claude Haiku 5.5 (DECISIONS #18): `google-genai` replaced by `anthropic>=2.0` in requirements.txt; env vars are now `ANTHROPIC_API_KEY` / `CAPTION_MODEL`. Docs, README and `.env.example` updated.

### Next
- **T0.2 Accounts and keys** (manual, needs you): fill in the placeholder `.env` (created locally, gitignored) with the Discord webhook, Telegram bot token + chat ID, Anthropic API key and YouTube channel ID, then curl test both.
- Then Phase 1, starting with T1.1 Config.
