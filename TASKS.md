# TASKS: Release Bot

Work top to bottom. One task at a time. Each task needs its acceptance criteria met and `pytest` passing before it's done.

## Phase 0: Setup (Dec 2)
### T0.1 Repo scaffold
- Folder layout from ARCHITECTURE.md, `requirements.txt`, `.env.example`, `.gitignore` (`.env`, `__pycache__`, `.venv`).
- **Done when:** `pip install -r requirements.txt` works, `pytest` runs (0 tests ok), no secrets tracked.

### T0.2 Accounts and keys
- Discord: test server, channel, webhook URL.
- Telegram: bot via @BotFather, test channel, bot added as admin, chat ID.
- Anthropic API key (for Claude Haiku 5.5 captions).
- Your YouTube channel ID (for testing).
- **Done when:** all values are in `.env`, and a manual curl to the Discord webhook and Telegram `sendMessage` both work.

## Phase 1: v1 baseline, polling (Dec 2)
### T1.1 Config
- `app/config.py` with pydantic-settings, all env vars from ARCHITECTURE.md, including `POST_TYPES` (default `both`).
- Required vars depend on what runs (poller, server, Supabase backend). See ARCHITECTURE.md Config.
- **Done when:** missing required vars raise a clear error for each mode, and a bad `POST_TYPES` value is rejected. Tests cover it.

### T1.2 Store (JsonStore)
- `get`, `upsert`, `all_ids`, `get_meta`, `set_meta` on `data/posted.json`.
- `threading.Lock` + temp file + `os.replace` for atomic writes. "Done" = both flags true or `skipped` set.
- **Done when:** tests cover create, update flags, skipped counts as done, missing file, meta.

### T1.3 YouTube helpers
- Fetch + parse RSS into a `Video` model (id, title, link, published, description, channel).
- Thumbnail URL with maxres to hq fallback.
- Short check: `youtube.com/shorts/ID` without redirects returns `short` / `video` / `unknown`. First check whether the RSS link already shows `/shorts/` for Shorts; if so, use that.
- **Done when:** tests pass using a saved sample RSS file and recorded responses for 200, redirect to `/watch`, consent redirect, and timeout (no network in tests).

### T1.4 Publishers
- Discord embed and Telegram sendPhoto. No @everyone pings. Telegram caption trimmed to 1024.
- Label "New video" / "New Short" / "New upload". Discord: leave out `description` when the caption is empty.
- `httpx`/`httpcore` loggers at WARNING; token and webhook URL redacted from logged errors.
- Return success/failure, never raise to the caller.
- **Done when:** tests with mocked httpx pass, including a test that a failed Telegram call's log line doesn't contain the token. One manual run posts a real message to both test channels.

### T1.5 Caption
- Claude Haiku 5.5 call (anthropic SDK) with 15s timeout, no retries, effort `low`, prompt from ARCHITECTURE.md, output cleanup.
- Fallback returns empty caption on any error, a refusal, or when `ANTHROPIC_API_KEY` is unset.
- Try 5 real titles and review the captions together before marking done.
- **Done when:** tests cover success, timeout, error, junk output. One manual run gives a sensible caption.

