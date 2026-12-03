# DECISIONS: Release Bot

Short log of choices and why. Newest at the bottom.

## 1. Release bot over release page or idea machine
- Plays to backend and automation strengths. Release page is mostly frontend.
- Idea machine is one prompt behind a form and a likely common pick.
- A real use case: the studio (and my own Discord) need it.

## 2. RSS feed over the YouTube Data API for reading uploads
- No API key, no quota, no OAuth.
- Gives everything needed: video ID, title, link, published time, description, thumbnail.
- Trade-off: public videos only. Fine for release announcements.

## 3. v1: GitHub Actions on a schedule
- Free on public repos, nothing to host or keep alive.
- Simple to ship first and prove the posting works.

## 4. v2: Switched from polling to WebSub push
Problems found in v1:
- Delay: a video uploaded right after a run waits for the next one. 30 to 60+ min, since GitHub can delay or drop scheduled runs.
- Wasted work: ~48 runs a day, most find nothing. Doesn't scale to many channels.

WebSub fixes both:
- YouTube's hub pushes to our server when a video is published. Usually seconds to a few minutes.
- The server only works when something actually happens.

Trade-offs:
- Needs a public HTTPS endpoint (ngrok locally, Render in production).
- Subscriptions expire, so they need renewing.
- Also fires on title/description edits.

## 5. Keep an hourly backup poll
- Push can be missed: server asleep or down, ngrok off, lease expired, hub drop.
- Hourly poll catches misses. Same store, same pipeline, so no double posts.
- Push for speed, poll for reliability.

## 6. Duplicate check + age filter
- Store keyed by video ID. Already done means skip.
- Age filter (24h): an old video edited for the first time after launch isn't in the store, but shouldn't be announced.
- Seed script marks existing videos as posted on first run, so launch doesn't spam old uploads.

## 7. Per-platform posted flags
- If Discord works and Telegram fails, retry only Telegram later.
- Avoids double posting on the platform that already succeeded.

## 8. AI caption with a hard fallback
- Gemini writes a hook line + hashtags. Adds value beyond a raw link.
- 15s timeout. Any failure means post without the caption. Posting never depends on the AI.
- Title/description are untrusted text, so the prompt ignores instructions in them and output is stripped of links and mentions.

## 9. Respond to the hub fast, process in background
- Hub expects a quick 2xx. Caption + posting can take seconds.
- Return 204 immediately, run the pipeline as a background task.

## 10. Local JSON store for the demo, Supabase when deployed
- Local: a JSON file is enough and easy to inspect on camera.
- Render free disk resets on restart, so the deployed version needs a real DB.
- Same store interface, switched by `STORE_BACKEND`.

## 11. Local demo via ngrok, live URL optional
- The video is the main proof. Local + ngrok avoids hosting issues during recording.
- Render deploy added after, as secondary proof.

## 12. A push is a signal, not the source of truth
- Without a secret, anyone who finds `/websub` could POST a fake Atom body and make the bot announce any title.
- The push payload has no description, which the caption needs.
- So: `WEBSUB_SECRET` is required, and on a push the server reads the video's details from the RSS feed and posts from that data.
- Trade-off: RSS can lag the push by a few minutes, so the lookup retries briefly. If the video still isn't in the feed, the hourly poll gets it.

## 13. Premieres and scheduled uploads: test before trusting
- A scheduled Premiere may show up in the feed and trigger a push before it goes live, so the bot could announce too early.
- A video uploaded private and made public days later might fail the age filter, depending on what `published` holds.
- Test both on the test channel during Phase 2. If either happens, check the video is live before posting and let the poll retry.

## 14. v1 becomes manual-only once v2 is live
- v1 (Actions, store committed to git) and v2 (server, own store) would both post the same video and conflict on `data/posted.json`.
- `poll.yml` stays in the repo as the baseline, but its schedule is removed (`workflow_dispatch` only) once v2 works.

