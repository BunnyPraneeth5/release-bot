"""Mark the channel's current feed videos as already posted.

    python scripts/seed.py

Run once before the first poll or push, so launch doesn't announce old uploads
(DECISIONS #6). Only adds videos that aren't in the store yet: a video that is
half-posted or skipped is left alone.
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.config import ConfigError, load_settings  # noqa: E402
from app.store import JsonStore, Store, StoreError  # noqa: E402
from app.pipeline import note_feed  # noqa: E402
from app.youtube import FeedError, Video, fetch_feed  # noqa: E402


def seed(store: Store, videos: list[Video]) -> int:
    """Mark each video not already in the store as done. Returns how many."""
    known = store.all_ids()
    added = 0
    for v in videos:
        if v.id in known:
            continue
        store.upsert(
            v.id,
            {
                "title": v.title,
                "published": v.published.isoformat(),
                "kind": v.kind,
                "discord": True,
                "telegram": True,
                "seeded": True,
            },
        )
        added += 1
    return added


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    log = logging.getLogger("seed")
    try:
        settings = load_settings("poller")
        if settings.store_backend != "json":
            log.error("seed.py only supports STORE_BACKEND=json (SupabaseStore comes in T4.1)")
            return 1
        with httpx.Client() as http:
            videos = fetch_feed(settings.youtube_channel_id or "", http)
        store = JsonStore()
        added = seed(store, videos)
        # Start feed tracking too, so these count as "already public" (DECISIONS #19).
        note_feed(store, videos, datetime.now(UTC))
    except (ConfigError, FeedError, StoreError) as exc:
        log.error("%s", exc)
        return 1
    log.info("seeded %d of %d feed videos (others were already in the store)", added, len(videos))
    return 0


if __name__ == "__main__":
    sys.exit(main())
