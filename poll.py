"""v1 standalone poller (used by GitHub Actions, and handy by hand).

    python poll.py

Fetches the channel RSS feed and runs process_video() on every video that is
not done yet and was published within MAX_VIDEO_AGE_HOURS.

Exit codes: 0 = ran (even if a platform failed: that one is retried next run,
and the store must still be committed), 1 = config, feed or store problem.
"""

from __future__ import annotations

import logging
import sys

import httpx

from app.config import ConfigError, load_settings
from app.pipeline import run_poll
from app.store import JsonStore, StoreError
from app.youtube import FeedError


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("poll")
    try:
        settings = load_settings("poller")
        if settings.store_backend != "json":
            log.error("poll.py only supports STORE_BACKEND=json (SupabaseStore comes in T4.1)")
            return 1
        store = JsonStore()
        with httpx.Client() as http:
            outcomes = run_poll(settings, store, http)
    except (ConfigError, FeedError, StoreError) as exc:
        log.error("%s", exc)
        return 1

    if not outcomes:
        log.info("nothing new")
    for o in outcomes:
        log.info("video=%s status=%s posted=%s failed=%s", o.video_id, o.status, o.posted, list(o.failed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
