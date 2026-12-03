# ARCHITECTURE: Release Bot

## Stack
- Python 3.11+
- FastAPI + Uvicorn (webhook server)
- httpx (HTTP calls)
- feedparser (RSS for v1 and backup poll)
- xml.etree / defusedxml (parse WebSub Atom payload)
- anthropic SDK (Claude Haiku 5.5 captions)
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
    caption.py       Claude caption + fallback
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
    "kind": "video",
    "skipped": null,
    "first_seen": "2026-12-03T19:00:41+00:00"
  }
}
```
- Per-platform flags mean a failed platform can be retried without reposting the other.
- A video counts as "done" when both flags are true, or when `skipped` is set.
- `kind`: `video` or `short` (null if not checked, e.g. `POST_TYPES=both`).
- `skipped`: null, or the reason it won't be posted (e.g. `"short"`, `"video"`). Skipped records are never checked again.
- `caption`: generated once and reused, so a platform retried later gets the same caption ("" = posted without one).
- `discord_error` / `telegram_error`: last failure message for that platform (secrets redacted), cleared on success.
- Delivery is at least once: if the process dies after a post succeeds but before its flag is saved, that platform posts again on the next run. Rare and accepted.

Store interface:
- `get(video_id) -> record | None`
- `upsert(video_id, fields)`
- `all_ids() -> set[str]`
- `get_meta(key)` / `set_meta(key, value)` for lease expiry, last push / poll / post time, and `feed_first_seen` (`{video_id: first time seen in the RSS feed, or null if it was already there when tracking started}`, DECISIONS #19).

JsonStore file layout: `{"videos": {VIDEO_ID: record}, "meta": {key: value}}`. A corrupt or unreadable file raises an error instead of being reset (a reset would repost everything). JsonStore writes to `data/posted.json` under a `threading.Lock`, writing a temp file and swapping it in with `os.replace` (atomic, no extra dependency). Safe for one process only. SupabaseStore uses a `posted_videos` table plus a `meta` table.

## v1 flow (polling)
1. GitHub Actions runs `poll.py` (on a schedule until v2 is live, then manual only; see DECISIONS #14).
2. Fetch `https://www.youtube.com/feeds/videos.xml?channel_id=CHANNEL_ID`.
3. For each entry not done in the store: run `process_video()`.
4. Commit `data/posted.json` back to the repo (needs `contents: write`). The workflow uses a `concurrency` group so two runs never overlap.

## v2 flow (push)
1. Video goes public.
2. Google's hub sends `POST /websub` with an Atom XML body.
3. Server checks the signature (required), returns 204 fast, and runs the rest as a background task.
4. Parse `yt:videoId`, `yt:channelId`, published, updated. Skip if wrong channel or deleted entry.
5. Look the video up in the RSS feed and use the feed's data (title, description, link, published). The push itself is only a signal. If it's not in the feed yet, retry a few times over ~2 min, then leave it for the poll.
6. Skip if already done, or too old: `published` is older than `MAX_VIDEO_AGE_HOURS` **and** the video wasn't first seen in the feed within that window (an old private/unlisted upload made public now still counts as new, DECISIONS #19). A push with an old upload date gets one RSS lookup, no retries.
7. `process_video()` (runs under a per-video-ID lock, shared by push and poll):
   - If `POST_TYPES` isn't `both`, check the type (see Post types). Not wanted: save `skipped`. Unknown: do nothing, the poll retries.
   - Build thumbnail URL.
   - Get the caption from Claude (fallback: no caption).
   - Post to each platform not yet marked true.
   - Save flags after each platform.
8. Update `last_push_at` and `last_post_at` meta.

The lock is in memory, so the server must run as one process (uvicorn default, no `--workers`).

