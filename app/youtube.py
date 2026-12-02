"""YouTube helpers: fetch and parse the channel RSS feed, thumbnails, Short check.

The WebSub Atom push parser comes in T2.1.

Video vs Short (DECISIONS #17): the RSS link already tells us. It is
``/watch?v=ID`` for videos and ``/shorts/ID`` for Shorts (checked on a real
feed, 2026-12-02), so no extra request is needed. If a link ever matches
neither, ``check_kind`` asks youtube.com/shorts/ID directly (200 = Short,
redirect to /watch = video, anything else = unknown).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

import feedparser
import httpx

log = logging.getLogger(__name__)

Kind = Literal["video", "short"]
KindResult = Literal["video", "short", "unknown"]

RSS_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
SHORTS_URL = "https://www.youtube.com/shorts/{video_id}"
THUMB_URL = "https://i.ytimg.com/vi/{video_id}/{name}.jpg"
TIMEOUT = 10.0
# Skips the EU cookie-consent redirect that would otherwise hide the real answer.
CONSENT_HEADERS = {"Cookie": "SOCS=CAI"}


class FeedError(Exception):
    """The feed couldn't be fetched or parsed."""


@dataclass(frozen=True)
class Video:
    id: str
    title: str
    link: str
    published: datetime  # timezone-aware, UTC
    updated: datetime | None
    description: str
    channel_id: str
    channel_name: str
    kind: Kind | None  # from the link; None if the link didn't say


def rss_url(channel_id: str) -> str:
    return RSS_URL.format(channel_id=channel_id)


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def kind_from_link(link: str) -> Kind | None:
    try:
        u = urlparse(link)
    except ValueError:
        return None
    if not (u.hostname or "").endswith("youtube.com"):
        return None
    if u.path.startswith("/shorts/"):
        return "short"
    if u.path == "/watch":
        return "video"
    return None


def _to_utc(struct) -> datetime | None:
    # feedparser gives UTC struct_time (offsets already applied).
    return datetime(*struct[:6], tzinfo=UTC) if struct else None


def parse_feed(xml: str | bytes) -> list[Video]:
    """Parse channel RSS into Videos, in feed order (newest first)."""
    parsed = feedparser.parse(xml)
    # feedparser is lenient: an HTML error or consent page parses as "a feed
    # with no entries". Treat anything that isn't Atom/RSS as an error, so a
    # bad response is never mistaken for "no new videos".
    if not parsed.get("version"):
        raise FeedError("Response is not an RSS/Atom feed")

    videos: list[Video] = []
    for e in parsed.entries:
        video_id = e.get("yt_videoid")
        published = _to_utc(e.get("published_parsed"))
        if not video_id or published is None:
            log.warning("feed entry skipped: missing video id or published date")
            continue
        link = e.get("link") or watch_url(video_id)
        videos.append(
            Video(
                id=video_id,
                title=(e.get("title") or "").strip(),
                link=link,
                published=published,
                updated=_to_utc(e.get("updated_parsed")),
                description=(e.get("summary") or "").strip(),
                channel_id=e.get("yt_channelid") or "",
                channel_name=(e.get("author") or "").strip(),
                kind=kind_from_link(link),
            )
        )
    return videos


def fetch_feed(channel_id: str, client: httpx.Client | None = None) -> list[Video]:
    """Fetch and parse the channel feed. Raises FeedError on any failure."""
    url = rss_url(channel_id)
    try:
        if client is None:
            with httpx.Client(timeout=TIMEOUT) as c:
                resp = c.get(url)
        else:
            resp = client.get(url, timeout=TIMEOUT)
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise FeedError(
            f"Feed request failed: HTTP {exc.response.status_code}"
        ) from exc
    except httpx.HTTPError as exc:
        raise FeedError(f"Feed request failed: {type(exc).__name__}") from exc
    return parse_feed(resp.content)


def thumbnail_url(video_id: str, client: httpx.Client) -> str:
    """maxresdefault if it exists (HEAD 200), else hqdefault, which always exists."""
    maxres = THUMB_URL.format(video_id=video_id, name="maxresdefault")
    try:
        resp = client.head(maxres, timeout=TIMEOUT)
        if resp.status_code == 200:
            return maxres
    except httpx.HTTPError:
        log.info("thumbnail check failed for %s, using hqdefault", video_id)
    return THUMB_URL.format(video_id=video_id, name="hqdefault")


def check_kind(video_id: str, client: httpx.Client) -> KindResult:
    """Ask youtube.com/shorts/ID without following redirects. Unofficial, so
    anything unexpected is "unknown" (the caller retries later)."""
    try:
        resp = client.head(
            SHORTS_URL.format(video_id=video_id),
            headers=CONSENT_HEADERS,
            follow_redirects=False,
            timeout=TIMEOUT,
        )
    except httpx.HTTPError:
        return "unknown"
    if resp.status_code == 200:
        return "short"
    if resp.is_redirect:
        target = urlparse(resp.headers.get("location", ""))
        if (
            (target.hostname or "").endswith("youtube.com")
            and target.path == "/watch"
            and not (target.hostname or "").startswith("consent.")
        ):
            return "video"
    return "unknown"


def resolve_kind(video: Video, client: httpx.Client) -> KindResult:
    """Kind from the feed link if it says; otherwise ask YouTube."""
    return video.kind or check_kind(video.id, client)
