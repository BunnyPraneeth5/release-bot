"""Subscribe this server to YouTube push notifications (WebSub).

    python scripts/subscribe.py              # subscribe (or renew)
    python scripts/subscribe.py --unsubscribe
    python scripts/subscribe.py --no-wait    # don't wait for the hub's check

Run it with the server and ngrok already up. Rerun it if PUBLIC_BASE_URL
changes, or if the lease is close to expiring and /poll isn't being called.

Steps:
1. GET PUBLIC_BASE_URL/health, so a dead server or tunnel is caught before
   asking the hub (the hub's check would just fail later, quietly).
2. POST the subscribe request to Google's hub (202 = accepted).
3. The hub then calls GET /websub on our server to verify; the server saves the
   lease expiry. Wait up to ~60 s for it to show on the status page (GET /).

Exit codes: 0 = done (verified, or accepted with --no-wait), 1 = config,
server or hub problem, 2 = hub accepted but hasn't verified yet.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

from app.config import ConfigError, Settings, load_settings
from app.websub import callback_url, subscribe, topic_url

WAIT_STEPS = 12  # x 5 s = 60 s
WAIT_SECONDS = 5.0
TIMEOUT = 15.0


def _status(base: str, http: httpx.Client) -> dict | None:
    try:
        resp = http.get(base + "/", timeout=TIMEOUT)
        return resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def run(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    http: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    out: Callable[[str], None] = print,
) -> int:
    parser = argparse.ArgumentParser(
        description="Subscribe this server to YouTube push notifications."
    )
    parser.add_argument("--unsubscribe", action="store_true")
    parser.add_argument("--no-wait", action="store_true")
    args = parser.parse_args(argv)
    mode = "unsubscribe" if args.unsubscribe else "subscribe"

    try:
        settings = settings or load_settings("server")
    except ConfigError as exc:
        out(f"Config error: {exc}")
        return 1
    base = settings.public_base_url or ""

    own_http = http is None
    http = http or httpx.Client()
    try:
        out(f"Topic:    {topic_url(settings.youtube_channel_id or '')}")
        out(f"Callback: {callback_url(base)}")

        # 1. Is our server reachable through the public URL?
        try:
            health = http.get(base + "/health", timeout=TIMEOUT)
            healthy = health.status_code == 200
            detail = f"HTTP {health.status_code}"
        except httpx.HTTPError as exc:
            healthy, detail = False, type(exc).__name__
        if not healthy:
            out(
                f"Server not reachable at {base}/health ({detail}). Start it first:\n"
                "  uvicorn app.main:app --port 8000\n"
                "  ngrok http 8000 --url=<your static domain>"
            )
            return 1
        out("Server reachable: /health ok")

        before = (_status(base, http) or {}).get("lease_expires_at")

        # 2. Ask the hub.
        result = subscribe(settings, http, mode=mode)
        out(f"Hub response: {result.detail}")
        if not result.ok:
            out(f"The hub refused the {mode} request.")
            return 1
        if args.no_wait:
            out("Accepted. The hub will verify via GET /websub shortly.")
            return 0

        # 3. Wait for the hub's GET /websub (the server updates the lease).
        out("Accepted. Waiting for the hub to verify (up to 60 s)...")
        for _ in range(WAIT_STEPS):
            sleep(WAIT_SECONDS)
            lease = (_status(base, http) or {}).get("lease_expires_at")
            if mode == "subscribe" and lease and lease != before:
                out(f"Verified. Lease expires at {lease}")
                return 0
            if mode == "unsubscribe" and before and lease is None:
                out("Verified. Unsubscribed.")
                return 0
        out(
            "Not verified yet. Check the server log for 'websub' lines: a "
            "'topic mismatch' or no GET /websub at all means the hub couldn't "
            "verify. Rerun this script to try again."
        )
        return 2
    finally:
        if own_http:
            http.close()


if __name__ == "__main__":
    sys.exit(run())
