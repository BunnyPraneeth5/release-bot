"""Tests for run_poll (poll.py) and scripts/seed.py. Sample feed via MockTransport,
real process_video with fake caption/senders, temp JsonStore."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

import poll
from app import pipeline
from app.config import Settings
from app.pipeline import run_poll
from app.publishers import PostResult
from app.store import JsonStore
from app.youtube import FeedError, parse_feed

ROOT = Path(__file__).resolve().parent.parent
FEED = (ROOT / "tests" / "fixtures" / "feed_sample.xml").read_bytes()
# Sample feed: vidAAAAAAAA 2026-12-03 19:00, shrtBBBBBBB 2026-12-02 10:30, songCCCCCCC 2026-11-20 02:30 (UTC)
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)

_spec = importlib.util.spec_from_file_location(
    "seed_script", ROOT / "scripts" / "seed.py"
)
seed_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(seed_script)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        youtube_channel_id="UC" + "x" * 22,
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        max_video_age_hours=48,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


def http_for(feed: bytes = FEED, feed_status: int = 200):
    def handler(request):
        if request.url.path == "/feeds/videos.xml":
            return httpx.Response(feed_status, content=feed)
        return httpx.Response(200)  # thumbnails

    return httpx.Client(transport=httpx.MockTransport(handler))


class Recorder:
    def __init__(self):
        self.posted: list[tuple[str, str]] = []

    def discord(self, url, video, *rest):
        self.posted.append(("discord", video.id))
        return PostResult(ok=True)

    def telegram(self, token, chat, video, *rest):
        self.posted.append(("telegram", video.id))
        return PostResult(ok=True)


@pytest.fixture
def store(tmp_path):
    return JsonStore(tmp_path / "posted.json")


@pytest.fixture
def rec(monkeypatch):
    r = Recorder()
    real = pipeline.process_video

    def process(video, settings, store, http):
        return real(
            video,
            settings,
            store,
            http,
            caption_fn=lambda v, k, m: "",
            discord_fn=r.discord,
            telegram_fn=r.telegram,
        )

    r.process = process
    return r


def poll_once(store, rec, settings=None, http=None, now=NOW):
    return run_poll(
        settings or make_settings(),
        store,
        http or http_for(),
        now=now,
        process=rec.process,
    )


# -- run_poll -------------------------------------------------------------------


def test_poll_posts_recent_not_done_videos_oldest_first(store, rec):
    outcomes = poll_once(store, rec)
    # song is 13 days old -> too old for a 48h window
    assert [o.video_id for o in outcomes] == ["shrtBBBBBBB", "vidAAAAAAAA"]
    assert rec.posted == [
        ("discord", "shrtBBBBBBB"),
        ("telegram", "shrtBBBBBBB"),
        ("discord", "vidAAAAAAAA"),
        ("telegram", "vidAAAAAAAA"),
    ]
    assert store.get("songCCCCCCC") is None
    assert store.get_meta("last_poll_at") == NOW.isoformat(timespec="seconds")


def test_second_poll_posts_nothing(store, rec):
    poll_once(store, rec)
    rec.posted.clear()
    assert poll_once(store, rec) == []
    assert rec.posted == []


def test_age_window_is_respected(store, rec):
    poll_once(store, rec, settings=make_settings(max_video_age_hours=24))
    assert {vid for _, vid in rec.posted} == {"vidAAAAAAAA"}


def test_half_posted_video_is_retried(store, rec):
    store.upsert("vidAAAAAAAA", {"discord": True, "caption": ""})
    poll_once(store, rec, settings=make_settings(max_video_age_hours=2))
    assert rec.posted == [("telegram", "vidAAAAAAAA")]


def test_feed_error_is_raised_and_nothing_posted(store, rec):
    with pytest.raises(FeedError):
        poll_once(store, rec, http=http_for(feed_status=500))
    assert rec.posted == []


# -- seed -----------------------------------------------------------------------


def test_seed_marks_feed_videos_done(store):
    added = seed_script.seed(store, parse_feed(FEED))
    assert added == 3
    for vid in ("vidAAAAAAAA", "shrtBBBBBBB", "songCCCCCCC"):
        assert store.is_done(vid)
        assert store.get(vid)["seeded"] is True
    assert store.get("shrtBBBBBBB")["kind"] == "short"


def test_after_seed_poll_posts_nothing(store, rec):
    seed_script.seed(store, parse_feed(FEED))
    assert poll_once(store, rec) == []
    assert rec.posted == []


def test_new_upload_after_seed_posts_once(store, rec):
    old = parse_feed(FEED)[1:]  # pretend vidAAAAAAAA wasn't uploaded yet at seed time
    seed_script.seed(store, old)
    poll_once(store, rec)
    assert rec.posted == [("discord", "vidAAAAAAAA"), ("telegram", "vidAAAAAAAA")]
    rec.posted.clear()
    poll_once(store, rec)
    assert rec.posted == []


def test_seed_leaves_existing_records_alone(store):
    store.upsert("vidAAAAAAAA", {"discord": True, "telegram": False})
    added = seed_script.seed(store, parse_feed(FEED))
    assert added == 2
    assert store.get("vidAAAAAAAA")["telegram"] is False


# -- poll.py exit codes ---------------------------------------------------------


def test_poll_main_returns_1_on_config_error(monkeypatch):
    def boom(mode):
        raise poll.ConfigError("Missing required env vars for poller mode: X")

    monkeypatch.setattr(poll, "load_settings", boom)
    assert poll.main() == 1


def test_poll_main_returns_1_on_feed_error(monkeypatch, tmp_path):
    monkeypatch.setattr(poll, "load_settings", lambda mode: make_settings())
    monkeypatch.setattr(poll, "JsonStore", lambda: JsonStore(tmp_path / "p.json"))

    def feed_fail(*a, **k):
        raise FeedError("Feed request failed: HTTP 500")

    monkeypatch.setattr(poll, "run_poll", feed_fail)
    assert poll.main() == 1


def test_poll_main_returns_0_when_a_platform_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(poll, "load_settings", lambda mode: make_settings())
    monkeypatch.setattr(poll, "JsonStore", lambda: JsonStore(tmp_path / "p.json"))
    monkeypatch.setattr(
        poll,
        "run_poll",
        lambda *a, **k: [
            pipeline.Outcome("vid", "partial", ["discord"], {"telegram": "HTTP 500"})
        ],
    )
    assert poll.main() == 0


def test_timedelta_sanity():
    assert NOW - timedelta(hours=48) < datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
