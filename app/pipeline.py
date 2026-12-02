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

The age filter is the caller's job (poll and push both apply ``is_recent``).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from app.caption import generate_caption
from app.config import Settings
from app.publishers import PostResult, send_discord, send_telegram
from app.store import PLATFORMS, Store, is_done
from app.youtube import Video, resolve_kind, thumbnail_url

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


def is_recent(video: Video, max_age_hours: int, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    return now - video.published <= timedelta(hours=max_age_hours)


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
    from app.youtube import fetch_feed  # local import keeps module import light

    videos = fetch_feed(settings.youtube_channel_id or "", http)
    now = now or datetime.now(UTC)
    outcomes: list[Outcome] = []
    for video in sorted(videos, key=lambda v: v.published):
        if store.is_done(video.id):
            continue
        if not is_recent(video, settings.max_video_age_hours, now):
            log.info("skipped video=%s reason=too_old", video.id)
            continue
        outcomes.append(process(video, settings, store, http))
    store.set_meta("last_poll_at", now.isoformat(timespec="seconds"))
    return outcomes
