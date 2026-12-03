"""FastAPI app and routes.

Routes: GET/POST /websub (T2.2, T2.3), POST /poll (T2.5), GET /health and GET /
(T2.6).

Run as ONE process (``uvicorn app.main:app``, no ``--workers``): the per-video
lock in pipeline.py lives in memory.

``create_app()`` takes optional settings / store / http client so tests can pass
fakes. Without them, startup loads server-mode settings from env and fails
fast with a clear ConfigError if anything is missing.
"""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import BackgroundTasks, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import Settings, load_settings
from app.pipeline import Outcome, handle_push, process_video, run_poll
from app.store import JsonStore, Store
from app.websub import needs_renewal, subscribe, topic_url, verify_signature
from app.youtube import FeedError

log = logging.getLogger("app.main")

VALID_VERIFY_MODES = {"subscribe", "unsubscribe"}
# A real push is ~1-2 KB. Anything far bigger is not from the hub.
MAX_PUSH_BYTES = 256 * 1024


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

    # -- POST /websub: push notification (T2.3) ---------------------------------

    @app.post("/websub", status_code=204)
    async def websub_notify(request: Request, background: BackgroundTasks) -> Response:
        """Always 204 (the spec wants 2xx even for bodies we reject, so the hub
        doesn't retry them). Only signed pushes get processed, in the
        background, after the response has gone out."""
        c = ctx(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_PUSH_BYTES:
            log.warning("push ignored: body too large (%s bytes)", declared)
            return Response(status_code=204)
        body = await request.body()
        if len(body) > MAX_PUSH_BYTES:
            log.warning("push ignored: body too large (%d bytes)", len(body))
            return Response(status_code=204)

        secret = (
            c.settings.websub_secret.get_secret_value()
            if c.settings.websub_secret
            else None
        )
        header = request.headers.get("x-hub-signature")
        if not verify_signature(body, header, secret):
            log.warning("push ignored: %s signature", "bad" if header else "missing")
            return Response(status_code=204)

        background.add_task(
            handle_push,
            body,
            c.settings,
            c.store,
            c.http,
            process=c.process,
            sleep=c.sleep,
            clock=c.clock,
        )
        return Response(status_code=204)

    # -- POST /poll: backup poll + lease renewal (T2.5) -------------------------

    @app.post("/poll")
    def poll(
        request: Request, authorization: str | None = Header(None)
    ) -> JSONResponse:
        """Sync on purpose: FastAPI runs it in a worker thread, and the
        pipeline is blocking code. The caller (ping.yml / curl) waits for it."""
        c = ctx(request)
        expected = (
            c.settings.poll_token.get_secret_value() if c.settings.poll_token else ""
        )
        scheme, _, token = (authorization or "").partition(" ")
        if not (
            expected
            and scheme.lower() == "bearer"
            and hmac.compare_digest(token.strip().encode(), expected.encode())
        ):
            log.warning(
                "poll rejected: %s token", "bad" if authorization else "missing"
            )
            return JSONResponse(
                {"ok": False, "error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        now = c.clock()
        error: str | None = None
        outcomes: list[Outcome] = []
        try:
            outcomes = run_poll(c.settings, c.store, c.http, now=now, process=c.process)
        except FeedError as exc:
            error = str(exc)
            log.error("poll failed: %s", exc)

        # Renew even when the feed failed: the two don't depend on each other.
        lease_expires_at = c.store.get_meta("lease_expires_at")
        renewal: dict[str, object] | None = None
        if needs_renewal(lease_expires_at, now):
            result = subscribe(c.settings, c.http)
            renewal = {"ok": result.ok, "detail": result.detail}
            log.log(
                logging.INFO if result.ok else logging.WARNING,
                "lease renewal requested (expires=%s): %s",
                lease_expires_at,
                result.detail,
            )

        if not outcomes and error is None:
            log.info("poll: nothing new")
        return JSONResponse(
            {
                "ok": error is None,
                "error": error,
                "processed": [
                    {
                        "video_id": o.video_id,
                        "status": o.status,
                        "posted": o.posted,
                        "failed": sorted(o.failed),  # platform names only
                    }
                    for o in outcomes
                ],
                "lease_expires_at": lease_expires_at,
                "lease_renewal": renewal,
            },
            status_code=200 if error is None else 502,
        )

    # -- GET /health and GET / (T2.6) -------------------------------------------

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/")
    def status(request: Request) -> dict[str, object]:
        """Public status page: no secrets, no error text, no URLs with tokens."""
        c = ctx(request)
        return {
            "channel": c.settings.youtube_channel_id,
            "post_types": c.settings.post_types,
            "lease_expires_at": c.store.get_meta("lease_expires_at"),
            "last_push_at": c.store.get_meta("last_push_at"),
            "last_poll_at": c.store.get_meta("last_poll_at"),
            "last_post_at": c.store.get_meta("last_post_at"),
            "recent_posts": recent_posts(c.store),
        }

    return app


RECENT_POSTS = 5
_PUBLIC_FIELDS = ("title", "published", "kind", "discord", "telegram", "first_seen")


def recent_posts(store: Store, limit: int = RECENT_POSTS) -> list[dict[str, object]]:
    """Videos the bot actually posted (at least one platform), newest first.
    Seeded videos were never posted, and skipped ones never will be."""
    rows = []
    for video_id in store.all_ids():
        record = store.get(video_id)
        if not record or record.get("seeded") or record.get("skipped"):
            continue
        if not (record.get("discord") is True or record.get("telegram") is True):
            continue
        rows.append(
            {"video_id": video_id, **{k: record.get(k) for k in _PUBLIC_FIELDS}}
        )
    rows.sort(key=lambda r: str(r.get("first_seen") or ""), reverse=True)
    return rows[:limit]


def _parse_lease(value: str | None) -> int | None:
    try:
        lease = int(value) if value is not None else None
    except ValueError:
        return None
    return lease if lease and lease > 0 else None


app = create_app()
