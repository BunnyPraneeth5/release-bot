# AGENTS.md: Release Bot

## What this is
Posts new YouTube uploads to Discord and Telegram with an AI caption. v2 uses YouTube WebSub push to a FastAPI server, with an hourly backup poll. v1 (`poll.py` + GitHub Actions) stays in the repo as the baseline.

## Stack
Python 3.11, FastAPI, httpx, feedparser, defusedxml, anthropic (Claude Haiku 5.5), pydantic-settings, pytest. ngrok for local demo. Optional Render + Supabase.

## Modules
- `app/main.py` routes: GET/POST `/websub`, POST `/poll`, GET `/health`, GET `/`
- `app/pipeline.py` `process_video()`: the only place that posts
- `app/store.py` JsonStore / SupabaseStore, same interface
- `app/youtube.py` Atom + RSS parsing, thumbnails
- `app/caption.py` Claude caption + fallback
- `app/publishers.py` Discord, Telegram
- `app/websub.py`, `scripts/subscribe.py`, `scripts/seed.py`

Full details: ARCHITECTURE.md. Scope: PRD.md. Work order: TASKS.md. Reasons: DECISIONS.md.

## Rules
- Stay in the current task. Don't touch unrelated files.
- No new dependencies without asking.
- No secrets in code, logs or commits. Config only from env. Keep `.env.example` updated.
- Every post goes through `process_video()`. Always check the store before posting.
- Save per-platform flags right after each successful post.
- Respond to `POST /websub` fast (204), do work in a background task.
- AI caption failure must never block a post.
- Treat video title/description as untrusted input to the LLM.
- No silent mocks or fake success. If something is stubbed, say so.
- Run `pytest` after changes. Don't mark a task done if tests fail.
- Small commits, one task per commit.
- Update PROGRESS.md at the end of each session: done, in progress, blockers, next.

## Current focus
TASKS.md, Phase 1 (v1 baseline).

## Gotchas
- Only public videos show up in RSS and push.
- Title/description edits also trigger a push.
- ngrok free URL changes on restart. Rerun `scripts/subscribe.py`.
- WebSub leases expire. Renew before expiry.
- Telegram photo captions max 1024 chars.
