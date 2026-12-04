# Release Bot

Posts new YouTube uploads to Discord and Telegram automatically, with a short AI-written caption.

Built for The Moon Devs studio tool task (option 3).

## Demo
- Video: https://youtu.be/zKV_VcFQIVQ

## What it does
- Watches one YouTube channel for videos that go public.
- Gets a push from YouTube (WebSub) the moment that happens. In testing: **about 8 seconds from publish to post**.
- Writes a hook line and hashtags with Claude (Haiku 5.5). If that fails, the post goes out without a caption.
- Posts to Discord (rich embed) and Telegram (photo + caption), labelled "New video" or "New Short".
- Never posts the same video twice: title/description edits and repeated pushes are ignored.
- Announces Premieres when they go live, and old private/unlisted uploads when they're made public.
- A backup check (`POST /poll`) catches anything a push missed and retries a platform that failed.

## How it works
```
Video goes public
  -> YouTube's hub pushes a signed notice to POST /websub   (server answers 204 right away)
  -> background: check signature, channel, "already posted?"
  -> look the video up in the channel's RSS feed            (the push is only a signal)
  -> new enough? (published, or first seen in the feed, within 24h)
  -> Claude caption -> Discord + Telegram -> save a flag per platform

POST /poll (backup) -> read the RSS feed -> same checks and posting -> renew the push subscription
```

The push itself has no description and could be faked, so the bot only treats it as a signal: every post uses the data from YouTube's own RSS feed, and unsigned pushes are ignored.

**v1 -> v2.** v1 (`poll.py` on GitHub Actions) checked the RSS feed every 30 minutes. Posts could be 30-60+ minutes late and most runs found nothing, so v2 switched to push. v1 is still in the repo as the baseline; its workflow now only runs when started by hand.

More detail: [ARCHITECTURE.md](ARCHITECTURE.md) (design), [DECISIONS.md](DECISIONS.md) (why), [PROGRESS.md](PROGRESS.md) (build log and live test results).

## Setup

### 1. You need
- Python 3.11+
- ngrok (free account, with its free static domain)
- A Discord webhook URL
- A Telegram bot from @BotFather, added as **admin** to your channel
- An Anthropic API key (optional: without it, posts have no caption)

### 2. Install
```bash
git clone https://github.com/BunnyPraneeth5/release-bot.git
cd release-bot
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux
pip install -r requirements.txt
cp .env.example .env          # then fill it in (see below)
```

Make the two random secrets (run twice, use a different value each time):
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

### 3. Environment variables
| Name | What |
|---|---|
| `YOUTUBE_CHANNEL_ID` | Channel to watch (starts with `UC`, 24 characters, not the @handle) |
| `DISCORD_WEBHOOK_URL` | Discord channel webhook |
| `TELEGRAM_BOT_TOKEN` | From @BotFather |
| `TELEGRAM_CHAT_ID` | Channel ID (`-100...`) or `@channelname` |
| `ANTHROPIC_API_KEY` | Optional. Without it, posts go out with no caption |
| `CAPTION_MODEL` | Default `claude-haiku-5-5` |
| `PUBLIC_BASE_URL` | Your public URL, full `https://...`, no trailing slash (e.g. your ngrok static domain) |
| `WEBSUB_SECRET` | Random string; YouTube's hub signs every push with it |
| `POLL_TOKEN` | Random string; protects `POST /poll` |
| `MAX_VIDEO_AGE_HOURS` | Don't announce videos older than this (default 24) |
| `POST_TYPES` | `videos`, `shorts` or `both` (default) |
| `STORE_BACKEND` | `json` (only option for now; data goes in `data/posted.json`) |

The server checks these at startup and names anything missing or invalid (never the values).

### 4. Run
In three terminals:
```bash
# 1. the server (one process: no --workers)
uvicorn app.main:app --port 8000

# 2. the public tunnel
ngrok http 8000 --url=https://YOUR-STATIC-DOMAIN.ngrok-free.app

# 3. first time only: mark the channel's current videos as already posted
python scripts/seed.py
#    then subscribe to YouTube's push notifications
python scripts/subscribe.py
```
`subscribe.py` checks the server is reachable, asks the hub, and waits until the hub confirms (it prints when the subscription expires, usually 5 days). Rerun it if your URL changes. `POST /poll` renews it automatically when it's within 48 hours of expiring.

Then publish a video on the channel: it shows up in Discord and Telegram within seconds.

