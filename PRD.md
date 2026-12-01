# PRD: Release Bot

## Problem
An AI film and music studio uploads songs and short films to YouTube. Every upload is shared to their Discord and Telegram community by hand. It's slow, easy to forget, and the posts look different every time.

## User
The studio team (The Moon Devs / Zone Studios). Secondary: their community on Discord and Telegram.

## Goal
When a new video goes public on the studio's YouTube channel, post it to Discord and Telegram automatically, with an AI-written caption, within 5 minutes, and never post the same video twice.

## Versions

### v1: Polling (baseline)
- GitHub Actions runs on a schedule (every 30 min).
- Reads the channel's public RSS feed.
- Posts new videos to Discord and Telegram.
- Saves posted video IDs so nothing repeats.

Problems found in v1:
- Delay. A video uploaded just after a run waits for the next one. 30 to 60+ min late, since GitHub can delay scheduled runs.
- Wasted runs. About 48 runs a day, most find nothing. Doesn't scale to many channels.

### v2: Push (final)
- YouTube's WebSub hub pushes a notification to our FastAPI server when a video is published.
- Server checks for duplicates, writes the caption with Claude Haiku, posts, saves the ID.
- An hourly backup poll catches anything the push missed.
- Demo runs locally through ngrok. Optional deploy on Render.

## v2 features
1. WebSub subscribe, verify and renew for one channel.
2. Webhook endpoint that parses the Atom notification.
3. Duplicate check (ignores title/description edits and repeat notifications).
4. Age filter (ignores old videos that get edited).
5. AI caption: hook line + hashtags from title and description.
6. Fallback: if AI fails, post without the caption.
7. Discord post as a rich embed (title, link, thumbnail, caption, channel, time).
8. Telegram post as a photo with caption.
9. Hourly backup poll sharing the same store.
10. Simple status endpoint (last push, last post).

## Out of scope
- Uploading videos to YouTube (Drive to YouTube flow). Listed as future work.
- Multiple channels.
- Discord/Telegram slash commands.
- Admin dashboard or UI.
- Private or unlisted videos (they don't appear in RSS or push).

## Success criteria
- A public upload is posted to Discord and Telegram within 5 minutes.
- Editing a video's title does not create a new post.
- Repeat notifications for the same video do not create a new post.
- If the AI caption fails, the post still goes out.
- If one platform fails, the other still posts, and the failed one is retried on the next poll.
- No secrets in the repo.

## Deliverables (for the application)
- Public GitHub repo with README.
- 1 to 2 min screen recording of v2 working.
- Optional live URL (Render).
- 3 to 5 lines on how it was built and what's next.

## Deadline
Submit by the night of 5 Dec 2026 (form says 6 Dec, 5:29).
