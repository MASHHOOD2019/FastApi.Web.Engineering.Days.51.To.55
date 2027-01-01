"""Thin FastAPI adapter over webhook_receiver.WebhookReceiver.

FastAPI is imported lazily inside create_app() so the pure-Python core and
its tests run anywhere, including environments without FastAPI installed.
The adapter's only jobs are: read the raw body bytes before any JSON
parsing, pull the two headers, map the core decision to an HTTP status,
and acknowledge fast. Real deployments enqueue accepted events for async
processing instead of doing the work inline.

Run (with fastapi and uvicorn installed):
    WEBHOOK_SECRET_CURRENT=... uvicorn app:app --port 8000
"""

from __future__ import annotations

import os
from typing import Optional

from webhook_receiver import Decision, Secret, WebhookReceiver

_STATUS = {
    Decision.ACCEPTED: 202,        # queued for processing
    Decision.DUPLICATE: 200,       # already processed: ack so sender stops
    Decision.BAD_SIGNATURE: 401,
    Decision.STALE_TIMESTAMP: 401,
    Decision.OVERSIZED: 413,
    Decision.MALFORMED: 400,
}


def receiver_from_env() -> WebhookReceiver:
    current = os.environ.get("WEBHOOK_SECRET_CURRENT", "")
    if len(current) < 16:
        raise RuntimeError("WEBHOOK_SECRET_CURRENT must be set (16+ chars)")
    secrets = [Secret(current.encode("utf-8"))]
    previous = os.environ.get("WEBHOOK_SECRET_PREVIOUS", "")
    if previous:
        expiry = os.environ.get("WEBHOOK_SECRET_PREVIOUS_EXPIRES_AT", "")
        secrets.append(
            Secret(
                previous.encode("utf-8"),
                expires_at=float(expiry) if expiry else None,
            )
        )
    return WebhookReceiver(secrets=secrets)


def create_app(receiver: Optional[WebhookReceiver] = None):
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse
    except ImportError as exc:  # keep the core usable without FastAPI
        raise RuntimeError(
            "fastapi is not installed; the core in webhook_receiver.py "
            "works without it"
        ) from exc

    active_receiver = receiver if receiver is not None else receiver_from_env()
    app = FastAPI(title="Signed webhook receiver")

    @app.post("/webhooks/job-events")
    async def job_events(request: Request):
        raw_body = await request.body()  # exact bytes, before JSON parsing
        result = active_receiver.receive(
            raw_body,
            request.headers.get("x-webhook-timestamp"),
            request.headers.get("x-webhook-signature"),
        )
        return JSONResponse(
            status_code=_STATUS[result.decision],
            content={
                "decision": result.decision.value,
                "reason": result.reason,
                "event_id": result.event_id,
            },
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    return app


try:
    app = create_app()
except RuntimeError:
    app = None  # imported in a test environment without FastAPI/secrets
