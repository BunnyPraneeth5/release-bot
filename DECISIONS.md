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

## Future work
- Drive to YouTube upload flow (needs OAuth, verified app, upload quota).
- Multiple channels from one server.
- `/latest` and `/post <link>` commands in Discord/Telegram.
- Per-platform caption styles.
- Small dashboard showing post history.
