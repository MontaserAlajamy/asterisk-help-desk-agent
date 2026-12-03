"""FastAPI service: chat with the agent (plain or streamed), read tickets, approve or reject queued actions.

With DEMO_MODE=1 it is a public "try it" demo: simulated local services that a visitor can switch off, every
visitor sees only their own tickets and actions (X-Demo-Session), and in-memory abuse limits. Outside demo mode
ADMIN_TOKEN is required: listing tickets, adding notes and deciding actions need `Authorization: Bearer <token>`.

The phone gateway runs this app in-process, sets `app.state.gateway_key` and sends it as X-Gateway-Key. Only a
request carrying that key may use X-Call-Id (live tool events), the phone rate-limit budget, and the notes endpoint
without the admin token.
"""

import asyncio
import hmac
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from . import __version__, a2a, runbooks, vision
from .agent import AgentRun, run_agent
from .config import Settings
from .db import (
    AgentRunRow,
    PendingAction,
    Ticket,
    ToolCallRow,
    create_schema,
    make_engine,
    make_sessionmaker,
    utcnow,
)
from .embeddings import HashingEmbedder
from .llm import LLM, build_llm
from .localservices import LocalServices
from .migrate import migrate
from .tools import TRANSFER, FinalAnswerArgs, ToolContext, build_tools

RUNBOOK_DIR = Path(__file__).resolve().parents[2] / "data" / "runbooks"
WEB_DIR = Path(__file__).resolve().parent / "web"
DEMO_MAX_MESSAGE = int(os.environ.get("DEMO_MAX_MESSAGE", "500"))  # the phone line needs ~4000
SESSION_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
TRUSTED_PROXIES = {"127.0.0.1", "::1"}  # Caddy on localhost sets X-Forwarded-For
log = logging.getLogger("helpdesk.api")


class TicketNote(BaseModel):
    """Text appended to a ticket by another channel (the phone line adds the call transcript)."""

    text: str = Field(min_length=1, max_length=8000)
    channel: Literal["phone", "chat"] = "phone"


class HistoryTurn(BaseModel):
    user: str = Field(max_length=4000)
    agent: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    channel: Literal["chat", "voice"] = "chat"
    history: list[HistoryTurn] = Field(default_factory=list, max_length=12,
                                       description="Earlier turns of the same conversation (the phone line sends them)")
    down: list[str] = Field(default_factory=list, max_length=10,
                            description="Demo mode only: names of simulated services to take down for this request")
    screenshot: str | None = Field(default=None, max_length=6_000_000,
                                   description="Optional picture of the error: data:image/png|jpeg|webp;base64,...")


