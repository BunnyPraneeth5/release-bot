"""process_video(): dedupe, post-type filter, caption, publish, save.

This is the only place that posts (AGENTS.md). Push (T2.3), backup poll (T2.5)
and poll.py (T1.7) all call it, so the rules live in one spot:

1. Per-video lock, so two triggers for the same video can't post twice
   (in-memory: one process only, see ARCHITECTURE.md).
2. Already done (both platforms posted, or skipped): do nothing.
3. Post-type filter, only when POST_TYPES isn't "both": unwanted type is saved
   as skipped; "unknown" saves nothing so the next poll retries.
4. Caption once per video and keep it in the record, so a retried platform
   gets the same caption as the one that already posted.
5. Post to each platform not yet true; save its flag right after it succeeds.

The age filter is the caller's job (poll and push both apply ``is_recent``,
which also counts a video first seen in the public feed recently: DECISIONS #19).
``run_poll`` (poll.py, POST /poll) and ``handle_push`` (POST /websub) are the
two callers.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from app.caption import generate_caption
from app.config import Settings
from app.publishers import PostResult, send_discord, send_telegram
from app.store import PLATFORMS, Store, is_done
from app.youtube import (
    FeedError,
    PushError,
    Video,
    fetch_feed,
    parse_push,
    resolve_kind,
    thumbnail_url,
)

log = logging.getLogger(__name__)

Status = Literal[
    "posted", "partial", "failed", "already_done", "skipped", "unknown_kind"
]

WANTED = {"videos": {"video"}, "shorts": {"short"}, "both": {"video", "short"}}

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(video_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(video_id, threading.Lock())


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def is_recent(
    video: Video,
    max_age_hours: int,
    now: datetime | None = None,
    first_seen_in_feed: str | None = None,
) -> bool:
    """New enough to announce: published within the window, OR first seen in
    the public feed within the window (DECISIONS #19). The second case covers
    a video uploaded as private/unlisted long ago and made public now: YouTube
    keeps the original upload date as ``published`` (seen live 2026-12-03)."""
    now = now or datetime.now(UTC)
    window = timedelta(hours=max_age_hours)
    if now - video.published <= window:
        return True
    if first_seen_in_feed:
        try:
            return now - datetime.fromisoformat(first_seen_in_feed) <= window
        except ValueError:
            return False
    return False


# -- when each video first showed up in the public feed (DECISIONS #19) ----------
#
# meta["feed_first_seen"] = {video_id: ISO time first seen in the feed, or None}
# None means "already in the feed when we started watching": its age comes
# from `published` only. Updated on every feed read (push lookups and polls).
# Never pruned: a video that drops out of the feed and comes back (e.g. a newer
# one was deleted) must not look new. One short entry per video ever seen.

FEED_SEEN_KEY = "feed_first_seen"
_feed_seen_guard = threading.Lock()


def note_feed(
    store: Store, videos: list[Video], now: datetime
) -> dict[str, str | None]:
    """Record first sightings for ``videos`` and return the whole map. The very
    first call (no map yet) marks everything as already there, so starting or
    restarting the bot never announces old videos."""
    with _feed_seen_guard:  # push and poll threads can read the feed at once
        seen: dict[str, str | None] | None = store.get_meta(FEED_SEEN_KEY)
        if seen is None:
            seen = {v.id: None for v in videos}
            store.set_meta(FEED_SEEN_KEY, seen)
            log.info("feed tracking started with %d videos already public", len(seen))
            return seen
        stamp = now.isoformat(timespec="seconds")
        new = [v.id for v in videos if v.id not in seen]
        if new:
            for vid in new:
                seen[vid] = stamp
            store.set_meta(FEED_SEEN_KEY, seen)
            log.info("first seen in feed: %s", ", ".join(new))
        return seen


@dataclass
class Outcome:
    video_id: str
    status: Status
    posted: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


CaptionFn = Callable[[Video, "str | None", str], str]
SendFn = Callable[..., PostResult]


def process_video(
    video: Video,
    settings: Settings,
    store: Store,
    http: httpx.Client,
    *,
    caption_fn: CaptionFn | None = None,
    discord_fn: SendFn = send_discord,
    telegram_fn: SendFn = send_telegram,
) -> Outcome:
    caption_fn = caption_fn or (lambda v, key, model: generate_caption(v, key, model))
    with _lock_for(video.id):
        record = store.get(video.id)
        if is_done(record):
            return Outcome(video.id, "already_done")

        if record is None:
            record = store.upsert(
                video.id,
                {
                    "title": video.title,
                    "published": video.published.isoformat(),
                    "kind": video.kind,
                },
            )

        # -- post-type filter ---------------------------------------------------
        kind = record.get("kind") or video.kind
        if settings.post_types != "both":
            if kind is None:
                resolved = resolve_kind(video, http)
                if resolved == "unknown":
                    log.info(
                        "skipped video=%s reason=kind_unknown (retry next poll)",
                        video.id,
                    )
                    return Outcome(video.id, "unknown_kind")
                kind = resolved
                store.upsert(video.id, {"kind": kind})
            if kind not in WANTED[settings.post_types]:
                store.upsert(video.id, {"skipped": kind})
                log.info("skipped video=%s reason=%s_not_wanted", video.id, kind)
                return Outcome(video.id, "skipped")

        # -- caption + thumbnail ------------------------------------------------
        caption = record.get("caption")
        if caption is None:
            key = (
                settings.anthropic_api_key.get_secret_value()
                if settings.anthropic_api_key
                else None
            )
            caption = caption_fn(video, key, settings.caption_model) or ""
            store.upsert(video.id, {"caption": caption})
        thumb = thumbnail_url(video.id, http)

        # -- publish ------------------------------------------------------------
        senders: dict[str, Callable[[], PostResult]] = {
            "discord": lambda: discord_fn(
                _secret(settings.discord_webhook_url), video, caption, thumb, kind, http
            ),
            "telegram": lambda: telegram_fn(
                _secret(settings.telegram_bot_token),
                settings.telegram_chat_id or "",
                video,
                caption,
                thumb,
                kind,
                http,
            ),
        }
        outcome = Outcome(video.id, "failed")
        for platform in PLATFORMS:
            if record.get(platform) is True:
                continue
            result = senders[platform]()
            if result.ok:
                store.upsert(video.id, {platform: True, f"{platform}_error": None})
                outcome.posted.append(platform)
            else:
                store.upsert(video.id, {f"{platform}_error": result.error})
                outcome.failed[platform] = result.error or "unknown error"

        if outcome.posted:
            store.set_meta("last_post_at", _now())
        if store.is_done(video.id):
            outcome.status = "posted"
        elif outcome.posted:
            outcome.status = "partial"
        return outcome


def _secret(value) -> str:
    return value.get_secret_value() if value is not None else ""


# -- polling (poll.py now, POST /poll in T2.5) -----------------------------------


def run_poll(
    settings: Settings,
    store: Store,
    http: httpx.Client,
    *,
    now: datetime | None = None,
    process: Callable[..., Outcome] = process_video,
) -> list[Outcome]:
    """Fetch the feed and run process_video on every recent, not-done video,
    oldest first so posts land in upload order. Raises FeedError if the feed
    can't be read (the caller decides how to report it)."""
    videos = fetch_feed(settings.youtube_channel_id or "", http)
    now = now or datetime.now(UTC)
    seen = note_feed(store, videos, now)
    outcomes: list[Outcome] = []
    for video in sorted(videos, key=lambda v: v.published):
        if store.is_done(video.id):
            continue
        if not is_recent(video, settings.max_video_age_hours, now, seen.get(video.id)):
            log.info("skipped video=%s reason=too_old", video.id)
            continue
        outcomes.append(process(video, settings, store, http))
    store.set_meta("last_poll_at", now.isoformat(timespec="seconds"))
    return outcomes


# -- push (POST /websub background task, T2.3) -----------------------------------

# RSS can lag the push by a few minutes. Wait this long before each retry
# (first lookup is immediate): lookups at 0, 15, 45, 90, 120 s. After that the
# backup poll gets it (DECISIONS #12).
RSS_RETRY_DELAYS: tuple[float, ...] = (15, 30, 45, 30)


def _find_in_feed(
    video_id: str,
    settings: Settings,
    store: Store,
    http: httpx.Client,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
    delays: tuple[float, ...],
) -> tuple[Video | None, str | None]:
    """Look the video up in RSS, retrying after each delay. Every successful
    read also updates feed_first_seen. Returns (video, first_seen_in_feed)."""
    attempts = (0.0, *delays)
    for n, delay in enumerate(attempts, start=1):
        if delay:
            sleep(delay)
        try:
            videos = fetch_feed(settings.youtube_channel_id or "", http)
        except FeedError as exc:
            log.warning(
                "video=%s feed lookup failed (attempt %d/%d): %s",
                video_id,
                n,
                len(attempts),
                exc,
            )
            continue
        seen = note_feed(store, videos, clock())
        for v in videos:
            if v.id == video_id:
                return v, seen.get(video_id)
        log.info("video=%s not in feed yet (attempt %d/%d)", video_id, n, len(attempts))
    return None, None


def handle_push(
    body: bytes,
    settings: Settings,
    store: Store,
    http: httpx.Client,
    *,
    process: Callable[..., Outcome] = process_video,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    retry_delays: tuple[float, ...] = RSS_RETRY_DELAYS,
) -> list[tuple[str, str]]:
    """Handle one verified (signed) push. Runs after the 204 has been sent.

    The push only says which video changed. Posts use the RSS feed's data for
    it, never the push body's title (DECISIONS #12). Returns (video_id,
    result) pairs, where result is a skip reason or the Outcome status.
    """
    now = clock()
    store.set_meta("last_push_at", now.isoformat(timespec="seconds"))
    try:
        push = parse_push(body)
    except PushError as exc:
        log.warning("push ignored: %s", exc)
        return []

    results: list[tuple[str, str]] = []

    def skip(video_id: str, reason: str) -> None:
        log.info("skipped video=%s reason=%s", video_id, reason)
        results.append((video_id, reason))

    for d in push.deleted:
        skip(d.video_id or "?", "deleted")

    for entry in push.entries:
        log.info("push received video=%s", entry.video_id)
        if entry.channel_id != settings.youtube_channel_id:
            skip(entry.video_id, "wrong_channel")
            continue
        if store.is_done(entry.video_id):  # duplicate push or title edit
            skip(entry.video_id, "already_done")
            continue
        # An old upload date can't decide on its own: it may be an old
        # private/unlisted video made public now (DECISIONS #19). But edits
        # of old videos are common, so those get one lookup, no retries;
        # if RSS lags for a newly public one, the backup poll catches it.
        old_by_push_date = (
            entry.published is not None
            and now - entry.published > timedelta(hours=settings.max_video_age_hours)
        )
        delays = () if old_by_push_date else retry_delays

        video, first_seen = _find_in_feed(
            entry.video_id, settings, store, http, sleep, clock, delays
        )
        if video is None:
            skip(entry.video_id, "not_in_feed")  # the backup poll will retry
            continue
        if not is_recent(video, settings.max_video_age_hours, now, first_seen):
            skip(entry.video_id, "too_old")
            continue
        if now - video.published > timedelta(hours=settings.max_video_age_hours):
            log.info(
                "video=%s has an old upload date (%s) but first appeared in the "
                "feed at %s: newly public, announcing",
                video.id,
                video.published.isoformat(),
                first_seen,
            )

        outcome = process(video, settings, store, http)
        log.info(
            "push processed video=%s status=%s posted=%s failed=%s",
            video.id,
            outcome.status,
            outcome.posted,
            list(outcome.failed),
        )
        results.append((video.id, outcome.status))
    return results
