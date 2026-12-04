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

## Session 2 (2026-12-02)

### Done
- **T0.2 Accounts and keys** (manual, by you): `.env` filled in (gitignored, never committed). PowerShell tests passed for the Discord webhook, Telegram `sendMessage` (after fixing a 403: the bot needed admin rights to post) and the Anthropic key with Haiku 5.5. `PUBLIC_BASE_URL` stays empty until Phase 2.
- **T1.1 Config**: `app/config.py`.
  - `load_settings(mode)` with `"poller"` or `"server"`. Missing vars raise `ConfigError` naming them (never their values). Server mode also needs `PUBLIC_BASE_URL`, `WEBSUB_SECRET`, `POLL_TOKEN`; `STORE_BACKEND=supabase` needs the Supabase vars.
  - Secrets are `SecretStr`. Empty values count as missing. Validates `POST_TYPES`, `STORE_BACKEND`, `MAX_VIDEO_AGE_HOURS` (> 0) and the channel ID format (`UC` + 24 chars). Trailing slash stripped from `PUBLIC_BASE_URL`.
  - 25 tests in `tests/test_config.py`, all passing. Tests never read the real `.env`.
  - Checked against your real `.env`: poller mode loads; server mode correctly reports `PUBLIC_BASE_URL` missing (expected until Phase 2).

- **T1.2 Store (JsonStore)**: `app/store.py`.
  - `Store` base class (for SupabaseStore in T4.1) and `JsonStore`: `get`, `upsert`, `all_ids`, `get_meta`, `set_meta`, plus `is_done`.
  - Done = both flags `True` (real booleans only) or `skipped` set. New records start with both flags false, `kind`/`skipped` null and `first_seen`.
  - File layout `{"videos": ..., "meta": ...}`; `data/posted.json` updated to it (empty). ARCHITECTURE.md notes the layout.
  - `threading.RLock` + temp file + `os.replace`. A corrupt file raises `StoreError` and is never overwritten. A failed write leaves the old file and no temp files. Records returned are copies.
  - 23 tests in `tests/test_store.py` (create, update flags, skipped = done, missing file, meta, corrupt file, failed write, 5 threads x 20 upserts). Full suite: 48 passing.

- **T1.3 YouTube helpers**: `app/youtube.py`.
  - `Video` model; `parse_feed` / `fetch_feed` (RSS to `Video` list, UTC datetimes, description included). Anything that isn't an RSS/Atom feed (HTML error or consent page) raises `FeedError`, so it's never read as "no new videos".
  - `thumbnail_url`: HEAD maxres, fall back to hq on 404 or network error.
  - Short check: checked on a real feed that the RSS link is `/shorts/ID` for Shorts and `/watch?v=ID` for videos, so `kind` comes from the feed for free. `check_kind` (HEAD `youtube.com/shorts/ID`, consent cookie, no redirects: 200 = short, redirect to /watch = video, else unknown) is the fallback; also checked live once. ARCHITECTURE.md updated.
  - Sample feed `tests/fixtures/feed_sample.xml` (made-up videos, real structure). 33 tests, no network. Full suite: 81 passing.

- **T1.4 Publishers**: `app/publishers.py`.
  - `send_discord` (one embed, label in message content, `allowed_mentions: {"parse": []}`, no empty description, 429: wait `retry_after` up to 10s and retry once) and `send_telegram` (sendPhoto, plain text, caption ≤ 1024 with the caption trimmed before the title so the link always survives; if Telegram rejects the photo, falls back to sendMessage).
  - Both return `PostResult(ok, error)` and never raise. `httpx`/`httpcore` loggers set to WARNING; token and webhook URL redacted from every error and log line.
  - 25 tests (payload shape, labels, trimming, retries, photo fallback, network errors, no secret in errors or logs). Full suite: 106 passing.
  - Manual check (2026-12-02): one real post of the newest video on your channel to both test channels, captioned "[TEST] Release Bot publisher check (T1.4)". Discord OK, Telegram OK, and you confirmed they look right.

