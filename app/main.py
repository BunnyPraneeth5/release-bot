"""FastAPI app and routes.

Done: GET /websub (T2.2).
Not implemented yet: POST /websub (T2.3), POST /poll (T2.5), GET /health and
GET / (T2.6).

Run as ONE process (``uvicorn app.main:app``, no ``--workers``): the per-video
lock in pipeline.py lives in memory.

``create_app()`` takes optional settings / store / http client so tests can pass
fakes. Without them, startup loads server-mode settings from env and fails
fast with a clear ConfigError if anything is missing.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import PlainTextResponse

from app.config import Settings, load_settings
from app.pipeline import Outcome, process_video
from app.store import JsonStore, Store
from app.websub import topic_url

log = logging.getLogger("app.main")

VALID_VERIFY_MODES = {"subscribe", "unsubscribe"}


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class AppContext:
    settings: Settings
    store: Store
    http: httpx.Client
    process: Callable[..., Outcome]
    sleep: Callable[[float], None]
    clock: Callable[[], datetime]


def _make_store(settings: Settings) -> Store:
    if settings.store_backend != "json":
        raise RuntimeError(
            "STORE_BACKEND=supabase is not implemented yet (T4.1); use json"
        )
    return JsonStore()


def create_app(
    settings: Settings | None = None,
    store: Store | None = None,
    http: httpx.Client | None = None,
    *,
    process: Callable[..., Outcome] = process_video,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = _utcnow,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        s = settings or load_settings("server")
        st = store or _make_store(s)
        own_http = http is None
        h = http or httpx.Client()
        app.state.ctx = AppContext(s, st, h, process, sleep, clock)
        log.info("started channel=%s", s.youtube_channel_id)
        try:
            yield
        finally:
            if own_http:
                h.close()

    app = FastAPI(title="Release Bot", lifespan=lifespan)

    def ctx(request: Request) -> AppContext:
        return request.app.state.ctx

    # -- GET /websub: hub verification (T2.2) -----------------------------------

    @app.get("/websub")
    def websub_verify(
        request: Request,
        mode: str | None = Query(None, alias="hub.mode"),
        topic: str | None = Query(None, alias="hub.topic"),
        challenge: str | None = Query(None, alias="hub.challenge"),
        lease_seconds: str | None = Query(None, alias="hub.lease_seconds"),
        reason: str | None = Query(None, alias="hub.reason"),
    ) -> Response:
        c = ctx(request)
        expected = topic_url(c.settings.youtube_channel_id or "")
        if topic != expected:
            log.warning("websub verify rejected: topic mismatch mode=%s", mode)
            return Response(status_code=404)

        if mode == "denied":
            # The hub refused our subscription (spec section 5.2). Nothing to echo.
            log.warning("websub subscription denied reason=%s", (reason or "")[:200])
            return Response(status_code=200)

        if mode not in VALID_VERIFY_MODES or not challenge:
            log.warning(
                "websub verify rejected: mode=%s challenge=%s", mode, bool(challenge)
            )
            return Response(status_code=404)

        if mode == "subscribe":
            lease = _parse_lease(lease_seconds)
            if lease is not None:
                expires = c.clock() + timedelta(seconds=lease)
                c.store.set_meta(
                    "lease_expires_at", expires.isoformat(timespec="seconds")
                )
                log.info(
                    "websub subscribed lease_seconds=%s expires=%s",
                    lease,
                    expires.isoformat(timespec="seconds"),
                )
            else:
                log.warning("websub subscribed without a valid hub.lease_seconds")
        else:
            c.store.set_meta("lease_expires_at", None)
            log.info("websub unsubscribed")

        return PlainTextResponse(challenge, status_code=200)

    return app


def _parse_lease(value: str | None) -> int | None:
    try:
        lease = int(value) if value is not None else None
    except ValueError:
        return None
    return lease if lease and lease > 0 else None


app = create_app()
