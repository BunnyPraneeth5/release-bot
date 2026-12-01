# ARCHITECTURE: Release Bot

## Stack
- Python 3.11+
- FastAPI + Uvicorn (webhook server)
- httpx (HTTP calls)
- feedparser (RSS for v1 and backup poll)
- xml.etree / defusedxml (parse WebSub Atom payload)
- google-genai (Gemini captions)
- pydantic-settings (config from env)
- pytest (tests)
- ngrok (local public URL for the demo)
- GitHub Actions (v1 schedule, v2 backup ping)
- Optional: Render (deploy), Supabase (store when deployed)

## Folder layout
```
release-bot/
  app/
    main.py          FastAPI app and routes
    config.py        Settings from env
    youtube.py       Parse Atom push, fetch RSS, build thumbnail URL
    caption.py       Gemini caption + fallback
    publishers.py    Discord and Telegram senders
    store.py         Store interface: JsonStore, SupabaseStore
    pipeline.py      process_video(): dedupe, caption, publish, save
    websub.py        subscribe / renew helpers
  scripts/
    subscribe.py     One-command subscribe (use after each ngrok restart)
    seed.py          Mark current feed videos as already posted
  poll.py            v1 standalone poller (used by GitHub Actions)
  .github/workflows/
    poll.yml         v1: scheduled poll every 30 min
    ping.yml         v2: hourly call to /poll on the deployed server
  data/posted.json   Local store (JsonStore)
  tests/
  .env.example
  requirements.txt
  README.md
```

## Data model
One record per video:
```json
{
  "VIDEO_ID": {
    "title": "Midnight Signal | AI Short Film",
    "published": "2026-12-03T19:00:00+00:00",
    "discord": true,
    "telegram": false,
    "first_seen": "2026-12-03T19:00:41+00:00"
  }
}
```
- Per-platform flags mean a failed platform can be retried without reposting the other.
- A video counts as "done" only when both flags are true.

Store interface:
- `get(video_id) -> record | None`
- `upsert(video_id, fields)`
- `all_ids() -> set[str]`
- `get_meta(key)` / `set_meta(key, value)` for lease expiry, last push time, last post time.

JsonStore writes to `data/posted.json` with a file lock. SupabaseStore uses a `posted_videos` table plus a `meta` table.

## v1 flow (polling)
1. GitHub Actions cron runs `poll.py`.
2. Fetch `https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID`.
3. For each entry not done in the store: run `process_video()`.
4. Commit `data/posted.json` back to the repo (needs `contents: write`).

## v2 flow (push)
1. Video goes public.
2. Google's hub sends `POST /websub` with an Atom XML body.
3. Server checks the signature (if `WEBSUB_SECRET` is set), returns 204 fast, and runs the rest as a background task.
4. Parse `yt:videoId`, `yt:channelId`, title, link, published, updated.
5. Skip if: wrong channel, deleted entry, already done, or published older than `MAX_VIDEO_AGE_HOURS`.
6. `process_video()`:
   - Build thumbnail URL.
   - Get the caption from Gemini (fallback: no caption).
   - Post to each platform not yet marked true.
   - Save flags after each platform.
7. Update `last_push_at` and `last_post_at` meta.

## Routes
| Method | Path | Purpose |
|---|---|---|
| GET | `/websub` | Hub verification. Echo `hub.challenge` as plain text if `hub.topic` matches. Save `hub.lease_seconds` as lease expiry. |
| POST | `/websub` | Push notification. Verify, respond 204, process in background. |
| POST | `/poll` | Backup poll. Requires `Authorization: Bearer POLL_TOKEN`. Fetches RSS, processes missed or half-posted videos, renews lease if it expires within 48h. |
| GET | `/health` | Returns ok. |
| GET | `/` | Status JSON: channel, lease expiry, last push, last post, recent posts. |

