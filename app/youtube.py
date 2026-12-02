"""YouTube helpers: channel RSS feed, WebSub push payloads, thumbnails, Short check.

A push (``parse_push``) is only a signal (DECISIONS #12): it says which video
changed. Posts always use the RSS feed's data for that video.

Video vs Short (DECISIONS #17): the RSS link already tells us. It is
``/watch?v=ID`` for videos and ``/shorts/ID`` for Shorts (checked on a real
feed, 2026-12-02), so no extra request is needed. If a link ever matches
neither, ``check_kind`` asks youtube.com/shorts/ID directly (200 = Short,
redirect to /watch = video, anything else = unknown).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

import feedparser
import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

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


# -- WebSub push payload (T2.1) -------------------------------------------------
#
# Format from YouTube's push docs (developers.google.com/youtube/v3/guides/
# push_notifications). A new upload and a title/description edit look the same:
# one <entry> with yt:videoId, yt:channelId, title, link, author, published,
# updated. No description. A deletion is an <at:deleted-entry> instead.
# To confirm against a real push in T2.4.

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
TOMBSTONE = "{http://purl.org/atompub/tombstones/1.0}"

# Push timestamps can carry nanoseconds; keep at most 6 fraction digits so
# datetime.fromisoformat accepts them on every supported Python version.
_FRACTION = re.compile(r"(\.\d{6})\d+")


class PushError(Exception):
    """The push body isn't a YouTube Atom notification we can read."""


@dataclass(frozen=True)
class PushEntry:
    video_id: str
    channel_id: str
    title: str  # for logs only: never posted (DECISIONS #12)
    link: str
    published: datetime | None
    updated: datetime | None


@dataclass(frozen=True)
class DeletedEntry:
    video_id: str
    channel_id: str  # from <at:by><uri>, "" if missing
    when: datetime | None


@dataclass(frozen=True)
class Push:
    entries: list[PushEntry] = field(default_factory=list)
    deleted: list[DeletedEntry] = field(default_factory=list)


def _parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(_FRACTION.sub(r"\1", text.strip()))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _text(el, path: str) -> str:
    found = el.find(path)
    return (found.text or "").strip() if found is not None else ""


def _channel_from_uri(uri: str) -> str:
    # https://www.youtube.com/channel/UC... -> UC...
    marker = "/channel/"
    return uri.rsplit(marker, 1)[1].strip("/") if marker in uri else ""


def parse_push(body: str | bytes) -> Push:
    """Parse a WebSub notification body. Raises PushError if it isn't an Atom
    feed. defusedxml refuses entity tricks (billion laughs, external entities),
    since the body comes from the network."""
    try:
        root = fromstring(body)
    except (ParseError, DefusedXmlException) as exc:
        raise PushError(f"Push body is not valid XML: {type(exc).__name__}") from None
    if root.tag != f"{ATOM}feed":
        raise PushError("Push body is not an Atom feed")

    entries: list[PushEntry] = []
    for e in root.findall(f"{ATOM}entry"):
        video_id = _text(e, f"{YT}videoId")
        if not video_id:
            log.warning("push entry skipped: no yt:videoId")
            continue
        link_el = e.find(f"{ATOM}link")
        link = (link_el.get("href") if link_el is not None else "") or watch_url(
            video_id
        )
        entries.append(
            PushEntry(
                video_id=video_id,
                channel_id=_text(e, f"{YT}channelId"),
                title=_text(e, f"{ATOM}title"),
                link=link,
                published=_parse_time(_text(e, f"{ATOM}published")),
                updated=_parse_time(_text(e, f"{ATOM}updated")),
            )
        )

    deleted: list[DeletedEntry] = []
    for d in root.findall(f"{TOMBSTONE}deleted-entry"):
        ref = d.get("ref") or ""  # "yt:video:VIDEO_ID"
        video_id = ref.rsplit(":", 1)[-1] if ref.startswith("yt:video:") else ""
        deleted.append(
            DeletedEntry(
                video_id=video_id,
                channel_id=_channel_from_uri(_text(d, f"{TOMBSTONE}by/{ATOM}uri")),
                when=_parse_time(d.get("when")),
            )
        )
    return Push(entries=entries, deleted=deleted)
