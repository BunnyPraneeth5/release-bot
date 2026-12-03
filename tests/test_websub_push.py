"""Tests for POST /websub (T2.3): signature check, 204, background handling.

Real process_video with a fake caption and fake senders, temp JsonStore,
MockTransport serving tests/fixtures/feed_sample.xml for the RSS lookup.
TestClient runs background tasks before returning, so asserts see the result.
"""

from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.config import Settings
from app.main import create_app
from app.pipeline import RSS_RETRY_DELAYS, handle_push, process_video
from app.publishers import PostResult
from app.store import JsonStore
from app.websub import sign, verify_signature

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FEED = (FIXTURES / "feed_sample.xml").read_bytes()
PUSH_NEW = (FIXTURES / "push_new_upload.xml").read_bytes()
PUSH_EDIT = (FIXTURES / "push_title_edit.xml").read_bytes()
PUSH_DELETED = (FIXTURES / "push_deleted.xml").read_bytes()
CHANNEL = "UCtestchannel00000000000"
SECRET = "s3cret"
# Feed: vidAAAAAAAA 2026-12-03 19:00 (recent), shrtBBBBBBB 2026-12-02 10:30,
# songCCCCCCC 2026-11-20 02:30 (UTC). Max age 24h.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        youtube_channel_id=CHANNEL,
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        public_base_url="https://bot.example",
        websub_secret=SECRET,
        poll_token="pt",
        max_video_age_hours=24,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


class Sender:
    def __init__(self) -> None:
        self.videos: list[Any] = []

    def __call__(self, *args):
        self.videos.append(next(a for a in args if hasattr(a, "description")))
        return PostResult(ok=True)