class RateLimiter:
    """In-memory sliding windows. Web: per client address per hour and per day, plus a global daily cap.
    Phone (verified gateway turns): per call per hour, plus its own global daily cap. `clock` is injectable."""

    DAY = 86400.0

    def __init__(self, per_ip: int = 12, per_ip_window_s: float = 3600, global_cap: int = 300,
                 global_window_s: float = 86400, clock: Callable[[], float] = time.monotonic,
                 per_ip_daily: int = 30, phone_per_call: int = 60, phone_global_cap: int = 1500) -> None:
        self.per_ip, self.per_ip_window_s, self.per_ip_daily = per_ip, per_ip_window_s, per_ip_daily
        self.global_cap, self.global_window_s = global_cap, global_window_s
        self.phone_per_call, self.phone_global_cap = phone_per_call, phone_global_cap
        self.clock = clock
        self.by_ip: dict[str, deque[float]] = {}
        self.all: deque[float] = deque()
        self.phone_all: deque[float] = deque()

    @staticmethod
    def _trim(q: deque[float], now: float, window: float) -> None:
        while q and now - q[0] >= window:
            q.popleft()

    def hit(self, ip: str, phone: bool = False) -> str | None:
        """Count one chat for `ip` (a client address, or "phone-<call id>"); return a refusal when a limit is hit."""
        now = self.clock()
        glob, cap = (self.phone_all, self.phone_global_cap) if phone else (self.all, self.global_cap)
        self._trim(glob, now, self.global_window_s)
        q = self.by_ip.setdefault(ip, deque())
        self._trim(q, now, max(self.per_ip_window_s, self.DAY))
        hour = sum(1 for t in q if now - t < self.per_ip_window_s)
        if len(glob) >= cap:
            return "The demo has answered all the questions it can for today. Please come back tomorrow."
        if phone:
            if hour >= self.phone_per_call:
                return "This call has reached the most turns the demo allows."
        else:
            if len(q) >= self.per_ip_daily:
                return (f"You have sent {self.per_ip_daily} messages today, the most this demo allows. "
                        "Please come back tomorrow.")
            if hour >= self.per_ip:
                first = next(t for t in q if now - t < self.per_ip_window_s)
                wait = max(1, round((self.per_ip_window_s - (now - first)) / 60))
                return (f"You have sent {self.per_ip} messages this hour, the most this demo allows. "
                        f"Please try again in about {wait} min.")
        q.append(now)
        glob.append(now)
        if len(self.by_ip) > 10000:  # drop idle keys so the dict cannot grow without bound
            self.by_ip = {k: v for k, v in self.by_ip.items() if v}
        return None


def client_ip(request: Request) -> str:
    """The real client address: X-Forwarded-For is trusted only when the request comes from the local proxy."""
    peer = request.client.host if request.client else "unknown"
    if peer in TRUSTED_PROXIES:
        first = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if first:
            return first
    return peer


def is_gateway(request: Request) -> bool:
    """True only for the in-process phone gateway: X-Gateway-Key equals app.state.gateway_key."""
    key = getattr(request.app.state, "gateway_key", None)
    sent = request.headers.get("x-gateway-key", "")
    return bool(key) and bool(sent) and hmac.compare_digest(sent.encode(), str(key).encode())


def phone_call_id(request: Request) -> str:
    """The call a verified gateway request belongs to (X-Call-Id, else its X-Demo-Session); "" if none."""
    for h in ("x-call-id", "x-demo-session"):
        v = request.headers.get(h, "")
        if SESSION_RE.fullmatch(v):
            return v
    return ""


class StepOut(BaseModel):
    tool: str
    args: dict
    ok: bool


class ChatResponse(BaseModel):
    run_id: str
    reply: FinalAnswerArgs
    stop_reason: str
    steps: list[StepOut]
    pending_action_ids: list[int]
    input_tokens: int
    output_tokens: int
    latency_ms: float
    transfer: bool = False
    transfer_reason: str = ""


class TicketOut(BaseModel):
    id: int
    title: str
    description: str
    priority: str
    category: str
    status: str
    created_at: datetime
    channel: str = "chat"


class ActionOut(BaseModel):
    id: int
    run_id: str
    tool: str
    args: dict
    status: Literal["pending", "approved", "rejected"]
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None = None


