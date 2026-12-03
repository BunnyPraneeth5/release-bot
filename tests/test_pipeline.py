"""Tests for app.pipeline.process_video. Real JsonStore on a temp file; fake
caption and senders; httpx.MockTransport for thumbnail / Short checks."""

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.pipeline import is_recent, process_video
from app.publishers import PostResult
from app.store import JsonStore
from app.youtube import Video

NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


def make_video(**overrides: Any) -> Video:
    fields: dict[str, Any] = dict(
        id="vid1",
        title="Midnight Signal",
        link="https://www.youtube.com/watch?v=vid1",
        published=datetime(2026, 12, 3, 19, 0, tzinfo=UTC),
        updated=None,
        description="desc",
        channel_id="UCtestchannel00000000000",
        channel_name="Zone Studios Test",
        kind="video",
    )
    fields.update(overrides)
    return Video(**fields)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        youtube_channel_id="UC" + "x" * 22,
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        anthropic_api_key="sk-fake",
        post_types="both",
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


class Sender:
    """Fake publisher: returns queued results and records calls."""

    def __init__(self, *results: bool):
        self.results = list(results) or [True]
        self.calls: list[tuple] = []

    def __call__(self, *args):
        self.calls.append(args)
        ok = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return (
            PostResult(ok=True) if ok else PostResult(ok=False, error="HTTP 500: boom")
        )


class Captioner:
    def __init__(self, text: str = "Hook line\n#a1 #b2 #c3"):
        self.text = text
        self.calls = 0

    def __call__(self, video, key, model):
        self.calls += 1
        return self.text


def http_client(shorts_status: int | None = None):
    """Thumbnails: maxres exists. /shorts/ID: given status (or a /watch redirect)."""

    def handler(request):
        if "/shorts/" in request.url.path:
            if shorts_status is None:
                return httpx.Response(
                    303, headers={"location": "https://www.youtube.com/watch?v=x"}
                )
            return httpx.Response(shorts_status)
        return httpx.Response(200)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def store(tmp_path):
    return JsonStore(tmp_path / "posted.json")


def run(
    video, store, settings=None, discord=None, telegram=None, caption=None, http=None
):
    return process_video(
        video,
        settings or make_settings(),
        store,
        http or http_client(),
        caption_fn=caption or Captioner(),
        discord_fn=discord or Sender(True),
        telegram_fn=telegram or Sender(True),
    )


# -- new video ------------------------------------------------------------------


def test_new_video_posts_to_both_and_saves(store):
    d, t, cap = Sender(True), Sender(True), Captioner()
    out = run(make_video(), store, discord=d, telegram=t, caption=cap)
    assert out.status == "posted"
    assert out.posted == ["discord", "telegram"]
    rec = store.get("vid1")
    assert rec["discord"] is True and rec["telegram"] is True
    assert rec["title"] == "Midnight Signal"
    assert rec["kind"] == "video"
    assert rec["caption"] == "Hook line\n#a1 #b2 #c3"
    assert store.get_meta("last_post_at")
    assert cap.calls == 1
    # senders got the caption, maxres thumbnail and kind
    _, video, caption, thumb, kind, _ = d.calls[0]
    assert caption == "Hook line\n#a1 #b2 #c3"
    assert thumb.endswith("maxresdefault.jpg")
    assert kind == "video"
    assert t.calls[0][:2] == ("123:tok", "-100123")


# -- already done ---------------------------------------------------------------


def test_already_done_posts_nothing(store):
    run(make_video(), store)
    d, t, cap = Sender(True), Sender(True), Captioner()
    out = run(make_video(), store, discord=d, telegram=t, caption=cap)
    assert out.status == "already_done"
    assert d.calls == [] and t.calls == [] and cap.calls == 0


def test_title_edit_does_not_repost(store):
    run(make_video(), store)
    d = Sender(True)
    out = run(make_video(title="Midnight Signal (Director's Cut)"), store, discord=d)
    assert out.status == "already_done" and d.calls == []


# -- one platform failed, then retried ------------------------------------------


def test_failed_platform_is_retried_without_reposting_the_other(store):
    out1 = run(make_video(), store, discord=Sender(True), telegram=Sender(False))
    assert out1.status == "partial"
    assert out1.failed == {"telegram": "HTTP 500: boom"}
    rec = store.get("vid1")
    assert rec["discord"] is True and rec["telegram"] is False
    assert rec["telegram_error"] == "HTTP 500: boom"

    d, t, cap = Sender(True), Sender(True), Captioner("different caption")
    out2 = run(make_video(), store, discord=d, telegram=t, caption=cap)
    assert out2.status == "posted"
    assert d.calls == []  # Discord not posted again
    assert len(t.calls) == 1
    assert t.calls[0][3] == "Hook line\n#a1 #b2 #c3"  # same caption as the first round
    assert cap.calls == 0
    assert store.get("vid1")["telegram_error"] is None


def test_both_platforms_fail(store):
    out = run(make_video(), store, discord=Sender(False), telegram=Sender(False))
    assert out.status == "failed"
    assert set(out.failed) == {"discord", "telegram"}
    assert store.get_meta("last_post_at") is None
    assert not store.is_done("vid1")


