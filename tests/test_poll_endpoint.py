"""Tests for POST /poll (T2.5) and the subscribe / renewal helpers.

Real run_poll + process_video with fake caption and senders, temp JsonStore,
MockTransport for RSS and for Google's hub (no network).
"""

from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.pipeline import process_video
from app.publishers import PostResult
from app.store import JsonStore
from app.websub import HUB_URL, needs_renewal, subscribe

FEED = (Path(__file__).resolve().parent / "fixtures" / "feed_sample.xml").read_bytes()
CHANNEL = "UCtestchannel00000000000"
SECRET = "websub-s3cret"
TOKEN = "poll-t0ken"
# Feed: vidAAAAAAAA 2026-12-03 19:00 (recent), shrtBBBBBBB 2026-12-02 10:30,
# songCCCCCCC 2026-11-20 02:30. Max age 24h -> only vidAAAAAAAA is in the window.
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=UTC)
FAR_LEASE = (NOW + timedelta(days=4)).isoformat()


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        youtube_channel_id=CHANNEL,
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        public_base_url="https://bot.example",
        websub_secret=SECRET,
        poll_token=TOKEN,
        max_video_age_hours=24,
    )
    values.update(overrides)
    return Settings(_env_file=None, **values)


class Sender:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls = 0

    def __call__(self, *args):
        self.calls += 1
        return PostResult(ok=self.ok, error=None if self.ok else "boom")


class Env:
    def __init__(self, tmp_path: Path, *, feed: Any = FEED, hub: Any = 202):
        self.store = JsonStore(tmp_path / "posted.json")
        self.discord = Sender()
        self.telegram = Sender()
        self.feed = feed
        self.hub = hub
        self.hub_forms: list[dict[str, str]] = []
        self.settings = make_settings()
        self.http = httpx.Client(transport=httpx.MockTransport(self._handle))
        self.process = partial(
            process_video,
            caption_fn=lambda *a: "a caption",
            discord_fn=self.discord,
            telegram_fn=self.telegram,
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == HUB_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.hub_forms.append(form)
            if isinstance(self.hub, Exception):
                raise self.hub
            return httpx.Response(
                self.hub, text="" if self.hub == 202 else f"bad request {SECRET}"
            )
        if "/feeds/videos.xml" in url:
            if isinstance(self.feed, int):
                return httpx.Response(self.feed)
            return httpx.Response(200, content=self.feed)
        return httpx.Response(404)  # thumbnail HEAD

    def client(self) -> TestClient:
        app = create_app(
            self.settings,
            self.store,
            self.http,
            process=self.process,
            clock=lambda: NOW,
        )
        return TestClient(app)


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.store.set_meta("lease_expires_at", FAR_LEASE)  # no renewal unless a test wants it
    return e


def poll(env: Env, token: str | None = TOKEN, scheme: str = "Bearer"):
    headers = {"Authorization": f"{scheme} {token}"} if token is not None else {}
    with env.client() as c:
        return c.post("/poll", headers=headers)


# -- auth ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "token,scheme",
    [
        (None, "Bearer"),
        ("wrong", "Bearer"),
        ("", "Bearer"),
        (TOKEN, "Basic"),
        (TOKEN + "x", "Bearer"),
    ],
)
def test_auth_fail(env, token, scheme, caplog):
    r = poll(env, token, scheme)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json() == {"ok": False, "error": "unauthorized"}
    assert env.discord.calls == 0
    assert env.store.get_meta("last_poll_at") is None
    assert TOKEN not in caplog.text


def test_bearer_scheme_case_insensitive(env):
    assert poll(env, scheme="bearer").status_code == 200


# -- polling ------------------------------------------------------------------


def test_missed_video_posted(env):
    r = poll(env)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["error"] is None
    assert body["processed"] == [
        {
            "video_id": "vidAAAAAAAA",
            "status": "posted",
            "posted": ["discord", "telegram"],
            "failed": [],
        }
    ]
    assert env.store.is_done("vidAAAAAAAA")
    assert env.store.get_meta("last_poll_at") == NOW.isoformat(timespec="seconds")


def test_nothing_new(env):
    env.store.upsert("vidAAAAAAAA", {"discord": True, "telegram": True})
    r = poll(env)
    assert r.status_code == 200
    assert r.json()["processed"] == []
    assert env.discord.calls == 0 and env.telegram.calls == 0


