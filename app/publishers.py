"""Discord and Telegram senders.

Rules (ARCHITECTURE.md, Publishers):
- Return a PostResult and never raise to the caller.
- Discord: one embed, no pings (`allowed_mentions: {"parse": []}`), no empty
  description, on 429 wait `retry_after` and retry once.
- Telegram: sendPhoto, plain text (no parse_mode), caption max 1024 chars.
  If Telegram can't fetch the thumbnail, fall back to sendMessage so a bad
  image never blocks the post.
- Secrets never reach logs or error strings: the Telegram token is part of the
  URL, so httpx's own request logging is turned down to WARNING and every
  error text is redacted before it leaves this module.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from app.youtube import Video

log = logging.getLogger(__name__)

# httpx logs every request URL at INFO, and the Telegram token is in the URL.
# The anthropic 2.x SDK ships its own copy (httpx2 / httpcore2), so quiet those
# too: nothing secret goes through them today, but request URLs never get
# logged at INFO (seen live on 2026-12-03).
QUIET_LOGGERS = ("httpx", "httpcore", "httpx2", "httpcore2")
for _name in QUIET_LOGGERS:
    logging.getLogger(_name).setLevel(logging.WARNING)

TIMEOUT = 15.0
MAX_RETRY_WAIT = (
    10.0  # seconds; longer waits are treated as a failure (retried on next poll)
)
TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
TELEGRAM_CAPTION_MAX = 1024
TELEGRAM_TEXT_MAX = 4096
DISCORD_TITLE_MAX = 256
DISCORD_DESCRIPTION_MAX = 4096

LABELS = {"video": "New video", "short": "New Short"}

_sleep = time.sleep  # patched in tests


@dataclass(frozen=True)
class PostResult:
    ok: bool
    error: str | None = None


def label_for(kind: str | None) -> str:
    return LABELS.get(kind or "", "New upload")


def redact(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _retry_after(resp: httpx.Response) -> float | None:
    """Seconds to wait from a 429 (Discord: body retry_after; Telegram:
    parameters.retry_after; else the Retry-After header)."""
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if isinstance(body, dict):
        for value in (
            body.get("retry_after"),
            (body.get("parameters") or {}).get("retry_after"),
        ):
            if isinstance(value, (int, float)):
                return float(value)
    header = resp.headers.get("retry-after")
    try:
        return float(header) if header else None
    except ValueError:
        return None


def _post_with_one_retry(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    resp = client.post(url, timeout=TIMEOUT, **kwargs)
    if resp.status_code == 429:
        wait = _retry_after(resp)
        if wait is not None and wait <= MAX_RETRY_WAIT:
            _sleep(wait)
            resp = client.post(url, timeout=TIMEOUT, **kwargs)
    return resp


# -- Discord --------------------------------------------------------------------


def discord_payload(
    video: Video, caption: str, thumbnail: str, kind: str | None
) -> dict:
    embed: dict = {
        "title": _clip(video.title or "Untitled", DISCORD_TITLE_MAX),
        "url": video.link,
        "image": {"url": thumbnail},
        "timestamp": video.published.isoformat(),
    }
    if caption.strip():
        embed["description"] = _clip(caption.strip(), DISCORD_DESCRIPTION_MAX)
    if video.channel_name:
        embed["author"] = {"name": _clip(video.channel_name, 256)}
    return {
        "content": label_for(kind),
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }


def send_discord(
    webhook_url: str,
    video: Video,
    caption: str,
    thumbnail: str,
    kind: str | None,
    client: httpx.Client,
) -> PostResult:
    secrets = [webhook_url]
    try:
        resp = _post_with_one_retry(
            client, webhook_url, json=discord_payload(video, caption, thumbnail, kind)
        )
        if resp.is_success:
            log.info("posted platform=discord video=%s", video.id)
            return PostResult(ok=True)
        error = f"Discord HTTP {resp.status_code}: {redact(resp.text[:200], secrets)}"
    except Exception as exc:  # never raise to the caller
        error = (
            f"Discord request failed: {type(exc).__name__}: {redact(str(exc), secrets)}"
        )
    log.warning("failed platform=discord video=%s error=%s", video.id, error)
    return PostResult(ok=False, error=error)


# -- Telegram -------------------------------------------------------------------


def telegram_text(video: Video, caption: str, kind: str | None, limit: int) -> str:
    """Label + title, caption, link. Trims the caption first, then the title,
    so the link always survives."""
    link = video.link
    head = f"{label_for(kind)}: {video.title or 'Untitled'}"
    body = caption.strip()

    def build(h: str, b: str) -> str:
        return "\n\n".join(part for part in (h, b, link) if part)

    text = build(head, body)
    if len(text) <= limit:
        return text
    room_for_body = limit - len(build(head, "")) - 2  # the "\n\n" before the body
    if room_for_body > 20:
        return build(head, _clip(body, room_for_body))
    room_for_head = limit - len(link) - 2
    return build(_clip(head, max(room_for_head, 1)), "")[:limit]


def _telegram_error(resp: httpx.Response, secrets: list[str]) -> str:
    try:
        desc = resp.json().get("description", "")
    except ValueError:
        desc = resp.text[:200]
    return f"Telegram HTTP {resp.status_code}: {redact(str(desc), secrets)}"


def _photo_problem(resp: httpx.Response) -> bool:
    if resp.status_code != 400:
        return False
    try:
        desc = str(resp.json().get("description", "")).lower()
    except ValueError:
        return False
    return any(
        word in desc for word in ("photo", "http url", "file identifier", "image")
    )


def send_telegram(
    token: str,
    chat_id: str,
    video: Video,
    caption: str,
    thumbnail: str,
    kind: str | None,
    client: httpx.Client,
) -> PostResult:
    secrets = [token]
    try:
        resp = _post_with_one_retry(
            client,
            TELEGRAM_API.format(token=token, method="sendPhoto"),
            data={
                "chat_id": chat_id,
                "photo": thumbnail,
                "caption": telegram_text(video, caption, kind, TELEGRAM_CAPTION_MAX),
            },
        )
        if resp.is_success and resp.json().get("ok") is True:
            log.info("posted platform=telegram video=%s", video.id)
            return PostResult(ok=True)

        if _photo_problem(resp):
            log.warning(
                "telegram photo rejected for video=%s, sending text only", video.id
            )
            resp = _post_with_one_retry(
                client,
                TELEGRAM_API.format(token=token, method="sendMessage"),
                data={
                    "chat_id": chat_id,
                    "text": telegram_text(video, caption, kind, TELEGRAM_TEXT_MAX),
                },
            )
            if resp.is_success and resp.json().get("ok") is True:
                log.info("posted platform=telegram video=%s (text only)", video.id)
                return PostResult(ok=True)

        error = _telegram_error(resp, secrets)
    except Exception as exc:  # never raise to the caller
        error = f"Telegram request failed: {type(exc).__name__}: {redact(str(exc), secrets)}"
    log.warning("failed platform=telegram video=%s error=%s", video.id, error)
    return PostResult(ok=False, error=error)