### T1.6 Pipeline
- `process_video(video)`: per-video-ID lock, skip if done, post-type filter, caption, post to each platform not yet true, save flags after each.
- Post-type filter (only when `POST_TYPES` isn't `both`): unwanted type saves `skipped`; unknown does nothing so the next poll retries.
- **Done when:** tests cover new video, already done, one platform failed then retried, caption fallback, and `POST_TYPES` videos/shorts/both/unknown.

### T1.7 `poll.py` + `scripts/seed.py`
- `seed.py` marks current feed videos as done.
- `poll.py` fetches RSS and runs the pipeline on not-done videos within `MAX_VIDEO_AGE_HOURS`.
- **Done when:** after seed, poll posts nothing. Uploading a public test video then running poll posts it once. Running again posts nothing.

### T1.8 GitHub Actions `poll.yml`
- Cron `7,37 * * * *` + `workflow_dispatch`. Secrets from repo settings. Commits `data/posted.json` back (`contents: write`). `concurrency` group so runs never overlap.
- Can slip to Dec 3 if Phase 1 runs long. Once v2 is live, remove the cron (manual only).
- **Done when:** manual "Run workflow" succeeds and the store commit appears.

## Phase 2: v2 push (Dec 3)
### T2.1 Atom push parser
- Parse `yt:videoId`, `yt:channelId`, title, link, published, updated. Detect deleted entries.
- Note which fields a real push actually has (description expected to be missing).
- **Done when:** tests pass with sample new-upload, title-edit and deleted payloads.

### T2.2 `GET /websub` verification
- Echo `hub.challenge` (plain text, 200) if `hub.topic` exactly matches our topic URL (built in one place, `/xml/feeds/` form) and `hub.mode` is valid. Save lease expiry to meta. Else 404.
- **Done when:** tests cover match and mismatch.

### T2.3 `POST /websub` notification
- Verify `X-Hub-Signature` (secret required; unsigned or bad is logged and ignored). Return 204.
- Background task: parse, filter (channel, deleted), look the video up in RSS (short retry if missing), filter (age, done), run pipeline. Update `last_push_at`.
- Posts use RSS data, never the push body's title.
- **Done when:** tests cover valid, unsigned, bad signature, duplicate, old video, wrong channel, video not yet in RSS. Two identical pushes in a row post once.

### T2.4 Subscribe script
- `scripts/subscribe.py` sends the subscribe request using `PUBLIC_BASE_URL`, prints the hub response.
- **Done when:** with server + ngrok running, the hub verifies (GET hits `/websub`, 202 from hub), lease saved.

### T2.5 `POST /poll` backup
- Bearer token check. Fetch RSS, run pipeline on not-done videos in the age window. Renew lease if it expires within 48h.
- **Done when:** tests cover auth fail, nothing new, missed video, half-posted video retried.

### T2.6 Status + health
- `GET /health` ok. `GET /` shows channel, lease expiry, last push, last post, last 5 posts. No secrets.
- **Done when:** both return correct JSON.

### T2.7 End-to-end local test
- Server + ngrok (static domain) + subscribe. Upload a public test video.
- Also test: a scheduled Premiere, a video uploaded private then made public, and a Short with `POST_TYPES=videos`.
- **Done when:** posts land in Discord and Telegram within 5 min. Editing the title doesn't repost. Calling `/poll` doesn't repost. The Premiere is not announced before it's live (if it is, add a live check first). The Short is skipped.

## Phase 3: Submission (Dec 4)
### T3.1 README final
- Fill in real setup steps, screenshot, and demo link. Remove anything not built.
- **Done when:** a fresh clone can follow it to run locally.

### T3.2 Repo cleanup
- Public repo. No `.env`, no keys in history (run gitleaks). `.env.example` complete.
- **Done when:** gitleaks clean, repo opens without login.

### T3.3 Record demo video
- Upload, post lands, title edit, no repost. 1 to 2 min.
- **Done when:** link opens in incognito.

## Phase 4: Optional live URL (Dec 4 to 5)
### T4.1 SupabaseStore
- `posted_videos` + `meta` tables, same interface.
- **Done when:** store tests pass against both backends (Supabase test can be manual).

### T4.2 Render deploy
- Web service, env vars, `STORE_BACKEND=supabase`, subscribe with the Render URL.
- **Done when:** `/health` works on the live URL and a test upload posts.

### T4.3 `ping.yml`
- Hourly cron (`17 * * * *`) + `workflow_dispatch`, curls `RENDER_URL/poll` with the token.
- **Done when:** manual run returns 200 and the status page shows the poll.

## Phase 5: Submit (by Dec 5 night)
- Fill the form: option, repo link, video link (+ live URL if done), 3 to 5 lines from DECISIONS.md, tools used.
