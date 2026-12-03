"""Tests for app.publishers. No network: httpx.MockTransport with fake secrets."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from app import publishers
from app.publishers import (
    discord_payload,
    label_for,
    send_discord,
    send_telegram,
    telegram_text,
)
from app.youtube import Video

WEBHOOK = "https://discord.com/api/webhooks/111/fake-webhook-secret"
TOKEN = "123456:fake-telegram-secret"
CHAT = "-1001234567890"
THUMB = "https://i.ytimg.com/vi/vid1/maxresdefault.jpg"


def make_video(**overrides):
    fields: dict[str, Any] = dict(
        id="vid1",
        title="Midnight Signal | AI Short Film",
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


def client_for(*responses, seen=None):
    """Return responses in order; record each request in `seen`."""
    queue = list(responses)

    def handler(request):
        if seen is not None:
            seen.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.Client(transport=httpx.MockTransport(handler))


def form(request):
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr(publishers, "_sleep", waits.append)
    return waits


# -- labels ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, label",
    [
        ("video", "New video"),
        ("short", "New Short"),
        (None, "New upload"),
        ("other", "New upload"),
    ],
)
def test_label_for(kind, label):
    assert label_for(kind) == label


# -- Discord payload ------------------------------------------------------------


def test_discord_payload_shape():
    p = discord_payload(make_video(), "Hook line #ai", THUMB, "video")
    assert p["content"] == "New video"
    assert p["allowed_mentions"] == {"parse": []}
    (embed,) = p["embeds"]
    assert embed["title"] == "Midnight Signal | AI Short Film"
    assert embed["url"] == "https://www.youtube.com/watch?v=vid1"
    assert embed["description"] == "Hook line #ai"
    assert embed["image"] == {"url": THUMB}
    assert embed["author"] == {"name": "Zone Studios Test"}
    assert embed["timestamp"] == "2026-12-03T19:00:00+00:00"


def test_discord_payload_omits_empty_caption():
    p = discord_payload(make_video(), "   ", THUMB, "short")
    assert "description" not in p["embeds"][0]
    assert p["content"] == "New Short"


def test_discord_payload_clips_long_title():
    p = discord_payload(make_video(title="x" * 400), "", THUMB, "video")
    assert len(p["embeds"][0]["title"]) == 256


# -- send_discord ---------------------------------------------------------------


def test_send_discord_success():
    seen = []
    result = send_discord(
        WEBHOOK,
        make_video(),
        "cap",
        THUMB,
        "video",
        client_for(httpx.Response(204), seen=seen),
    )
    assert result.ok and result.error is None
    assert str(seen[0].url) == WEBHOOK
    assert json.loads(seen[0].content)["allowed_mentions"] == {"parse": []}


def test_send_discord_429_waits_and_retries_once(no_sleep):
    client = client_for(
        httpx.Response(429, json={"retry_after": 1.5}), httpx.Response(204)
    )
    assert send_discord(WEBHOOK, make_video(), "", THUMB, "video", client).ok
    assert no_sleep == [1.5]


def test_send_discord_429_twice_fails_without_third_try(no_sleep):
    seen = []
    client = client_for(
        httpx.Response(429, json={"retry_after": 1}),
        httpx.Response(429, json={"retry_after": 1}),
        seen=seen,
    )
    result = send_discord(WEBHOOK, make_video(), "", THUMB, "video", client)
    assert not result.ok and "429" in (result.error or "")
    assert len(seen) == 2


def test_send_discord_long_retry_after_is_not_waited(no_sleep):
    client = client_for(httpx.Response(429, json={"retry_after": 600}))
    assert not send_discord(WEBHOOK, make_video(), "", THUMB, "video", client).ok
    assert no_sleep == []


def test_send_discord_server_error_returns_failure():
    result = send_discord(
        WEBHOOK,
        make_video(),
        "",
        THUMB,
        "video",
        client_for(httpx.Response(500, text="boom")),
    )
    assert not result.ok
    assert "500" in result.error


def test_send_discord_network_error_never_raises_or_leaks(caplog):
    caplog.set_level(logging.DEBUG)
    err = httpx.ConnectError(f"cannot reach {WEBHOOK}")
    result = send_discord(WEBHOOK, make_video(), "", THUMB, "video", client_for(err))
    assert not result.ok
    assert "fake-webhook-secret" not in result.error
    assert "fake-webhook-secret" not in caplog.text


# -- Telegram text --------------------------------------------------------------


def test_telegram_text_layout():
    text = telegram_text(make_video(), "Hook #ai", "video", 1024)
    assert (
        text
        == "New video: Midnight Signal | AI Short Film\n\nHook #ai\n\nhttps://www.youtube.com/watch?v=vid1"
    )


def test_telegram_text_without_caption():
    text = telegram_text(make_video(), "", "short", 1024)
    assert (
        text
        == "New Short: Midnight Signal | AI Short Film\n\nhttps://www.youtube.com/watch?v=vid1"
    )


def test_telegram_text_trims_caption_but_keeps_link():
    text = telegram_text(make_video(), "y" * 3000, "video", 1024)
    assert len(text) <= 1024
    assert text.endswith("https://www.youtube.com/watch?v=vid1")
    assert text.startswith("New video: Midnight Signal")


def test_telegram_text_huge_title_still_fits_and_keeps_link():
    text = telegram_text(make_video(title="t" * 2000), "cap", "video", 1024)
    assert len(text) <= 1024
    assert text.endswith("https://www.youtube.com/watch?v=vid1")


# -- send_telegram --------------------------------------------------------------


def test_send_telegram_success_uses_send_photo_plain_text():
    seen = []
    client = client_for(httpx.Response(200, json={"ok": True, "result": {}}), seen=seen)
    result = send_telegram(TOKEN, CHAT, make_video(), "Hook", THUMB, "video", client)
    assert result.ok
    req = seen[0]
    assert str(req.url) == f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
    body = form(req)
    assert body["chat_id"] == CHAT
    assert body["photo"] == THUMB
    assert body["caption"].startswith("New video: ")
    assert "parse_mode" not in body


def test_send_telegram_caption_is_at_most_1024():
    seen = []
    client = client_for(httpx.Response(200, json={"ok": True}), seen=seen)
    send_telegram(TOKEN, CHAT, make_video(), "z" * 5000, THUMB, "video", client)
    assert len(form(seen[0])["caption"]) <= 1024


def test_send_telegram_bad_photo_falls_back_to_send_message():
    seen = []
    client = client_for(
        httpx.Response(
            400,
            json={
                "ok": False,
                "description": "Bad Request: wrong file identifier/HTTP URL specified",
            },
        ),
        httpx.Response(200, json={"ok": True}),
        seen=seen,
    )
    assert send_telegram(TOKEN, CHAT, make_video(), "Hook", THUMB, "video", client).ok
    assert str(seen[1].url).endswith("/sendMessage")
    assert form(seen[1])["text"].endswith("https://www.youtube.com/watch?v=vid1")


def test_send_telegram_403_reports_description_without_token(caplog):
    caplog.set_level(logging.DEBUG)
    client = client_for(
        httpx.Response(
            403,
            json={
                "ok": False,
                "description": "Forbidden: bot is not a member of the channel chat",
            },
        )
    )
    result = send_telegram(TOKEN, CHAT, make_video(), "", THUMB, "video", client)
    assert not result.ok
    assert "not a member" in result.error
    assert "fake-telegram-secret" not in result.error
    assert "fake-telegram-secret" not in caplog.text


def test_send_telegram_network_error_never_raises_or_leaks_token(caplog):
    caplog.set_level(logging.DEBUG)
    err = httpx.ConnectError(
        f"failed for https://api.telegram.org/bot{TOKEN}/sendPhoto"
    )
    result = send_telegram(
        TOKEN, CHAT, make_video(), "", THUMB, "video", client_for(err)
    )
    assert not result.ok
    assert "fake-telegram-secret" not in result.error
    assert "fake-telegram-secret" not in caplog.text


def test_send_telegram_429_uses_parameters_retry_after(no_sleep):
    client = client_for(
        httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 3}}),
        httpx.Response(200, json={"ok": True}),
    )
    assert send_telegram(TOKEN, CHAT, make_video(), "", THUMB, "video", client).ok
    assert no_sleep == [3.0]


def test_send_telegram_ok_false_is_failure():
    client = client_for(httpx.Response(200, json={"ok": False, "description": "weird"}))
    assert not send_telegram(TOKEN, CHAT, make_video(), "", THUMB, "video", client).ok


@pytest.mark.parametrize("name", ["httpx", "httpcore", "httpx2", "httpcore2"])
def test_http_request_logging_is_quiet(name):
    # httpx2/httpcore2: the anthropic 2.x SDK's own HTTP stack (seen logging at INFO live)
    assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
