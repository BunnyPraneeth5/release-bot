"""Tests for GET /health and GET / (T2.6)."""

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import JsonStore

CHANNEL = "UCtestchannel00000000000"
SECRETS = {
    "discord_webhook_url": "https://discord.com/api/webhooks/1/SECRETHOOK",
    "telegram_bot_token": "123:SECRETTOKEN",
    "websub_secret": "SECRETWEBSUB",
    "poll_token": "SECRETPOLL",
    "anthropic_api_key": "sk-SECRETKEY",
}


def make_settings() -> Settings:
    return Settings(
        _env_file=None,
        youtube_channel_id=CHANNEL,
        telegram_chat_id="-100123",
        public_base_url="https://bot.example",
        **SECRETS,
    )


@pytest.fixture
def store(tmp_path):
    return JsonStore(tmp_path / "posted.json")


@pytest.fixture
def client(store):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with TestClient(create_app(make_settings(), store, http)) as c:
        yield c


def add(store, vid: str, first_seen: str, **fields: Any) -> None:
    store.upsert(
        vid,
        {
            "title": f"Title {vid}",
            "published": first_seen,
            "first_seen": first_seen,
            **fields,
        },
    )


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_status_empty_store(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.json() == {
        "channel": CHANNEL,
        "post_types": "both",
        "lease_expires_at": None,
        "last_push_at": None,
        "last_poll_at": None,
        "last_post_at": None,
        "recent_posts": [],
    }


def test_status_shows_meta(client, store):
    store.set_meta("lease_expires_at", "2026-12-08T20:00:00+00:00")
    store.set_meta("last_push_at", "2026-12-03T19:00:41+00:00")
    store.set_meta("last_poll_at", "2026-12-03T19:07:00+00:00")
    store.set_meta("last_post_at", "2026-12-03T19:00:45+00:00")
    body = client.get("/").json()
    assert body["lease_expires_at"] == "2026-12-08T20:00:00+00:00"
    assert body["last_push_at"] == "2026-12-03T19:00:41+00:00"
    assert body["last_poll_at"] == "2026-12-03T19:07:00+00:00"
    assert body["last_post_at"] == "2026-12-03T19:00:45+00:00"


def test_recent_posts_last_five_newest_first(client, store):
    for i in range(7):
        add(
            store,
            f"vid{i}",
            f"2026-12-0{i + 1}T10:00:00+00:00",
            discord=True,
            telegram=True,
        )
    posts = client.get("/").json()["recent_posts"]
    assert [p["video_id"] for p in posts] == ["vid6", "vid5", "vid4", "vid3", "vid2"]
    assert posts[0] == {
        "video_id": "vid6",
        "title": "Title vid6",
        "published": "2026-12-07T10:00:00+00:00",
        "kind": None,
        "discord": True,
        "telegram": True,
        "first_seen": "2026-12-07T10:00:00+00:00",
    }


def test_recent_posts_excludes_seeded_skipped_and_unposted(client, store):
    add(
        store,
        "seeded1",
        "2026-12-03T10:00:00+00:00",
        discord=True,
        telegram=True,
        seeded=True,
    )
    add(store, "skipped1", "2026-12-03T11:00:00+00:00", skipped="short")
    add(store, "pending1", "2026-12-03T12:00:00+00:00")  # nothing posted yet
    add(store, "half1", "2026-12-03T13:00:00+00:00", discord=True, telegram=False)
    posts = client.get("/").json()["recent_posts"]
    assert [p["video_id"] for p in posts] == ["half1"]
    assert posts[0]["telegram"] is False


def test_status_leaks_no_secrets_or_error_text(client, store):
    add(
        store,
        "vidX",
        "2026-12-03T10:00:00+00:00",
        discord=True,
        telegram=False,
        telegram_error="HTTP 500 from SECRETERRORDETAIL",
        caption="a caption",
    )
    text = client.get("/").text
    for value in SECRETS.values():
        assert value not in text
    assert "SECRET" not in text
    assert "telegram_error" not in text