- **T1.5 Caption**: `app/caption.py`. Claude Haiku 5.5, effort low, 15s timeout, no retries. Title/description sent in tags with angle brackets removed; the model answers `SKIP` for injection/spam. Output cleaned (no links or @mentions, hook ≤ 140 chars, ≤ 5 hashtags). Any error, timeout, refusal, cut-off, SKIP or junk output gives an empty caption. 31 tests. Manual check: 5 real titles from your channel gave sensible captions (~1-1.5s each); an injection title got no caption.
- **T1.6 Pipeline**: `process_video()` in `app/pipeline.py`. Per-video lock, skip if done, `POST_TYPES` filter (unwanted = skipped, unknown = retry next poll), caption generated once and stored so a retried platform reuses it, flag saved right after each successful post, `<platform>_error` kept for the status page. `is_recent()` age helper. 19 tests (new, done, title edit, failed-then-retried, caption fallback, post types, 5 simultaneous triggers post once). ARCHITECTURE.md data model updated.
- **T1.7 poll.py + seed.py**: `run_poll()` (recent, not-done videos oldest first; saves `last_poll_at`). `poll.py` exits 1 on config/feed/store errors, 0 otherwise. `seed.py` marks feed videos done without touching existing records. 13 tests incl. "after seed, poll posts nothing" and "new upload posts once, then nothing". Real run: seeded 15 videos into `data/posted.json`, then `poll.py` said "nothing new".
- **T1.8 `poll.yml`**: cron `7,37 * * * *` + manual trigger, secrets from repo settings, `concurrency` group, commits `data/posted.json` back even if the poll step fails.
  - Public repo created: https://github.com/BunnyPraneeth5/release-bot (history checked first: no `.env`, no real secret values in any commit; gitleaks still due in T3.2).
  - GitHub didn't register the workflow from the repo's first push; a second push touching `poll.yml` fixed it.
  - Manual run (2026-12-02, run 46938386770): success in 1m9s, Poll step "nothing new", secrets masked in the log, store commit `f80359c` "Update posted store" pushed by the bot. Done.
- Full suite: 165 passing.

### In progress
- **Phase 1 manual checks** (need you):
  1. T1.7: upload a public test video, run `python poll.py` (or wait for the scheduled Action): it should post once; run again: nothing.

