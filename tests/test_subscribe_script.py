"""Tests for scripts/subscribe.py (T2.4). Server and hub faked with MockTransport."""

import importlib.util
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import ConfigError, Settings
from app.websub import HUB_URL

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "subscribe_script", ROOT / "scripts" / "subscribe.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

BASE = "https://bot.example"
SECRET = "websub-s3cret"


def make_settings() -> Settings:
    return Settings(
        _env_file=None,
        youtube_channel_id="UCtestchannel00000000000",
        discord_webhook_url="https://discord.example/hook",
        telegram_bot_token="123:tok",
        telegram_chat_id="-100123",
        public_base_url=BASE,
        websub_secret=SECRET,
        poll_token="pt",
    )


class Fake:
    """``leases``: lease_expires_at values the status page returns, in order (last repeats)."""

    def __init__(
        self, *, health: Any = 200, hub: int = 202, leases: list[Any] | None = None
    ):
        self.health = health
        self.hub = hub
        self.leases = list(leases if leases is not None else [None])
        self.hub_calls = 0
        self.lines: list[str] = []
        self.sleeps: list[float] = []
        self.http = httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == HUB_URL:
            self.hub_calls += 1
            return httpx.Response(self.hub, text="" if self.hub == 202 else "nope")
        if url == BASE + "/health":
            if isinstance(self.health, Exception):
                raise self.health
            return httpx.Response(self.health, json={"status": "ok"})
        if url == BASE + "/":
            lease = self.leases.pop(0) if len(self.leases) > 1 else self.leases[0]
            return httpx.Response(200, json={"lease_expires_at": lease})
        return httpx.Response(404)

    def run(self, *argv: str) -> int:
        return script.run(
            list(argv),
            settings=make_settings(),
            http=self.http,
            sleep=self.sleeps.append,
            out=self.lines.append,
        )

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def test_subscribe_verified():
    # status page: before -> None, then hub verifies on the 2nd check
    fake = Fake(leases=[None, None, "2026-12-08T20:00:00+00:00"])
    assert fake.run() == 0
    assert fake.hub_calls == 1
    assert "Verified. Lease expires at 2026-12-08T20:00:00+00:00" in fake.text
    assert "Callback: https://bot.example/websub" in fake.text
    assert "/xml/feeds/videos.xml" in fake.text
    assert SECRET not in fake.text


def test_renewal_needs_a_new_lease_value():
    old = "2026-12-05T00:00:00+00:00"
    fake = Fake(leases=[old, old, old, "2026-12-10T00:00:00+00:00"])
    assert fake.run() == 0
    assert len(fake.sleeps) == 3


def test_not_verified_in_time_exits_2():
    fake = Fake(leases=[None])
    assert fake.run() == 2
    assert len(fake.sleeps) == script.WAIT_STEPS
    assert "Not verified yet" in fake.text


@pytest.mark.parametrize("health", [502, httpx.ConnectError("refused")])
def test_server_unreachable_stops_before_hub(health):
    fake = Fake(health=health)
    assert fake.run() == 1
    assert fake.hub_calls == 0
    assert "Server not reachable" in fake.text
    assert "ngrok http 8000" in fake.text


def test_hub_refuses():
    fake = Fake(hub=400)
    assert fake.run() == 1
    assert "Hub response: HTTP 400" in fake.text
    assert fake.sleeps == []


def test_no_wait():
    fake = Fake()
    assert fake.run("--no-wait") == 0
    assert fake.hub_calls == 1 and fake.sleeps == []


def test_unsubscribe_verified():
    fake = Fake(leases=["2026-12-08T20:00:00+00:00", None])
    assert fake.run("--unsubscribe") == 0
    assert "Unsubscribed" in fake.text


def test_config_error(monkeypatch):
    def boom(mode):
        raise ConfigError("Missing required env vars for server mode: PUBLIC_BASE_URL.")

    monkeypatch.setattr(script, "load_settings", boom)
    lines: list[str] = []
    assert script.run([], out=lines.append) == 1
    assert "PUBLIC_BASE_URL" in lines[0]
