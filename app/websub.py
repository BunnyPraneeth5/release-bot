"""WebSub helpers: topic/callback URLs, signature check, subscribe/renew.

The topic URL is built only here, so subscribing and the GET /websub check
compare the exact same string. It uses YouTube's push form with
``/xml/feeds/`` (not the RSS ``/feeds/`` URL).

Notifications are signed by the hub with our secret (DECISIONS #12):
``X-Hub-Signature: sha1=<hex hmac of the raw body>``. ``verify_signature``
checks it in constant time.

``subscribe`` sends the (re)subscribe request. The hub answers 202 and then
verifies by calling GET /websub, which is where the lease expiry gets saved.
Used by POST /poll to renew (T2.5) and by scripts/subscribe.py (T2.4).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from app.config import Settings

log = logging.getLogger(__name__)

# WebSub allows these; Google's hub sends sha1.
SIGNATURE_ALGORITHMS = {"sha1", "sha256", "sha384", "sha512"}

HUB_URL = "https://pubsubhubbub.appspot.com/subscribe"
TOPIC_URL = "https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"
CALLBACK_PATH = "/websub"
TIMEOUT = 15.0
RENEW_BEFORE = timedelta(hours=48)


def topic_url(channel_id: str) -> str:
    return TOPIC_URL.format(channel_id=channel_id)


def callback_url(public_base_url: str) -> str:
    return public_base_url.rstrip("/") + CALLBACK_PATH


def sign(body: bytes, secret: str, algorithm: str = "sha1") -> str:
    """The X-Hub-Signature value the hub would send (also used by tests)."""
    digest = hmac.new(secret.encode("utf-8"), body, algorithm).hexdigest()
    return f"{algorithm}={digest}"


def verify_signature(body: bytes, header: str | None, secret: str | None) -> bool:
    """True only if ``header`` is a valid HMAC of ``body`` with ``secret``.
    No secret, no header, unknown algorithm or bad hex: False."""
    if not secret or not header or "=" not in header:
        return False
    algorithm, _, received = header.strip().partition("=")
    algorithm = algorithm.lower()
    if algorithm not in SIGNATURE_ALGORITHMS:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), body, getattr(hashlib, algorithm)
    ).hexdigest()
    return hmac.compare_digest(expected, received.strip().lower())


# -- subscribe / renew ----------------------------------------------------------


@dataclass(frozen=True)
class SubscribeResult:
    ok: bool  # hub accepted the request (202/204); verification follows via GET
    status_code: int | None
    detail: str  # short, safe to log: never contains the secret


def subscribe(
    settings: Settings,
    http: httpx.Client,
    *,
    mode: str = "subscribe",
    lease_seconds: int | None = None,
) -> SubscribeResult:
    """Send a subscribe (or unsubscribe) request to Google's hub. Never raises."""
    secret = settings.websub_secret.get_secret_value() if settings.websub_secret else ""
    if not settings.public_base_url or not secret:
        return SubscribeResult(
            False, None, "PUBLIC_BASE_URL and WEBSUB_SECRET are required"
        )
    form = {
        "hub.mode": mode,
        "hub.topic": topic_url(settings.youtube_channel_id or ""),
        "hub.callback": callback_url(settings.public_base_url),
        "hub.verify": "async",
        "hub.secret": secret,
    }
    if lease_seconds:
        form["hub.lease_seconds"] = str(lease_seconds)
    try:
        resp = http.post(HUB_URL, data=form, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        return SubscribeResult(False, None, f"hub request failed: {type(exc).__name__}")
    ok = resp.status_code in (202, 204)
    # The hub's error text is short plain text; trim it and make sure our
    # secret can't come back through it.
    body = resp.text.strip().replace(secret, "[redacted]")[:300]
    detail = f"HTTP {resp.status_code}" + (f": {body}" if body else "")
    return SubscribeResult(ok, resp.status_code, detail)


def needs_renewal(lease_expires_at: str | None, now: datetime) -> bool:
    """True if there's no known lease or it ends within RENEW_BEFORE."""
    if not lease_expires_at:
        return True
    try:
        expires = datetime.fromisoformat(lease_expires_at)
    except ValueError:
        return True
    return expires - now <= RENEW_BEFORE
