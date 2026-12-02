"""Tests for GET /websub hub verification (T2.2)."""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.store import JsonStore
from app.websub import callback_url, topic_url

CHANNEL = "UCtestchannel00000000000"
TOPIC = f"https://www.youtube.com/xml/feeds/videos.xml?channel_id={CHANNEL}"
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        youtube_channel_id=CHANNEL,
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        public_base_url="https://bot.example",
        websub_secret="s3cret",
        poll_token="pt",
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def store(tmp_path):
    return JsonStore(tmp_path / "posted.json")


@pytest.fixture
def client(store):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    app = create_app(make_settings(), store, http, clock=lambda: NOW)
    with TestClient(app) as c:
        yield c


def verify(client, **params):
    full = {
        "hub.mode": "subscribe",
        "hub.topic": TOPIC,
        "hub.challenge": "abc123",
        "hub.lease_seconds": "432000",
    }
    full.update({f"hub.{k}": v for k, v in params.items()})
    full = {k: v for k, v in full.items() if v is not None}
    return client.get("/websub", params=full)


def test_topic_url_is_xml_feeds_form():
    assert topic_url(CHANNEL) == TOPIC
    assert callback_url("https://bot.example/") == "https://bot.example/websub"


def test_match_echoes_challenge_and_saves_lease(client, store):
    r = verify(client)
    assert r.status_code == 200
    assert r.text == "abc123"
    assert r.headers["content-type"].startswith("text/plain")
    assert store.get_meta("lease_expires_at") == "2026-12-08T20:00:00+00:00"  # +5 days


def test_topic_mismatch_404(client, store):
    r = verify(
        client,
        topic="https://www.youtube.com/xml/feeds/videos.xml?channel_id=UCother00000000000000000",
    )
    assert r.status_code == 404
    assert "abc123" not in r.text
    assert store.get_meta("lease_expires_at") is None


@pytest.mark.parametrize(
    "topic",
    [
        # RSS form (no /xml/) is a different topic: exact match only.
        f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL}",
        TOPIC + "&x=1",
        TOPIC.upper(),
        None,
    ],
)
def test_topic_must_match_exactly(client, topic):
    assert verify(client, topic=topic).status_code == 404


@pytest.mark.parametrize("mode", ["bogus", "", None])
def test_invalid_mode_404(client, mode):
    assert verify(client, mode=mode).status_code == 404


def test_missing_challenge_404(client):
    assert verify(client, challenge=None).status_code == 404


def test_unsubscribe_echoes_and_clears_lease(client, store):
    verify(client)
    r = verify(client, mode="unsubscribe", lease_seconds=None)
    assert r.status_code == 200 and r.text == "abc123"
    assert store.get_meta("lease_expires_at") is None


@pytest.mark.parametrize("lease", [None, "abc", "0", "-5"])
def test_subscribe_without_valid_lease_still_verifies(client, store, lease):
    r = verify(client, lease_seconds=lease)
    assert r.status_code == 200 and r.text == "abc123"
    assert store.get_meta("lease_expires_at") is None


def test_denied_returns_200_without_echo(client, store):
    r = client.get(
        "/websub",
        params={"hub.mode": "denied", "hub.topic": TOPIC, "hub.reason": "nope"},
    )
    assert r.status_code == 200
    assert r.text == ""
    assert store.get_meta("lease_expires_at") is None


def test_app_module_imports_without_env():
    # uvicorn imports app.main:app; settings load only at startup.
    from app import main

    assert main.app is not None