def test_second_poll_does_not_repost(env):
    poll(env)
    r = poll(env)
    assert r.json()["processed"] == []
    assert env.discord.calls == 1 and env.telegram.calls == 1


def test_half_posted_video_retried(env):
    env.store.upsert(
        "vidAAAAAAAA", {"discord": True, "telegram": False, "caption": "kept"}
    )
    r = poll(env)
    assert r.json()["processed"][0] == {
        "video_id": "vidAAAAAAAA",
        "status": "posted",
        "posted": ["telegram"],
        "failed": [],
    }
    assert env.discord.calls == 0
    assert env.telegram.calls == 1


def test_platform_failure_reported_without_error_text(env):
    env.telegram.ok = False
    r = poll(env)
    item = r.json()["processed"][0]
    assert item["status"] == "partial"
    assert item["failed"] == ["telegram"]
    assert "boom" not in r.text


def test_feed_error_returns_502(tmp_path):
    env = Env(tmp_path, feed=503)
    env.store.set_meta("lease_expires_at", FAR_LEASE)
    r = poll(env)
    assert r.status_code == 502
    body = r.json()
    assert body["ok"] is False and "503" in body["error"]
    assert body["processed"] == []


# -- lease renewal ------------------------------------------------------------


def test_no_renewal_when_lease_far_away(env):
    r = poll(env)
    assert r.json()["lease_renewal"] is None
    assert r.json()["lease_expires_at"] == FAR_LEASE
    assert env.hub_forms == []


@pytest.mark.parametrize(
    "lease",
    [
        None,
        (NOW + timedelta(hours=47)).isoformat(),
        (NOW - timedelta(hours=1)).isoformat(),
        "garbage",
    ],
)
def test_renews_when_missing_expiring_or_expired(env, lease):
    env.store.set_meta("lease_expires_at", lease)
    r = poll(env)
    assert r.status_code == 200
    assert r.json()["lease_renewal"] == {"ok": True, "detail": "HTTP 202"}
    assert env.hub_forms == [
        {
            "hub.mode": "subscribe",
            "hub.topic": f"https://www.youtube.com/xml/feeds/videos.xml?channel_id={CHANNEL}",
            "hub.callback": "https://bot.example/websub",
            "hub.verify": "async",
            "hub.secret": SECRET,
        }
    ]


def test_renewal_failure_does_not_fail_poll(tmp_path, caplog):
    env = Env(tmp_path, hub=400)
    r = poll(env)
    assert r.status_code == 200
    renewal = r.json()["lease_renewal"]
    assert renewal["ok"] is False and renewal["detail"].startswith("HTTP 400")
    assert SECRET not in r.text
    assert SECRET not in caplog.text
    assert env.store.is_done("vidAAAAAAAA")  # poll still did its job


def test_renewal_tried_even_if_feed_fails(tmp_path):
    env = Env(tmp_path, feed=500)
    r = poll(env)
    assert r.status_code == 502
    assert r.json()["lease_renewal"]["ok"] is True
    assert len(env.hub_forms) == 1


# -- helpers ------------------------------------------------------------------


def test_needs_renewal_boundary():
    assert needs_renewal((NOW + timedelta(hours=48)).isoformat(), NOW)
    assert not needs_renewal((NOW + timedelta(hours=48, seconds=1)).isoformat(), NOW)


def test_subscribe_network_error(tmp_path):
    env = Env(tmp_path, hub=httpx.ConnectTimeout("slow"))
    result = subscribe(env.settings, env.http)
    assert result.ok is False and result.status_code is None
    assert "ConnectTimeout" in result.detail


def test_subscribe_requires_base_url_and_secret(tmp_path):
    env = Env(tmp_path)
    result = subscribe(make_settings(public_base_url=None), env.http)
    assert result.ok is False and "PUBLIC_BASE_URL" in result.detail
    assert env.hub_forms == []


def test_subscribe_lease_seconds_and_unsubscribe(tmp_path):
    env = Env(tmp_path)
    subscribe(env.settings, env.http, mode="unsubscribe", lease_seconds=3600)
    assert env.hub_forms[0]["hub.mode"] == "unsubscribe"
    assert env.hub_forms[0]["hub.lease_seconds"] == "3600"
