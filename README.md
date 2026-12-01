# Release Bot

Posts new YouTube uploads to Discord and Telegram automatically, with an AI-written caption.

Built for The Moon Devs studio tool task (option 3).

> Draft. Update after the build: add the demo video, screenshot and live URL, and remove anything that didn't ship.

## What it does
- Watches a YouTube channel for new public uploads.
- Gets notified by YouTube's push system (WebSub), usually within a few minutes of publishing.
- Writes a short hook line and hashtags with Claude (Haiku 5.5).
- Posts to Discord (rich embed) and Telegram (photo + caption).
- Never posts the same video twice, even when the title or description gets edited.
- An hourly backup check catches anything the push missed.

## Demo
- Video: `LINK`
- Live status (optional): `LINK`

## How it works
```
Upload -> YouTube hub -> POST /websub -> already posted? -> Claude caption -> Discord + Telegram -> save ID
                         POST /poll (hourly backup) --^
```

v1 polled the RSS feed every 30 min on GitHub Actions. That meant posts could be 30 to 60+ min late and most runs did nothing, so v2 switched to push. v1 is still in `poll.py`.

More detail: [ARCHITECTURE.md](ARCHITECTURE.md), [DECISIONS.md](DECISIONS.md).

## Setup

### 1. Requirements
- Python 3.11+
- ngrok (for local runs)
- A Discord webhook, a Telegram bot (admin in your channel), an Anthropic API key

### 2. Install
```bash
git clone https://github.com/BunnyPraneeth5/REPO_NAME.git
cd REPO_NAME
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
cp .env.example .env          # then fill it in
```

### 3. Environment variables
| Name | What |
|---|---|
| `YOUTUBE_CHANNEL_ID` | Channel to watch (starts with `UC`) |
| `DISCORD_WEBHOOK_URL` | Discord channel webhook |
| `TELEGRAM_BOT_TOKEN` | From @BotFather |
| `TELEGRAM_CHAT_ID` | Channel ID or `@channelname` |
| `ANTHROPIC_API_KEY` | Anthropic API key (optional: without it, posts go out with no caption) |
| `CAPTION_MODEL` | Default `claude-haiku-5-5` |
| `PUBLIC_BASE_URL` | Your ngrok or deployed URL |
| `WEBSUB_SECRET` | Random string, used to verify pushes |
| `POLL_TOKEN` | Random string, protects `/poll` |
| `STORE_BACKEND` | `json` (local) or `supabase` |
| `MAX_VIDEO_AGE_HOURS` | Ignore videos older than this (default 24) |

### 4. Run locally
```bash
uvicorn app.main:app --port 8000
ngrok http 8000                 # copy the https URL into PUBLIC_BASE_URL
python scripts/seed.py          # first time only: marks existing videos as posted
python scripts/subscribe.py     # rerun whenever the ngrok URL changes
```
Upload a public video to the channel. It should show up in Discord and Telegram within a few minutes.

### 5. Backup poll (manual)
```bash
curl -X POST http://localhost:8000/poll -H "Authorization: Bearer YOUR_POLL_TOKEN"
```

## Endpoints
| Route | Purpose |
|---|---|
| `GET /websub` | Hub verification |
| `POST /websub` | Push notifications |
| `POST /poll` | Backup check (token required) |
| `GET /health` | Health check |
| `GET /` | Status: last push, last post, lease expiry |

## Tests
```bash
pytest
```

## Limits
- Public videos only (unlisted/private don't trigger RSS or push).
- One channel per server.
- Free ngrok URLs change on restart, so you resubscribe.

## What I'd add next
- Drive to YouTube upload flow.
- Multiple channels.
- `/latest` and `/post` commands in Discord/Telegram.
- Small dashboard with post history.

## Built with
Python, FastAPI, Claude (Haiku 5.5), Discord webhooks, Telegram Bot API, YouTube WebSub, GitHub Actions, ngrok. Built with AI coding tools: `TOOLS`.
