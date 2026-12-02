"""WebSub helpers: topic and callback URLs (T2.2).

The topic URL is built only here, so subscribing (T2.4) and the GET /websub
check compare the exact same string. It uses YouTube's push form with
``/xml/feeds/`` (not the RSS ``/feeds/`` URL).

Notifications are signed by the hub with our secret (DECISIONS #12):
``X-Hub-Signature: sha1=<hex hmac of the raw body>``. ``verify_signature``
checks it in constant time.

Subscribe / renew requests come in T2.4 and T2.5.
"""

from __future__ import annotations

import hashlib
import hmac

# WebSub allows these; Google's hub sends sha1.
SIGNATURE_ALGORITHMS = {"sha1", "sha256", "sha384", "sha512"}

HUB_URL = "https://pubsubhubbub.appspot.com/subscribe"
TOPIC_URL = "https://www.youtube.com/xml/feeds/videos.xml?channel_id={channel_id}"
CALLBACK_PATH = "/websub"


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