### Blockers / notes
- The scheduled Action commits `data/posted.json` every 30 min. Run `git pull --rebase` before pushing local work.
- Seen on the real feed: livestreams appear as `/watch` links like normal videos. That fits the Premiere/scheduled concern (DECISIONS #13); still to test in T2.7.
- Windows: `os.replace` can fail with a permission error if another program (antivirus, an editor) has `posted.json` open at that moment. The error is raised, not hidden. If it shows up in practice, add a short retry.

### Next
- Finish the T1.7 upload check above.
- Then Phase 2 (v2 push), starting with T2.1 Atom push parser.

## Session 3 (2026-12-03)

### Done
- **T2.1 Atom push parser**: `parse_push()` in `app/youtube.py` gives `Push(entries, deleted)`. Entries carry `yt:videoId`, `yt:channelId`, title (logs only, never posted), link, published, updated. `at:deleted-entry` is detected. Nanosecond timestamps are trimmed and converted to UTC. defusedxml refuses entity tricks, and a body that isn't an Atom feed raises `PushError`. Fixtures (`push_new_upload.xml`, `push_title_edit.xml`, `push_deleted.xml`) use made-up IDs in the structure from YouTube's push docs. As documented, the push has **no description**; still to confirm against a real push in T2.4. 18 tests.
- **Fixture fix**: the test channel ID was 25 chars (real IDs and the config validator use 24). Shortened to `UCtestchannel00000000000` in all tests and fixtures.
- **T2.2 `GET /websub`**: `app/websub.py` builds the topic URL in one place (`/xml/feeds/` form). `app/main.py` now has `create_app(settings, store, http, ...)`, so tests pass fakes; `uvicorn app.main:app` loads server-mode settings at startup. Echoes `hub.challenge` (plain text, 200) only on an exact topic match with mode subscribe/unsubscribe. Subscribe saves `lease_expires_at`, unsubscribe clears it. `hub.mode=denied` is logged and returns 200 (WebSub spec). Anything else returns 404. 18 tests.
- **T2.3 `POST /websub`**: always returns 204. HMAC signature checked in constant time (`sha1` from Google, sha256/384/512 also accepted). Missing or bad signature, or a body over 256 KB: logged and ignored. Signed pushes run `handle_push()` (`app/pipeline.py`) in the background. It saves `last_push_at`, then skips deleted / wrong channel / already done / too old by the push date, all before any RSS request. Next it looks the video up in RSS (lookups at 0, 15, 45, 90, 120 s; feed errors count as "not yet"), applies the age filter on the RSS date and runs `process_video()`. If the video never shows up, nothing is saved and the poll gets it. Posts always use RSS data (a test sends a fake push title and checks it's never posted). 23 tests, including two identical pushes posting once. A mutation check (signature check forced to pass) made those tests fail as expected.
- **T2.5 `POST /poll`**: Bearer token (constant-time compare; 401 + `WWW-Authenticate` otherwise). Runs the existing `run_poll()` (same pipeline, so no double posts) and returns JSON with what was processed (platform names only, no error text). Feed error: 502. Lease renewal: if `lease_expires_at` is missing, unreadable or within 48h, it sends a subscribe request to the hub, even when the feed failed; a renewal failure doesn't fail the poll. The hub request lives in `app/websub.py` (`subscribe()`, `needs_renewal()`) so `scripts/subscribe.py` can reuse it in T2.4. The secret is never logged or returned. 25 tests (auth fail, nothing new, missed video, half-posted retried, renewal cases).
- **T2.6 `/health` + `/`**: `/health` gives `{"status": "ok"}`. `/` shows channel, `POST_TYPES`, lease expiry, last push / poll / post and the last 5 videos the bot really posted (seeded, skipped and not-yet-posted records left out). No secrets and no error text (a test checks every secret value). 6 tests.
- Real startup check: `app.main:app` with your real `.env` (only the three server vars set to dummy values for that one process) started fine. `/health` ok; status page shows your channel and 0 recent posts (all 15 are seeded); a wrong topic gave 404, `/poll` without a token 401, an unsigned push 204. Read-only requests only; `data/posted.json` unchanged.
- **Config**: `PUBLIC_BASE_URL` must be a full `https://` URL (the hub needs a full URL, and WebSub only sends `hub.secret` to https). Caught a domain-only value in your `.env`.
- **T2.4 Subscribe**: `scripts/subscribe.py` checks `PUBLIC_BASE_URL/health` first (stops before asking the hub if the server or tunnel is down), sends the subscribe request via `app/websub.subscribe()`, then waits up to 60 s for the lease to appear on the status page. Exit 0 verified / 1 problem / 2 accepted but not verified. `--unsubscribe`, `--no-wait`. 9 tests.
  - Live run (2026-12-03): server + ngrok static domain (`*.ngrok-free.dev`) + subscribe. The first attempt stopped at the health check (502) because the server had been started before `.env` was fixed. After a restart: verified; status page shows `lease_expires_at` = 2026-12-08T10:34:13+00:00 (5-day lease). The topic URL (`/xml/feeds/` form) matched exactly. Done.
  - Still to check on the first real push (T2.7): the actual payload fields. ngrok's inspector at http://127.0.0.1:4040 shows the full request body, so no extra logging is needed.
- **poll.yml manual only** (DECISIONS #14), pushed with all Phase 2 commits (checked first: no `.env` values in any of them). Note: the Action only ever ran once, by hand; the 30-min schedule never fired on GitHub.
- **T2.7 end-to-end (in progress)**, server + ngrok + live subscription:
  1. Upload (a Short, `hULn6ur1GRc`): published 13:20:46 UTC, push at 13:20:48, found in RSS on the first lookup, caption ok, posted to Discord and Telegram by 13:20:54. **~8 s from publish to post.** Saved as `kind: short` from the RSS `/shorts/` link. Passed.
  2. Title edit of the same Short (hashtags added): push at 13:22:35, skipped `already_done`, no repost. Passed.
  3. `POST /poll` with the token: `processed: []`, no renewal (lease 5 days out); no token gave 401. Passed.
  - Bonus: YouTube also pushed an edit of an older seeded video (`eW-JN0wRTzE`, published Nov 28): skipped `already_done`.
  - **Real push payload (T2.1 check)**, read from ngrok's inspector: exactly the documented fields (videoId, channelId, title, link, author, published, updated with nanoseconds); **no description**; signed `sha1`; User-Agent `FeedFetcher-Google`. The push link is `/shorts/ID` for Shorts too. The parser and fixtures match.
- **Logging fix**: the anthropic 2.x SDK uses its own HTTP stack (`httpx2` / `httpcore2`), which logged the Anthropic request URL at INFO (no secret in it; the key is in a header). Both loggers are now at WARNING like httpx/httpcore. 3 tests. Applies after the next server restart.
- **T2.7 test 4 (Premiere), in progress.** The Premiere was an older video (uploaded unlisted 2026-07-18) set as a Premiere. Pushes seen:
  - 13:41 and 13:45 UTC: `published: 2026-07-18`; skipped `too_old`; not in RSS. **Nothing posted early.**
  - 13:48:26 UTC: same video, `published` **changed to 2026-12-03T13:45:15**, then 1 s later an `at:deleted-entry` for it (sent when a video leaves public view, not only on delete). Not in RSS after 5 lookups: `not_in_feed`. Nothing posted.
  - So YouTube does reset `published` at some point. Go-live still to watch.
  - Also: `n9Z_JyMSGKg`, a Short made public at 13:39:07 UTC, was posted 9 s later (correct for `POST_TYPES=both`).
- **First-seen-in-feed rule (DECISIONS #19)**: a video is new enough if `published` is within the window OR it first appeared in the public RSS feed within the window. `meta.feed_first_seen` is updated on every feed read; the first read (or `seed.py`) marks the current feed as "already public" so restarts never announce old videos; never pruned. Old-dated pushes get one RSS lookup, no retries. 11 new tests; a mutation check (rule off) fails 3 of them. ARCHITECTURE.md updated.
  - Server restarted on the new code; a `/poll` started tracking with the 15 current videos (Premiere not among them, so it counts as new when it goes public). `processed: []`.
- **T2.7 test 4 (Premiere), result.** New video "TermFPS Bloopers" (`Z7yTrSzGJTg`), scheduled for 14:00 UTC:
  - 13:55 UTC push when scheduled (`published` = today 13:50); not in RSS; `not_in_feed` after 5 lookups. Nothing posted.
  - **Around 13:58-13:59 the video appeared in RSS while still upcoming.** Watch page: `isUpcoming: true`, `startTimestamp` 14:00 UTC, `playabilityStatus: LIVE_STREAM_OFFLINE`. No push or poll happened in that window, so nothing posted, but a `/poll` (or the hourly `ping.yml` when deployed) **would have announced it early**.
  - 14:00:19 push at go-live; first lookup missed it (RSS answers can differ between requests), second found it ("first seen in feed"); posted to Discord and Telegram at 14:00:41. Once. Page then: `isLiveNow: true`, status `OK`.
  - Verdict: correct at go-live, but there's an early-announce gap before it. Fix proposed: a "live yet?" check on the watch page before posting (DECISIONS #13).
- Full suite: 279 passing.
- **T2.7 tests 5 and 6** (private then public; Short with `POST_TYPES=videos`): marked done by you, **not run live**. Covered by tests (`test_old_private_video_made_public_is_announced`, `test_post_types_filter_applies_to_push`, the pipeline post-type tests) and by the live Short / old-unlisted-Premiere behaviour seen above. **T2.7 done.**
- **Premiere decision** (DECISIONS #20): posting during the start countdown is fine; no live check.
- Server stopped (it ran from this session via `.claude/launch.json`, which stays local and uncommitted).
- **T3.1 README final**: real setup steps (static ngrok domain, secrets, seed, subscribe), how it works, reliability and safety, limits (incl. Premiere countdown and the 15-video feed limit), Future work (quick wins, chat commands, approval mode, dashboard), tools. Demo video link left as "coming soon" for you to fill in. Supabase/Render described as planned, not built. `.env.example` notes updated; every config variable is in it.
- **T3.2 repo check**: gitleaks is **not installed** (installing it needs your OK), so instead: a scan of the full history (35 commits, every version of every file) for your 7 `.env` secret strings and common key formats (Discord webhook, Telegram token, Anthropic/OpenAI/GitHub/Google keys, private keys, JWTs): **0 matches**; `.env` never committed; no secret-looking files tracked. Repo is public and opens without login (HTTP 200 anonymously). Run gitleaks itself before submitting if you want the named tool.

### In progress
- Nothing.

### Blockers / notes
- Not run against a live hub yet (TestClient runs the real startup and background tasks). The first live run is T2.4.
- Starting `uvicorn` with your current `.env` fails on purpose with "Missing ... PUBLIC_BASE_URL, WEBSUB_SECRET, POLL_TOKEN" until those are set (needed for T2.4).
- The status page reads each record separately (fine for a few hundred videos; SupabaseStore can do it in one query later).
- Phase 1 T1.7 upload check: covered by T2.7 test 3 (`/poll` runs the same `run_poll()` as `poll.py`).

### Next
- Record the demo (T3.3): takes, voice-over, then motion graphics + edit in a new session in the video-edit folder.
- Add the video link to README.md when it's uploaded (check it opens in incognito).
- Optional: gitleaks scan; Phase 4 (Supabase store, Render deploy, `ping.yml`).
- Local only: `data/posted.json` has runtime changes from the live tests (lease, feed tracking, posts). Don't commit them with code.

## Session 4 (2026-12-04)

### Done
- **README**: added "Scaling to big studios" to Future work (15-video feed limit -> Data API, rate limits -> posting queue with backoff, backup check on a schedule, upload order, shared feed read). Pushed.
- **T3.3 demo, recording done**: two screen takes plus a separate voiceover (3:21) with its transcript. All copied (originals untouched) to the video-edit folder `raw/ReleaseBot/`, with `Notes.md` (project facts, transcript fixes, false starts to cut).
  - During the take the Discord post appeared about 3 min late on screen. Server log: the bot sent it ~6 s after publish (00:32:52 IST), so the delay was on Discord's side. The edit trims the wait and doesn't claim it was instant.
  - Voiceover fact check vs the repo: "8-10 seconds" is fine (tested 6-8 s); "worst case about 1 minute" was never measured; Render deploy is planned, not built. Kept off on-screen text as facts.

### In progress
- T3.3: editing (explainer style with motion graphics) in a new session in the video-edit folder.

### Blockers / notes
- None.

### Next
- Finish and upload the demo video, then add its link to README.md (check it opens in incognito).
- Optional: gitleaks scan; Phase 4 (Supabase store, Render deploy, `ping.yml`).
- Local only: `data/posted.json` runtime changes stay uncommitted.

## Session 5 (2026-12-05)

### Done
- **T3.3 demo**: edited video uploaded: https://youtu.be/zKV_VcFQIVQ. Public (YouTube oEmbed answers without login). Link added to README.md.
- **Phase 5**: form submitted by you (repo link, video link, 3-5 lines, tools).
- Drafted a v3 plan (website, many creators/channels, teams); under review, not started.

### In progress
- Reviewing the v3 plan.

### Blockers / notes
- None.

### Next
- Settle v3 decisions (scope of the first version, stack, hosting, channel ownership check, branch vs new repo) before any code.
- Optional: Phase 4 (Supabase store, Render deploy, `ping.yml`), which v3 builds on.
- Local only: `data/posted.json` runtime changes stay uncommitted.