## 15. Both platforms always on
- Simplest rule: a video is done when both Discord and Telegram flags are true.
- No per-platform on/off toggle for now. If the studio wants only one, add a toggle and change "done" to "all enabled platforms posted".

## 16. Build v1 fully, but small
- `poll.py` reuses `process_video()`, so v1 is cheap. It's kept for the v1 to v2 story.
- If Dec 2 runs long, T1.8 (Actions) can slip to Dec 3.

## 17. Configurable post types: videos, Shorts or both
- A studio may not want teaser Shorts announced as releases. `POST_TYPES=videos|shorts|both`, default `both`.
- Detection without the Data API: request `youtube.com/shorts/VIDEO_ID` without following redirects. 200 means Short, a redirect to `/watch` means regular video. Unofficial, so failure must be safe. If the RSS link already shows `/shorts/`, use that instead.
- Duration can't decide it: Shorts can be up to 3 min and regular videos can be that short.
- Unknown result (network error, consent page) means don't post now, retry on the next poll. A missed post can be caught later; a wrong one can't be taken back.
- Skipped videos are saved with a reason so they aren't checked again.
- Posts say "New video" or "New Short".
- With `both`, no check runs.

## 18. Captions with Claude Haiku 5.5 instead of Gemini (replaces the model choice in #8)
- About $0.0002 per caption. Existing Anthropic credits (valid until Feb 2027) cover far more posts than the project will make. Gemini's free tier was the only reason it was picked.
- A short hook line + hashtags is an easy task for Haiku, and it follows "treat the title as data" rules well.
- One provider only, no provider switch: the caption already has a fallback, so a second provider adds code without adding reliability.
- After the credits expire, whoever runs the bot needs their own Anthropic key. The model name is in `CAPTION_MODEL`, so it can change without code edits.
- Haiku has no automatic fallback model on refusal; our fallback (post without caption) covers it.

## 19. "New" also means "first seen in the public feed" (extends #6)
- Seen live on 2026-12-03: a video uploaded unlisted in July and set as a Premiere arrived in the push with `published: 2026-07-18`. YouTube keeps the original upload date, so the 24h age filter called it too old.
- Studios often upload days ahead as private and publish on release day. The old rule would miss exactly those releases.
- Rule now: a video is new enough if `published` is within `MAX_VIDEO_AGE_HOURS`, **or** it first appeared in the public RSS feed within that window. Every feed read (push lookup or poll) records first sightings in `meta.feed_first_seen`.
- The first read ever (or `seed.py`) marks everything already in the feed as "was public before we started", so starting or restarting never announces old videos. Sightings are never pruned, so a video that drops out of the feed and comes back doesn't look new.
- A push with an old upload date now gets one RSS lookup (no retries) instead of being skipped outright: edits of old videos stay cheap, and if RSS lags for a newly public one, the backup poll catches it.
- Known gaps: (1) the feed only lists the 15 newest videos (assumed to be by upload date), so an old video made public may never appear in it if 15 newer ones exist; still to see live. (2) If a newer video is deleted, a video that was never in the feed while the bot ran could slide into the 15 and be announced. Rare; accepted.

## 20. Premieres: posting during the countdown is fine, no "live yet?" check (closes #13)
- Seen live on 2026-12-03: a scheduled Premiere is not in RSS when scheduled, appears in RSS about 1-2 minutes before its start time, and the go-live push came at the start time. The bot posted 22 s later, during YouTube's start countdown, before the video plays.
- If a backup poll happens to run in those minutes before the start, the post can go out up to ~2 minutes early. That lands while viewers are in the waiting room, which is fine (even useful) for a release announcement.
- So no watch-page "is it live?" check: it would add an unofficial page request per video for no real gain. Revisit if Premieres ever show up in RSS much earlier.

## Future work
- Drive to YouTube upload flow (needs OAuth, verified app, upload quota).
- Multiple channels from one server.
- `/latest` and `/post <link>` commands in Discord/Telegram.
- Per-platform caption styles.
- Small dashboard showing post history.