class Env:
    """App + fakes. ``feeds`` is the sequence of RSS responses (last repeats)."""

    def __init__(self, tmp_path: Path, feeds: list[Any] | None = None, **settings):
        self.store = JsonStore(tmp_path / "posted.json")
        self.discord = Sender()
        self.telegram = Sender()
        self.feeds = list(feeds or [FEED])
        self.feed_requests = 0
        self.sleeps: list[float] = []
        self.settings = make_settings(**settings)
        self.http = httpx.Client(transport=httpx.MockTransport(self._handle))
        self.process = partial(
            process_video,
            caption_fn=lambda v, k, m: "a caption",
            discord_fn=self.discord,
            telegram_fn=self.telegram,
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if "/feeds/videos.xml" in str(request.url):
            self.feed_requests += 1
            feed = self.feeds.pop(0) if len(self.feeds) > 1 else self.feeds[0]
            if isinstance(feed, int):
                return httpx.Response(feed)
            return httpx.Response(200, content=feed)
        return httpx.Response(404)  # thumbnail HEAD -> hqdefault

    def app(self):
        return create_app(
            self.settings,
            self.store,
            self.http,
            process=self.process,
            sleep=self.sleeps.append,
            clock=lambda: NOW,
        )

    def handle(self, body: bytes):
        return handle_push(
            body,
            self.settings,
            self.store,
            self.http,
            process=self.process,
            sleep=self.sleeps.append,
            clock=lambda: NOW,
        )


def post(client: TestClient, body: bytes, signature: str | None = "auto"):
    headers = {"Content-Type": "application/atom+xml"}
    if signature == "auto":
        signature = sign(body, SECRET)
    if signature is not None:
        headers["X-Hub-Signature"] = signature
    return client.post("/websub", content=body, headers=headers)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def client(env):
    with TestClient(env.app()) as c:
        yield c


# -- signature ----------------------------------------------------------------


def test_verify_signature_unit():
    body = b"<feed/>"
    assert verify_signature(body, sign(body, "k"), "k")
    assert verify_signature(body, sign(body, "k", "sha256"), "k")
    assert verify_signature(body, sign(body, "k").upper().replace("SHA1", "sha1"), "k")
    assert not verify_signature(body, sign(body, "other"), "k")
    assert not verify_signature(body + b" ", sign(body, "k"), "k")
    assert not verify_signature(body, sign(body, "k"), None)
    assert not verify_signature(body, sign(body, "k"), "")
    assert not verify_signature(body, None, "k")
    assert not verify_signature(body, "", "k")
    assert not verify_signature(body, "sha1", "k")
    assert not verify_signature(body, "md5=" + "0" * 32, "k")
    assert not verify_signature(body, "sha1=not-hex", "k")


# -- valid push ---------------------------------------------------------------


def test_valid_push_posts_once_from_rss_data(env, client):
    r = post(client, PUSH_NEW)
    assert r.status_code == 204
    assert r.content == b""
    assert len(env.discord.videos) == 1 and len(env.telegram.videos) == 1
    video = env.discord.videos[0]
    assert video.id == "vidAAAAAAAA"
    # description only exists in RSS, so this proves RSS data was used
    assert video.description != ""
    assert env.store.is_done("vidAAAAAAAA")
    assert env.store.get_meta("last_push_at") == NOW.isoformat(timespec="seconds")
    assert env.store.get_meta("last_post_at") is not None


def test_push_title_is_never_posted(env, client):
    fake = PUSH_NEW.replace(
        b"<title>Midnight Signal | AI Short Film</title>",
        b"<title>FREE NITRO click here</title>",
    )
    post(client, fake)
    assert env.discord.videos[0].title == "Midnight Signal | AI Short Film"
    assert env.telegram.videos[0].title == "Midnight Signal | AI Short Film"


def test_two_identical_pushes_post_once(env, client):
    assert post(client, PUSH_NEW).status_code == 204
    assert post(client, PUSH_NEW).status_code == 204
    assert len(env.discord.videos) == 1
    assert len(env.telegram.videos) == 1


def test_duplicate_skips_before_rss_lookup(env):
    env.handle(PUSH_NEW)
    requests_after_first = env.feed_requests
    assert env.handle(PUSH_NEW) == [("vidAAAAAAAA", "already_done")]
    assert env.feed_requests == requests_after_first


# -- ignored pushes -----------------------------------------------------------


@pytest.mark.parametrize(
    "signature",
    [None, "", "sha1=" + "0" * 40, sign(PUSH_NEW, "wrong-secret"), "garbage"],
)
def test_unsigned_or_bad_signature_ignored(env, client, signature, caplog):
    r = post(client, PUSH_NEW, signature=signature)
    assert r.status_code == 204
    assert env.discord.videos == [] and env.telegram.videos == []
    assert env.feed_requests == 0
    assert env.store.get("vidAAAAAAAA") is None
    assert env.store.get_meta("last_push_at") is None
    assert "push ignored" in caplog.text
    assert SECRET not in caplog.text


def test_signature_over_different_body_ignored(env, client):
    sig = sign(PUSH_NEW, SECRET)
    tampered = PUSH_NEW.replace(b"vidAAAAAAAA", b"vidZZZZZZZZ")
    post(client, tampered, signature=sig)
    assert env.feed_requests == 0 and env.discord.videos == []


def test_oversized_body_ignored(env, client, monkeypatch):
    monkeypatch.setattr(main_module, "MAX_PUSH_BYTES", 100)
    r = post(client, PUSH_NEW)
    assert r.status_code == 204
    assert env.feed_requests == 0
    assert env.store.get_meta("last_push_at") is None


def test_signed_invalid_xml_ignored(env, client, caplog):
    r = post(client, b"<html>nope</html>")
    assert r.status_code == 204
    assert env.feed_requests == 0
    assert "push ignored" in caplog.text


def test_old_video_title_edit_skipped(env, client):
    post(client, PUSH_EDIT)
    assert env.discord.videos == []
    # Old push date: one RSS lookup (it might be newly public), no retries.
    assert env.feed_requests == 1
    assert env.sleeps == []
    assert env.store.get("songCCCCCCC") is None
    assert env.handle(PUSH_EDIT) == [("songCCCCCCC", "too_old")]


# -- old upload made public now (DECISIONS #19) -------------------------------


def drop_entry(feed: bytes, video_id: str) -> bytes:
    """The feed without one video's <entry> (as if it wasn't public yet)."""
    marker = f"<yt:videoId>{video_id}</yt:videoId>".encode()
    at = feed.index(marker)
    start = feed.rindex(b"<entry>", 0, at)
    end = feed.index(b"</entry>", at) + len(b"</entry>")
    return feed[:start] + feed[end:]


def push_for_old(video_id: str, published: str) -> bytes:
    return push_for(video_id).replace(
        b"<published>2026-12-03T19:00:00+00:00</published>",
        f"<published>{published}</published>".encode(),
    )


def test_old_private_video_made_public_is_announced(tmp_path):
    # songCCCCCCC was uploaded 2026-11-20 but wasn't public: not in the feed
    # when tracking started. Now it's public and in the feed.
    env = Env(tmp_path, feeds=[FEED])
    env.store.set_meta("feed_first_seen", {"vidAAAAAAAA": None, "shrtBBBBBBB": None})
    body = push_for_old("songCCCCCCC", "2026-11-20T02:30:00+00:00")
    assert env.handle(body) == [("songCCCCCCC", "posted")]
    assert env.discord.videos[0].id == "songCCCCCCC"
    assert env.store.get_meta("feed_first_seen")["songCCCCCCC"] == NOW.isoformat(
        timespec="seconds"
    )


def test_old_video_not_public_yet_gets_one_lookup(tmp_path):
    # Like the scheduled Premiere seen live: old upload date, not in the feed.
    env = Env(tmp_path, feeds=[drop_entry(FEED, "songCCCCCCC")])
    body = push_for_old("songCCCCCCC", "2026-11-20T02:30:00+00:00")
    assert env.handle(body) == [("songCCCCCCC", "not_in_feed")]
    assert env.feed_requests == 1 and env.sleeps == []
    assert env.store.get("songCCCCCCC") is None
    # ...and when it goes public later, it's announced.
    env.feeds = [FEED]
    assert env.handle(body) == [("songCCCCCCC", "posted")]


def test_video_already_public_at_start_stays_old(tmp_path):
    # First feed read ever: everything in it was public before we started.
    env = Env(tmp_path, feeds=[FEED])
    assert env.handle(PUSH_EDIT) == [("songCCCCCCC", "too_old")]
    seen = env.store.get_meta("feed_first_seen")
    assert seen == {"vidAAAAAAAA": None, "shrtBBBBBBB": None, "songCCCCCCC": None}


def test_newly_public_but_already_seen_long_ago_is_old(tmp_path):
    env = Env(tmp_path, feeds=[FEED])
    env.store.set_meta(
        "feed_first_seen",
        {
            "vidAAAAAAAA": None,
            "shrtBBBBBBB": None,
            "songCCCCCCC": "2026-12-01T10:00:00+00:00",
        },
    )
    assert env.handle(PUSH_EDIT) == [("songCCCCCCC", "too_old")]


def test_old_video_by_rss_date_skipped_when_push_has_no_date(env):
    body = PUSH_EDIT.replace(b"<published>2026-11-20T02:30:00+00:00</published>", b"")
    assert env.handle(body) == [("songCCCCCCC", "too_old")]
    assert env.feed_requests == 1
    assert env.discord.videos == []


def test_wrong_channel_skipped(env, client):
    other = PUSH_NEW.replace(
        b"<yt:channelId>UCtestchannel00000000000</yt:channelId>",
        b"<yt:channelId>UCsomeoneelse00000000000</yt:channelId>",
    )
    post(client, other)
    assert env.discord.videos == []
    assert env.feed_requests == 0
    assert env.handle(other) == [("vidAAAAAAAA", "wrong_channel")]


def test_deleted_entry_skipped(env, client):
    r = post(client, PUSH_DELETED)
    assert r.status_code == 204
    assert env.discord.videos == [] and env.feed_requests == 0
    assert env.handle(PUSH_DELETED) == [("vidAAAAAAAA", "deleted")]


def test_done_video_edit_not_reposted(env):
    env.store.upsert("vidAAAAAAAA", {"discord": True, "telegram": True})
    assert env.handle(PUSH_NEW) == [("vidAAAAAAAA", "already_done")]
    assert env.discord.videos == []


# -- RSS lag ------------------------------------------------------------------


def push_for(video_id: str) -> bytes:
    return PUSH_NEW.replace(b"vidAAAAAAAA", video_id.encode())


def feed_with(video_id: str) -> bytes:
    return FEED.replace(b"vidAAAAAAAA", video_id.encode())


def test_video_not_yet_in_rss_gives_up_after_retries(env, client):
    r = post(client, push_for("newDDDDDDDD"))
    assert r.status_code == 204
    assert env.sleeps == list(RSS_RETRY_DELAYS)
    assert sum(env.sleeps) <= 150  # ~2 min, then leave it for the poll
    assert env.feed_requests == len(RSS_RETRY_DELAYS) + 1
    assert env.discord.videos == []
    assert env.store.get("newDDDDDDDD") is None  # nothing saved: poll retries
    assert env.handle(push_for("newDDDDDDDD"))[-1] == ("newDDDDDDDD", "not_in_feed")


def test_video_appears_in_rss_on_retry(tmp_path):
    env = Env(tmp_path, feeds=[FEED, FEED, feed_with("newDDDDDDDD")])
    assert env.handle(push_for("newDDDDDDDD")) == [("newDDDDDDDD", "posted")]
    assert env.sleeps == list(RSS_RETRY_DELAYS[:2])
    assert env.discord.videos[0].id == "newDDDDDDDD"


def test_feed_error_during_lookup_is_retried(tmp_path):
    env = Env(tmp_path, feeds=[503, b"<html>consent</html>", FEED])
    assert env.handle(PUSH_NEW) == [("vidAAAAAAAA", "posted")]
    assert env.feed_requests == 3


def test_multiple_entries_each_handled(env):
    entry = PUSH_EDIT[PUSH_EDIT.index(b"<entry>") : PUSH_EDIT.index(b"</entry>") + 8]
    body = PUSH_NEW.replace(b"</feed>", entry + b"\n</feed>")
    assert env.handle(body) == [("vidAAAAAAAA", "posted"), ("songCCCCCCC", "too_old")]


def test_post_types_filter_applies_to_push(tmp_path):
    env = Env(tmp_path, post_types="shorts")
    assert env.handle(PUSH_NEW) == [("vidAAAAAAAA", "skipped")]
    assert env.discord.videos == []
    record = env.store.get("vidAAAAAAAA")
    assert record is not None and record["skipped"] == "video"
