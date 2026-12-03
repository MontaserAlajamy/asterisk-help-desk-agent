"""The voice gateway: an AudioSocket server for Asterisk plus a small HTTP API.

  AudioSocket  :9092  Asterisk dials AudioSocket/<gateway>:9092/<uuid> and streams the call here.
  HTTP         :8090  GET /healthz
                      GET /calls/{uuid}           one call: transcript, timings, next step (the uuid is the secret)
                      GET /calls/{uuid}/events    live events of one call (the phone-line diagram)
                      GET /calls                  recent calls            (this machine only)
                      GET /calls/{uuid}/next      "queue" or "hangup"     (this machine only: the dialplan reads it)
Both listen on BIND_HOST (default 127.0.0.1); the public site reaches HTTP through the reverse proxy.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import os
import secrets

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from .brain import Brain
from .call import Call, CallRecord
from .speech import make_listener, make_speaker

log = logging.getLogger("voice-agent")
CALLS: collections.OrderedDict[str, CallRecord] = collections.OrderedDict()
KEEP = 200
LOOPBACK = {"127.0.0.1", "::1"}


def remember(rec: CallRecord) -> None:
    CALLS[rec.uuid] = rec
    while len(CALLS) > KEEP:
        CALLS.popitem(last=False)


def from_this_machine(request: Request) -> bool:
    """Asterisk and local tools call from loopback directly; the reverse proxy always adds X-Forwarded-For."""
    host = request.client.host if request.client else ""
    return host in LOOPBACK and "x-forwarded-for" not in request.headers


def build_http(agent_app: FastAPI | None = None) -> FastAPI:
    app = FastAPI(title="Voice agent gateway")

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "calls": len(CALLS)}

    @app.get("/calls")
    async def calls(request: Request) -> list[dict]:
        if not from_this_machine(request):
            raise HTTPException(404, "Not Found")
        return [rec.summary() for rec in list(reversed(CALLS.values()))[:50]]

    @app.get("/calls/{uuid}")
    async def call(uuid: str) -> dict:
        rec = CALLS.get(uuid)
        if not rec:
            raise HTTPException(404, "unknown call")
        return rec.summary()

    @app.get("/calls/{uuid}/events")
    async def events(uuid: str, after: int = -1) -> dict:
        """Live events of one call after event number `after` (the page polls this a few times a second)."""
        rec = CALLS.get(uuid)
        if not rec:
            raise HTTPException(404, "unknown call")
        return {"events": [dict(e) for e in rec.events if e["i"] > after], "ended": rec.ended is not None}

    @app.get("/calls/{uuid}/next", response_class=PlainTextResponse)
    async def next_step(uuid: str, request: Request) -> str:
        rec = CALLS.get(uuid) if from_this_machine(request) else None
        if not rec:
            raise HTTPException(404, "unknown call")
        return rec.next_step

    if agent_app is not None:  # the agent's chat page, chat API and tickets, on the same port
        app.mount("/", agent_app)
    return app


async def serve(host: str | None = None, audio_port: int = 9092, http_port: int = 8090) -> None:
    host = host or os.environ.get("BIND_HOST", "127.0.0.1")
    log.info("loading speech models…")
    listener, speaker = await asyncio.to_thread(make_listener), await asyncio.to_thread(make_speaker)
    agent_app = None
    gateway_key = None
    if not os.environ.get("HELPDESK_URL"):  # default: the Helpdesk agent runs inside this process
        from helpdesk.api import app_factory

        agent_app = app_factory()
        gateway_key = secrets.token_urlsafe(32)  # only this process knows it: marks requests from the phone line
        agent_app.state.gateway_key = gateway_key

        async def phone_events(call_id: str, event: dict) -> None:   # tool calls of a phone turn, live
            rec = CALLS.get(call_id)
            if rec and event.get("type") == "tool":
                svc = (event.get("args") or {}).get("name") if isinstance(event.get("args"), dict) else None
                rec.ev("tool", name=event.get("tool"), ok=event.get("ok"), ms=round(event.get("latency_ms") or 0),
                       svc=svc)

        agent_app.state.phone_events = phone_events
    brain = Brain(app=agent_app, gateway_key=gateway_key)

    async def on_call(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        call = Call(reader, writer, listener, speaker, brain, remember)
        try:
            rec = await call.run()
            log.info("call %s ended: %d turns, next=%s", rec.uuid, len(rec.turns), rec.next_step)
        except Exception:
            log.exception("call failed")

    audio = await asyncio.start_server(on_call, host, audio_port)
    http = uvicorn.Server(uvicorn.Config(build_http(agent_app), host=host, port=http_port, log_level="warning"))
    log.info("AudioSocket on %s:%d, HTTP on %s:%d (agent %s)", host, audio_port, host, http_port,
             "in-process" if agent_app else os.environ.get("HELPDESK_URL"))
    async with audio:
        if agent_app is None:
            await asyncio.gather(audio.serve_forever(), http.serve())
        else:
            async with agent_app.router.lifespan_context(agent_app):  # database, runbooks, model client
                await asyncio.gather(audio.serve_forever(), http.serve())


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    audio_port, http_port = int(os.environ.get("AUDIO_PORT", 9092)), int(os.environ.get("HTTP_PORT", 8090))
    asyncio.run(serve(audio_port=audio_port, http_port=http_port))