## WebSub details
- Hub: `https://pubsubhubbub.appspot.com/subscribe`
- Subscribe request (form POST): `hub.mode=subscribe`, `hub.topic=https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID`, `hub.callback=PUBLIC_BASE_URL/websub`, `hub.verify=async`, optional `hub.secret`, optional `hub.lease_seconds`.
- Hub then calls `GET /websub` to verify. Must return 200 with the challenge.
- Notifications fire on: new upload, title change, description change. Hence the duplicate check and age filter.
- Deleted videos may arrive as `at:deleted-entry`. Ignore them.
- Leases expire. Renew before expiry (done inside `/poll`, or rerun `scripts/subscribe.py`).
- With a secret, the hub signs the body: `X-Hub-Signature: sha1=<hmac>`. Compare with `hmac.compare_digest`.
- Check the exact topic URL format against the YouTube push notification docs during setup.

## Backup poll
- Local demo: optional, call `POST /poll` by hand to show it.
- Deployed: `ping.yml` runs hourly and calls `/poll` on Render. It also wakes the server if it was sleeping.
- Same store and same `process_video()` as the push path. No double posts.

## Captions (Gemini)
- Input: title, description (trimmed), channel name.
- Output: one hook line (max ~120 chars) + 3 to 5 hashtags. Plain text, no links.
- Model from `GEMINI_MODEL` env (default `gemini-2.5-flash`).
- Timeout 15s. On error, timeout or empty output: post without the caption.
- Treat title and description as untrusted text. The prompt says to ignore instructions inside them. Strip URLs and @mentions from the output.

## Publishers
Discord (webhook):
- POST JSON with one embed: title, url, description (caption), image (thumbnail), author (channel), timestamp.
- Set `allowed_mentions: {"parse": []}` so nothing pings @everyone.
- On 429, wait `retry_after` and retry once.

Telegram (bot API):
- `POST https://api.telegram.org/bot<TOKEN>/sendPhoto` with `chat_id`, `photo` (thumbnail URL), `caption`.
- Caption max 1024 chars. Trim if needed.
- Bot must be an admin in the channel.

Thumbnail:
- Try `https://i.ytimg.com/vi/VIDEO_ID/maxresdefault.jpg` (HEAD request).
- Fall back to `hqdefault.jpg`.

## Config (env)
```
YOUTUBE_CHANNEL_ID=
DISCORD_WEBHOOK_URL=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
PUBLIC_BASE_URL=          # ngrok or Render URL, no trailing slash
WEBSUB_SECRET=
POLL_TOKEN=
STORE_BACKEND=json        # json | supabase
SUPABASE_URL=
SUPABASE_KEY=
MAX_VIDEO_AGE_HOURS=24
```

## Deployment
Local demo:
1. `uvicorn app.main:app --port 8000`
2. `ngrok http 8000`, then copy the URL into `PUBLIC_BASE_URL`
3. `python scripts/seed.py` (first time only)
4. `python scripts/subscribe.py`
5. Upload a public test video.

Render (optional, after the video):
- Web service, start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- `STORE_BACKEND=supabase` (Render free disk resets on restart).
- Set `PUBLIC_BASE_URL` to the Render URL, run subscribe once.
- Enable `ping.yml` with `RENDER_URL` and `POLL_TOKEN` as GitHub secrets.
- Free tier sleeps. A push or ping wakes it in under a minute.

## Failure handling
| Failure | Handling |
|---|---|
| Push missed (server down, ngrok off, hub drop) | Backup poll picks it up |
| Duplicate push / title edit | Store check skips it |
| Old video edited | Age filter skips it |
| Gemini error or timeout | Post without caption |
| Discord or Telegram fails | Flag stays false, retried on next poll |
| Lease expired | `/poll` renews it; status page shows expiry |
| Bad or unsigned payload | Rejected or ignored, logged |

## Logging
- Structured log line per event: push received, skipped (reason), caption ok/fallback, posted (platform), failed (platform, error).
- Never log tokens or full webhook URLs.

## Open questions
- Does The Moon Devs want Discord, Telegram or both? (Build both, toggle by env.)
- Caption tone: hype or plain? (Make it a prompt constant, easy to change.)