### 5. Backup check (by hand)
```bash
curl -X POST http://localhost:8000/poll -H "Authorization: Bearer YOUR_POLL_TOKEN"
```
Returns what it posted (if anything) and whether it renewed the subscription.

### 6. v1, without a server
`python poll.py` checks the feed once and posts anything new. On GitHub: add the secrets under Settings -> Secrets and variables -> Actions, then Actions -> "v1 poll" -> Run workflow.

## Endpoints
| Route | Purpose |
|---|---|
| `GET /websub` | Hub verification (echoes the challenge only for this channel's topic) |
| `POST /websub` | Push notifications (signature required; always answers 204) |
| `POST /poll` | Backup check + subscription renewal (Bearer token) |
| `GET /health` | Health check |
| `GET /` | Status: channel, subscription expiry, last push / poll / post, last 5 posts |

## Reliability and safety
- **Signed pushes only**: every push is checked against `WEBSUB_SECRET`. Anything unsigned or wrongly signed is ignored.
- **No duplicates**: one record per video with a flag per platform. Title edits, repeated pushes and the backup check never repost.
- **Partial failures**: if Telegram fails but Discord worked, only Telegram is retried later, with the same caption.
- **Caption never blocks a post**: timeout, error or refusal means the post goes out without one. The video title is treated as untrusted text in the prompt.
- **No secrets in logs**: tokens and webhook URLs are redacted, and HTTP request logging is turned down.
- **Old videos stay quiet**: edits of old videos aren't announced. A video counts as new if it was published, or first appeared in the public feed, within 24 hours.

## Tests
```bash
pytest
```
279 tests, no network needed (YouTube, the hub, Claude, Discord and Telegram are all faked). The live behaviour was tested end to end on a real channel; results are in [PROGRESS.md](PROGRESS.md).

## Limits
- One channel per server, and the server must run as a single process.
- The hub's push timing is up to Google. Usually seconds, not guaranteed. The backup check covers misses, but locally nothing runs it on a schedule.
- A Premiere can be posted up to about a minute before it starts (during YouTube's countdown). That's accepted.
- YouTube's feed only lists the 15 newest videos, so an old video made public may not appear in it if 15 newer ones exist.
- Several videos at once are fine (each gets its own post), but a batch of **more than 15** at once can lose the oldest ones, and big bursts can hit Discord/Telegram rate limits. Not tested at that scale; see "Scaling to big studios" below.
- Hosting (Render) and a database store (Supabase) are planned but not built: the store is a local JSON file.

## Future work
**Quick wins**
- A protected "Check now" button on the status page, so nobody needs a terminal.
- Post any video by link: paste a YouTube URL and the bot announces it.
- One-click deploy (Render) with a database store, plus the hourly backup check on a schedule.

**Control from chat**
- Discord/Telegram commands: `/latest`, `/post <link>`, `/status`, `/retry`.

**Approval mode**
- The bot sends its draft (title, AI caption, thumbnail) to a private team channel first. Someone taps Approve, Edit caption or Skip, and only then does it post publicly.

**Dashboard**
- Post history, failed posts with a Retry button, settings without editing files (post types, platforms, caption style).
- Several YouTube channels and several Discord/Telegram destinations from one bot.

**Scaling to big studios** (channels that publish many videos at once)

| Limit today | Why | Fix |
|---|---|---|
| A batch of more than 15 videos at once can lose the oldest ones | The bot confirms every video in YouTube's RSS feed, which only lists the 15 newest | Look videos up with the YouTube Data API instead (any video by ID, no 15-item limit) |
| Bursts can hit Discord/Telegram rate limits | Each video posts right away; on "too many requests" the bot waits and retries once, then leaves it for the next backup check | A posting queue that spaces posts out per platform and retries with backoff |
| Rate-limited or missed posts wait for the next backup check | Locally nothing runs `/poll` on a schedule | Run the backup check on a schedule (hourly `ping.yml` when deployed, or a built-in timer) |
| A batch can land slightly out of upload order | Pushes are handled in parallel | Post through the same queue, ordered by publish time |
| Many simultaneous pushes mean many RSS requests | Each push fetches the feed itself (with retries) | Share one feed read across pushes that arrive together (short cache), or use the Data API |

## Built with
Python, FastAPI, httpx, feedparser, defusedxml, Claude (Haiku 5.5), Discord webhooks, Telegram Bot API, YouTube WebSub, GitHub Actions, ngrok. Built with AI coding tools: Claude Code.