def create_app(settings: Settings | None = None, llm: LLM | None = None,
               limiter: RateLimiter | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check_startup()  # fail closed: no open ticket/approval endpoints outside the demo
    limiter = limiter or RateLimiter()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings.database_url)
        await (migrate(engine) if settings.migrate_on_start else create_schema(engine))
        sessions = make_sessionmaker(engine)
        embedder = HashingEmbedder(settings.embed_dim)
        async with sessions() as s:
            if RUNBOOK_DIR.exists():  # upsert by content hash: edited runbooks reach the database
                docs = await asyncio.to_thread(runbooks.load_dir, RUNBOOK_DIR)  # file reads off the event loop
                await runbooks.seed(s, docs, embedder)
            guides = await runbooks.count(s)
        local: LocalServices | None = None
        services = settings.services
        if settings.demo_mode:  # real listeners on localhost; a visitor's "down" switch points one at a closed port
            local = LocalServices()
            services = await local.__aenter__()
        app.state.sessions = sessions
        app.state.embedder = embedder
        app.state.local = local
        app.state.services = services
        app.state.tools = build_tools(services)
        app.state.guides = guides
        app.state.llm = llm  # built lazily so the API starts without a key
        try:
            yield
        finally:
            if local is not None:
                await local.__aexit__(None, None, None)
            await engine.dispose()

    app = FastAPI(title="Helpdesk Agent", version=__version__, lifespan=lifespan)

    def get_llm(request: Request) -> LLM:
        if request.app.state.llm is None:
            try:
                request.app.state.llm = build_llm(settings.llm_provider, settings.llm_model, settings.openai_base_url,
                                                  timeout_s=settings.llm_timeout_s)
            except Exception as e:  # missing key or model
                raise HTTPException(503, f"LLM not configured: {e}") from e
        return request.app.state.llm

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    def get_owner(request: Request) -> str | None:
        """Demo mode: the visitor's session id (X-Demo-Session). Outside demo mode: None (no isolation)."""
        if not settings.demo_mode:
            return None
        sid = request.headers.get("x-demo-session", "")
        if not SESSION_RE.fullmatch(sid):
            raise HTTPException(400, "Missing or invalid X-Demo-Session header (8-64 letters, digits, - or _).")
        return sid

    Owner = Annotated[str | None, Depends(get_owner)]

    def is_admin(request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        return bool(settings.admin_token) and hmac.compare_digest(auth.encode(),
                                                                  f"Bearer {settings.admin_token}".encode())

    def require_admin(request: Request) -> None:
        """Outside demo mode, tickets and approvals are for the support team only."""
        if not settings.demo_mode and not is_admin(request):
            raise HTTPException(401, "Authorization: Bearer <ADMIN_TOKEN> required",
                                headers={"WWW-Authenticate": "Bearer"})

    def require_admin_or_gateway(request: Request) -> None:
        if not is_gateway(request):
            require_admin(request)

    Admin = Depends(require_admin)

    def start_run(body: ChatRequest, request: Request, owner: str | None) -> ToolContext:
        """Checks that apply before any model call; returns the context for this one run."""
        st = request.app.state
        services = st.services
        call_id = phone_call_id(request) if is_gateway(request) else ""
        if settings.demo_mode:
            if len(body.message) > DEMO_MAX_MESSAGE:
                raise HTTPException(422, f"Please keep demo messages under {DEMO_MAX_MESSAGE} characters.")
            refusal = limiter.hit(f"phone-{call_id}", phone=True) if call_id else limiter.hit(client_ip(request))
            if refusal:
                raise HTTPException(429, refusal)
            services = st.local.with_down(services, [d for d in body.down if d in services])
        # one conversation across requests: the demo visitor, or a verified phone call
        session = owner or (f"phone-{call_id}" if call_id else None)
        # the tools' descriptions only list service names, which "down" does not change: st.tools still fits
        return ToolContext(st.sessions, st.embedder, services, check_timeout_s=settings.check_timeout_s, owner=owner,
                           channel=body.channel, session=session, min_score=settings.runbook_min_score)

    def run_limits(channel: str) -> dict[str, float]:
        if channel == "voice":
            return {"call_timeout_s": settings.llm_timeout_voice_s, "deadline_s": settings.run_deadline_voice_s}
        return {"call_timeout_s": settings.llm_timeout_s, "deadline_s": settings.run_deadline_s}

    async def message_of(body: ChatRequest) -> str:
        """The user's text, plus what an attached screenshot shows (read by a vision model, passed on as data)."""
        if not body.screenshot:
            return body.message
        try:
            shot = vision.Screenshot.from_data_url(body.screenshot)
        except vision.ScreenshotError as e:
            raise HTTPException(422, str(e)) from e
        return body.message + vision.as_agent_note(await vision.describe(shot, provider=settings.llm_provider))

    def tools_for(body: ChatRequest, st) -> dict:
        """The phone channel adds transfer_to_human; chat never sees it."""
        return {**st.tools, TRANSFER.name: TRANSFER} if body.channel == "voice" else st.tools

    def history_of(body: ChatRequest) -> list[tuple[str, str]]:
        return [(t.user, t.agent) for t in body.history]

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(body: ChatRequest, request: Request, llm: Annotated[LLM, Depends(get_llm)],
                   owner: Owner) -> ChatResponse:
        st = request.app.state
        ctx = start_run(body, request, owner)
        message = await message_of(body)
        # The phone gateway (same process, verified by its key) can follow a phone turn live: tool calls as they happen.
        hook = getattr(st, "phone_events", None)
        call_id = request.headers.get("x-call-id", "") if is_gateway(request) else ""
        on_event = (lambda ev: hook(call_id, ev)) if hook and call_id and body.channel == "voice" else None
        run = await run_agent(message, llm, tools_for(body, st), ctx, max_steps=settings.max_steps,
                              history=history_of(body), on_event=on_event, **run_limits(body.channel),
                              save=lambda r: _save_run(st.sessions, body.message, r))
        return ChatResponse(
            run_id=run.run_id, reply=run.reply, stop_reason=run.stop_reason,
            steps=[StepOut(tool=s.tool, args=s.args, ok=s.ok) for s in run.steps],
            pending_action_ids=ctx.pending_action_ids,
            input_tokens=run.usage.input_tokens, output_tokens=run.usage.output_tokens, latency_ms=run.latency_ms,
            transfer=ctx.transfer, transfer_reason=ctx.transfer_reason,
        )

    @app.post("/v1/chat/stream")
    async def chat_stream(body: ChatRequest, request: Request, llm: Annotated[LLM, Depends(get_llm)],
                          owner: Owner) -> StreamingResponse:
        """Server-Sent Events: model_turn, tool, final as they happen, then done (or error)."""
        st = request.app.state
        ctx = start_run(body, request, owner)
        message = await message_of(body)
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def work() -> None:
            try:
                run = await run_agent(message, llm, tools_for(body, st), ctx, max_steps=settings.max_steps,
                                      history=history_of(body), on_event=queue.put, **run_limits(body.channel),
                                      save=lambda r: _save_run(st.sessions, body.message, r))
                await queue.put({"type": "done", "run_id": run.run_id, "input_tokens": run.usage.input_tokens,
                                 "output_tokens": run.usage.output_tokens, "latency_ms": run.latency_ms,
                                 "pending_action_ids": ctx.pending_action_ids})
            except Exception:  # details go to the log, not to the visitor
                log.exception("stream run failed")
                await queue.put({"type": "error", "detail": "Something went wrong while answering. Please try again."})
            finally:
                await queue.put(None)

        async def events() -> AsyncIterator[str]:
            task = asyncio.create_task(work())
            try:
                while (event := await queue.get()) is not None:
                    yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/meta")
    async def meta(request: Request) -> dict:
        model = "fake (offline demo)" if settings.llm_provider == "fake" else settings.llm_model
        return {"demo": settings.demo_mode, "model": model, "services": sorted(request.app.state.services),
                "max_steps": settings.max_steps, "tools": len(request.app.state.tools) + 1,
                "guides": request.app.state.guides, "version": __version__}

    @app.get("/v1/tickets", response_model=list[TicketOut], dependencies=[Admin])
    async def list_tickets(request: Request, owner: Owner, status: str | None = None) -> list[Ticket]:
        async with request.app.state.sessions() as s:
            stmt = select(Ticket).order_by(Ticket.id.desc())
            if status:
                stmt = stmt.where(Ticket.status == status)
            if owner is not None:
                stmt = stmt.where(Ticket.owner == owner)
            return list((await s.execute(stmt)).scalars())

    @app.get("/v1/tickets/{ticket_id}", response_model=TicketOut, dependencies=[Admin])
    async def read_ticket(ticket_id: int, request: Request, owner: Owner) -> Ticket:
        async with request.app.state.sessions() as s:
            t = await s.get(Ticket, ticket_id)
        if t is None or (owner is not None and t.owner != owner):
            raise HTTPException(404, "ticket not found")
        return t

    @app.post("/v1/tickets/{ticket_id}/notes", response_model=TicketOut,
              dependencies=[Depends(require_admin_or_gateway)])
    async def add_ticket_note(ticket_id: int, body: TicketNote, request: Request, owner: Owner) -> Ticket:
        """Append a note (e.g. the phone-call transcript) to a ticket so the engineer sees the whole conversation."""
        async with request.app.state.sessions() as s:
            t = await s.get(Ticket, ticket_id)
            if t is None or (owner is not None and t.owner != owner):
                raise HTTPException(404, "ticket not found")
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            t.description = f"{t.description}\n\n--- {body.channel} note, {stamp} ---\n{body.text}"[:20000]
            await s.commit()
            await s.refresh(t)
            return t

    @app.get("/v1/actions", response_model=list[ActionOut], dependencies=[Admin])
    async def list_actions(request: Request, owner: Owner, status: str = "pending") -> list[PendingAction]:
        async with request.app.state.sessions() as s:
            stmt = select(PendingAction).order_by(PendingAction.id)
            if status != "all":
                stmt = stmt.where(PendingAction.status == status)
            if owner is not None:
                stmt = stmt.where(PendingAction.owner == owner)
            return list((await s.execute(stmt)).scalars())

    @app.post("/v1/actions/{action_id}/{decision}", response_model=ActionOut, dependencies=[Admin])
    async def decide(action_id: int, decision: Literal["approve", "reject"], request: Request,
                     owner: Owner) -> PendingAction:
        """Records a human decision, atomically (only a pending action changes). v0.1 has no executor: an approved
        restart is done by the on-call person."""
        decided_by = owner if settings.demo_mode else "admin"
        async with request.app.state.sessions() as s:
            act = await s.get(PendingAction, action_id)
            if act is None or (owner is not None and act.owner != owner):
                raise HTTPException(404, "action not found")
            if not settings.demo_mode and act.session is not None and act.session == decided_by:
                raise HTTPException(403, "the requester cannot approve their own request")
            res = await s.execute(
                update(PendingAction)
                .where(PendingAction.id == action_id, PendingAction.status == "pending")
                .values(status="approved" if decision == "approve" else "rejected", decided_at=utcnow(),
                        decided_by=decided_by, pending_key=None))
            await s.commit()
            await s.refresh(act)
            if res.rowcount == 0:
                raise HTTPException(409, f"action already {act.status}")
            return act

    app.include_router(a2a.build_router(get_llm, get_owner, start_run, tools_for, _save_run, ChatRequest,
                                        settings.max_steps, limits=run_limits("chat")))

    if WEB_DIR.is_dir():  # the "try it" page; mounted last so the API routes win
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


async def _save_run(sessions, message: str, run: AgentRun) -> None:
    async with sessions() as s:
        s.add(AgentRunRow(id=run.run_id, message=message, reply=run.reply.model_dump() if run.reply else None,
                          stop_reason=run.stop_reason, steps=len(run.steps), input_tokens=run.usage.input_tokens,
                          output_tokens=run.usage.output_tokens, latency_ms=run.latency_ms,
                          channel=run.channel[:8], model=run.model[:120]))
        await s.flush()
        for st in run.steps:
            s.add(ToolCallRow(run_id=run.run_id, step=st.step, tool=st.tool, args=st.args, ok=st.ok,
                              result=st.result[:4000], latency_ms=st.latency_ms))
        await s.commit()


def app_factory() -> FastAPI:  # uvicorn --factory helpdesk.api:app_factory
    return create_app()