## Post types (videos / Shorts)
- `POST_TYPES=videos|shorts|both`, default `both`. With `both`, no check runs.
- Check: `GET https://www.youtube.com/shorts/VIDEO_ID` without following redirects.
  - 200: Short.
  - Redirect to `/watch`: regular video.
  - Anything else (error, timeout, redirect to `consent.youtube.com`): unknown. Don't post, retry on the next poll.
- Unofficial behaviour, so tests use recorded responses and unknown always means "not now".
- Confirmed in T1.3 (2026-12-02): the RSS `link` is `/shorts/ID` for Shorts and `/watch?v=ID` for videos, so the kind comes from the feed with no extra request. The `/shorts/` request above is only a fallback for a link that matches neither.
- Posts are labelled "New video" or "New Short" when the type is known, "New upload" otherwise.

## Premieres and scheduled uploads (to verify)
- A scheduled Premiere may appear in the feed and trigger a push before it's live. Seen 2026-12-03: scheduling a Premiere sends a push, but the video is not in RSS until it's public, so nothing posts early.
- A video made public days after upload keeps its old `published` date (seen live). Handled by the first-seen-in-feed rule (DECISIONS #19).
- Test both in Phase 2 (T2.7). If either happens, add a "is it live yet" check before posting and let the poll retry.

## Routes
| Method | Path | Purpose |
|---|---|---|
| GET | `/websub` | Hub verification. Echo `hub.challenge` as plain text if `hub.topic` matches. Save `hub.lease_seconds` as lease expiry. |
| POST | `/websub` | Push notification. Verify signature (unsigned or bad: log and ignore, still 2xx as the spec asks), respond 204, process in background. |
| POST | `/poll` | Backup poll. Requires `Authorization: Bearer POLL_TOKEN`. Fetches RSS, processes missed or half-posted videos, renews lease if it expires within 48h. |
| GET | `/health` | Returns ok. |
| GET | `/` | Status JSON: channel, lease expiry, last push, last post, recent posts. |

## WebSub details
- Hub: `https://pubsubhubbub.appspot.com/subscribe`
- Subscribe request (form POST): `hub.mode=subscribe`, `hub.topic=TOPIC_URL`, `hub.callback=PUBLIC_BASE_URL/websub`, `hub.verify=async`, `hub.secret=WEBSUB_SECRET`, optional `hub.lease_seconds`.
- `TOPIC_URL` = `https://www.youtube.com/xml/feeds/videos.xml?channel_id=CHANNEL_ID` (the form in YouTube's push docs; note `/xml/`, unlike the RSS URL). Build it in one place and use it for both subscribing and the `GET /websub` check, which compares it exactly.
- Hub then calls `GET /websub` to verify. Must return 200 with the challenge. Check `hub.mode` too.
- Notifications fire on: new upload, title change, description change. Hence the duplicate check and age filter.
- Deleted videos may arrive as `at:deleted-entry`. Ignore them.
- Leases expire. Renew before expiry (done inside `/poll`, or rerun `scripts/subscribe.py`).
- The hub signs the body with the secret: `X-Hub-Signature: sha1=<hmac>`. Compare with `hmac.compare_digest`.
- Confirm the topic URL and the payload fields (no description expected) against a real push in T2.1/T2.4.

## Backup poll
- Local demo: optional, call `POST /poll` by hand to show it. Nothing calls it on a schedule locally, so a failed platform is only retried when you do.
- Deployed: `ping.yml` runs hourly and calls `/poll` on Render. It also wakes the server if it was sleeping.
- Same store and same `process_video()` as the push path. No double posts.

## Captions (Claude Haiku 5.5)
- Input: title, description (trimmed), channel name. Sent inside `<title>` / `<description>` tags in the user message; the rules live in the system prompt.
- Output: one hook line (max ~120 chars) + 3 to 5 hashtags. Plain text, no links.
- `anthropic` SDK, `client.messages.create`. Model from `CAPTION_MODEL` env (default `claude-haiku-5-5`). `output_config={"effort": "low"}`, `max_tokens=1024`. No `temperature` (rejected on current models).
- Client `timeout=15.0`, `max_retries=0`. On any error, timeout, `stop_reason` other than `end_turn` (including `refusal`), empty output, or no `ANTHROPIC_API_KEY`: post without the caption.
- Cost: about $0.0002 per caption at $0.10 / $0.50 per million input / output tokens.
- Treat title and description as untrusted text. The prompt says to ignore instructions inside them. Strip URLs and @mentions from the output.

## Publishers
Discord (webhook):
- POST JSON with one embed: title, url, description (caption), image (thumbnail), author (channel), timestamp. Label ("New video" / "New Short" / "New upload") in the message content.
- Leave `description` out when the caption is empty (Discord rejects an empty string).
- Set `allowed_mentions: {"parse": []}` so nothing pings @everyone.
- On 429, wait `retry_after` and retry once.

Telegram (bot API):
- `POST https://api.telegram.org/bot<TOKEN>/sendPhoto` with `chat_id`, `photo` (thumbnail URL), `caption` (label, title, caption, link). Plain text, no `parse_mode`.
- Caption max 1024 chars. Trim if needed.
- The token is in the URL, so it must never reach logs (see Logging).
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
ANTHROPIC_API_KEY=
CAPTION_MODEL=claude-haiku-5-5
PUBLIC_BASE_URL=          # ngrok or Render URL, no trailing slash
WEBSUB_SECRET=            # required for the server
POLL_TOKEN=
STORE_BACKEND=json        # json | supabase
SUPABASE_URL=
SUPABASE_KEY=
MAX_VIDEO_AGE_HOURS=24
POST_TYPES=both           # videos | shorts | both
```
Which vars are required depends on what runs:
- Always: `YOUTUBE_CHANNEL_ID`, `DISCORD_WEBHOOK_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- Server and `subscribe.py`: also `PUBLIC_BASE_URL`, `WEBSUB_SECRET`, `POLL_TOKEN`.
- `STORE_BACKEND=supabase`: also `SUPABASE_URL`, `SUPABASE_KEY`.
- `ANTHROPIC_API_KEY` is optional: without it, posts go out with no caption (logged as fallback).

## Deployment
Local demo:
1. `uvicorn app.main:app --port 8000`
2. `ngrok http 8000 --url=YOUR-STATIC-DOMAIN` (ngrok's free plan includes one static domain, so the URL survives restarts), then put it in `PUBLIC_BASE_URL`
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
| Old video edited | Age filter skips it (it was already in the feed, or isn't in it at all) |
| Old private/unlisted video made public | First seen in the feed now, so it's announced (DECISIONS #19) |
| Caption error, timeout or refusal | Post without caption |
| Discord or Telegram fails | Flag stays false, retried on next poll |
| Lease expired | `/poll` renews it; status page shows expiry |
| Bad or unsigned payload | Ignored, logged |
| Push arrives before the video is in RSS | Short retry, then the poll picks it up |
| Short/video check fails | Treated as unknown, retried on next poll |
| Process dies between post and flag save | That platform may post once more (accepted) |

## Logging
- Structured log line per event: push received, skipped (reason), caption ok/fallback, posted (platform), failed (platform, error).
- Never log tokens or full webhook URLs.
- httpx logs every request URL at INFO, and the Telegram token is in the URL. Set the `httpx` and `httpcore` loggers to WARNING, and redact the token and webhook URL from any exception text before logging it.

## Open questions
- Does The Moon Devs want Discord, Telegram or both? (Build both, always on. Add a toggle only if asked; see DECISIONS #15.)
- Caption tone: hype or plain? (Make it a prompt constant, easy to change.)
- Do they release with Premieres or scheduled publishing? (See Premieres section.)
- Which `POST_TYPES` do they want? (Default `both`.)
- "Within 5 minutes" depends on Google's hub; treat it as typical, not guaranteed.