# -- caption fallback -----------------------------------------------------------


def test_caption_fallback_still_posts(store):
    d, t = Sender(True), Sender(True)
    out = run(make_video(), store, discord=d, telegram=t, caption=Captioner(""))
    assert out.status == "posted"
    assert d.calls[0][2] == ""
    assert store.get("vid1")["caption"] == ""


def test_no_api_key_passes_none_to_caption(store):
    seen = []
    run(
        make_video(),
        store,
        settings=make_settings(anthropic_api_key=None),
        caption=lambda v, key, model: seen.append((key, model)) or "",
    )
    assert seen == [(None, "claude-haiku-5-5")]


# -- POST_TYPES -----------------------------------------------------------------


def test_both_posts_shorts_without_extra_request(store):
    def handler(request):
        assert "/shorts/" not in request.url.path, "no Short check when POST_TYPES=both"
        return httpx.Response(200)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    d = Sender(True)
    out = run(make_video(kind="short"), store, discord=d, http=http)
    assert out.status == "posted"
    assert d.calls[0][4] == "short"  # label "New Short"


def test_videos_only_skips_shorts(store):
    d = Sender(True)
    out = run(
        make_video(kind="short"),
        store,
        settings=make_settings(post_types="videos"),
        discord=d,
    )
    assert out.status == "skipped"
    assert d.calls == []
    assert store.get("vid1")["skipped"] == "short"
    assert store.is_done("vid1")


def test_shorts_only_skips_videos(store):
    out = run(
        make_video(kind="video"), store, settings=make_settings(post_types="shorts")
    )
    assert out.status == "skipped"
    assert store.get("vid1")["skipped"] == "video"


def test_shorts_only_posts_shorts(store):
    out = run(
        make_video(kind="short"), store, settings=make_settings(post_types="shorts")
    )
    assert out.status == "posted"


def test_unclear_link_uses_short_check(store):
    video = make_video(kind=None, link="https://www.youtube.com/live/vid1")
    out = run(
        video,
        store,
        settings=make_settings(post_types="videos"),
        http=http_client(shorts_status=200),
    )
    assert out.status == "skipped"
    assert store.get("vid1")["kind"] == "short"


def test_unknown_kind_saves_nothing_and_retries_later(store):
    video = make_video(kind=None, link="https://www.youtube.com/live/vid1")
    settings = make_settings(post_types="videos")
    d = Sender(True)
    out = run(
        video, store, settings=settings, discord=d, http=http_client(shorts_status=500)
    )
    assert out.status == "unknown_kind"
    assert d.calls == []
    assert store.get("vid1")["skipped"] is None
    assert not store.is_done("vid1")
    # next poll: the check works and it's a regular video -> posted
    out2 = run(video, store, settings=settings, http=http_client(shorts_status=None))
    assert out2.status == "posted"


# -- lock -----------------------------------------------------------------------


def test_two_simultaneous_triggers_post_once(store):
    calls = []

    def slow_sender(*args):
        calls.append(args)
        time.sleep(0.05)
        return PostResult(ok=True)

    def trigger():
        run(make_video(), store, discord=slow_sender, telegram=Sender(True))

    threads = [threading.Thread(target=trigger) for _ in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(calls) == 1


# -- age helper -----------------------------------------------------------------


def test_is_recent():
    v = make_video(published=NOW - timedelta(hours=5))
    assert is_recent(v, 24, now=NOW)
    assert not is_recent(make_video(published=NOW - timedelta(hours=25)), 24, now=NOW)


def test_is_recent_counts_first_seen_in_feed():
    old = make_video(published=NOW - timedelta(days=100))
    recent_sighting = (NOW - timedelta(hours=2)).isoformat()
    stale_sighting = (NOW - timedelta(hours=30)).isoformat()
    assert is_recent(old, 24, now=NOW, first_seen_in_feed=recent_sighting)
    assert not is_recent(old, 24, now=NOW, first_seen_in_feed=stale_sighting)
    assert not is_recent(old, 24, now=NOW, first_seen_in_feed=None)
    assert not is_recent(old, 24, now=NOW, first_seen_in_feed="garbage")
    # a recent upload is recent no matter what the sighting says
    assert is_recent(make_video(published=NOW - timedelta(hours=1)), 24, now=NOW, first_seen_in_feed=stale_sighting)


def test_note_feed_bootstrap_then_stamps_new_ids(store):
    from app.pipeline import note_feed

    a, b = make_video(id="aaa"), make_video(id="bbb")
    assert note_feed(store, [a], NOW) == {"aaa": None}
    seen = note_feed(store, [a, b], NOW + timedelta(minutes=5))
    assert seen == {"aaa": None, "bbb": (NOW + timedelta(minutes=5)).isoformat(timespec="seconds")}
    # a video that drops out of the feed is remembered (never looks new again)
    assert note_feed(store, [b], NOW + timedelta(hours=1)) == seen
    assert store.get_meta("feed_first_seen") == seen
