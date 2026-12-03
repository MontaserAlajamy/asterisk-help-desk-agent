"""MCP server: the helpdesk agent's safe tools for Claude Desktop or any MCP client (official `mcp` SDK, MCPServer,
the 2.x successor of FastMCP).

  search_runbooks(query, k)     the IT runbooks (read)
  check_service(name)           is an internal service up right now (read)
  get_ticket(ticket_id)         one ticket (read)
  list_tickets(channel, status) tickets, newest first; channel "phone" or "chat" (read)
  get_call(ticket_id)           the phone-call transcript(s) the phone line attached to a ticket (read)
  create_ticket(...)            WRITE: opens a real support ticket (one per category per server session)

Not exposed on purpose: restart_service (queues a live-system change) and transfer_to_human (phone only).
The tools run through the same `execute()` as the agent, so the validation and the no-duplicate rule are the same.
The phone gateway is a separate process, so get_call reads the notes it appends to tickets
(POST /v1/tickets/{id}/notes).

  helpdesk-mcp                       stdio (Claude Desktop, MCP Inspector)
  helpdesk-mcp --http --port 8765    streamable HTTP at http://127.0.0.1:8765/mcp

Database and services come from the same environment as the API (DATABASE_URL, SERVICES), and the database is
migrated the same way (Alembic). HELPDESK_MCP_OWNER, if set, scopes the server to one owner's tickets.
"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from . import __version__, runbooks
from .config import Settings
from .db import Ticket, make_engine, make_sessionmaker
from .embeddings import Embedder, HashingEmbedder
from .migrate import migrate
from .tools import (
    CheckServiceArgs,
    CreateTicketArgs,
    GetTicketArgs,
    SearchRunbooksArgs,
    ToolContext,
    build_tools,
    execute,
)

INSTRUCTIONS = """IT helpdesk tools. Use search_runbooks before suggesting any fix, check_service when a service may be
down, list_tickets / get_ticket to look at tickets (get_call for a phone call's transcript). create_ticket WRITES a
real ticket: use it only when a person must act. Nothing here restarts a service or transfers a call."""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
LIVE_CHECK = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True)
WRITES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)

_NOTE = re.compile(r"^--- (?:phone|chat) note, (?P<at>.+?) ---\n", re.MULTILINE)


def ticket_dict(t: Ticket) -> dict[str, Any]:
    return {"ticket_id": t.id, "title": t.title, "status": t.status, "priority": t.priority,
            "category": t.category, "channel": t.channel, "created_at": t.created_at.isoformat()}


def phone_notes(description: str) -> list[dict[str, str]]:
    """The call transcripts the phone line appended to a ticket: [{at, transcript}] oldest first."""
    marks = list(_NOTE.finditer(description))
    out = []
    for i, m in enumerate(marks):
        if not m.group(0).startswith("--- phone"):
            continue
        end = marks[i + 1].start() if i + 1 < len(marks) else len(description)
        out.append({"at": m.group("at").strip(), "transcript": description[m.end():end].strip()})
    return out


def build_server(sessions: async_sessionmaker | Callable[[], async_sessionmaker],
                 embedder: Embedder | Callable[[], Embedder], services: dict[str, str],
                 check_timeout_s: float = 3.0, lifespan: Any = None, owner: str | None = None,
                 min_score: float = 0.0) -> MCPServer:
    """`sessions` / `embedder` may be callables, resolved at the first tool call (the CLI opens the database in
    the server's lifespan). `owner`, if set, scopes tickets to that owner (as a demo visitor's are)."""
    tools = build_tools(services)
    # one context per MCP client session (the transport's session id): the no-duplicate-ticket rule lives in it and
    # sessions never share it. Without a session id (stdio: one client per process; the stateless protocol) the
    # server keeps one context.
    contexts: dict[str, ToolContext] = {}

    def db() -> async_sessionmaker:
        return sessions if isinstance(sessions, async_sessionmaker) else sessions()

    def session_id(mcp_ctx: Context) -> str | None:
        try:
            sid = mcp_ctx.request_context.session._connection.session_id
        except (AttributeError, ValueError):
            return None
        return str(sid)[:64] if sid else None

    def ctx_for(mcp_ctx: Context) -> ToolContext:
        sid = session_id(mcp_ctx)
        tc = contexts.get(sid or "")
        if tc is None:
            if len(contexts) > 1000:  # forget the oldest sessions
                for k in list(contexts)[:200]:
                    del contexts[k]
            emb = embedder if hasattr(embedder, "embed") else embedder()  # type: ignore[operator]
            tc = ToolContext(db(), emb, services, check_timeout_s=check_timeout_s, channel="chat", owner=owner,
                             min_score=min_score, session=f"mcp-{sid}" if sid else None)
            contexts[sid or ""] = tc
        return tc

    async def run(name: str, args: Any, mcp_ctx: Context) -> dict[str, Any]:
        res = await execute(tools[name], args.model_dump(), ctx_for(mcp_ctx))
        if not res.ok or res.data is None:
            raise ToolError(res.content)
        return res.data

    def visible(t: Ticket | None) -> bool:
        return t is not None and (owner is None or t.owner == owner)

    mcp = MCPServer("helpdesk", instructions=INSTRUCTIONS, version=__version__, lifespan=lifespan)
    names = ", ".join(sorted(services)) or "(none configured)"

    @mcp.tool(annotations=READ_ONLY)
    async def search_runbooks(query: str, ctx: Context, k: int = 3) -> dict[str, Any]:
        """Search the IT runbooks (troubleshooting guides), any language. Use before giving fix steps."""
        return await run("search_runbooks", SearchRunbooksArgs(query=query, k=k), ctx)

    @mcp.tool(annotations=LIVE_CHECK, description=f"Check whether an internal service is up right now. "
              f"Known services: {names}.")
    async def check_service(name: str, ctx: Context) -> dict[str, Any]:
        return await run("check_service", CheckServiceArgs(name=name), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def get_ticket(ticket_id: int, ctx: Context) -> dict[str, Any]:
        """Look up one support ticket by its number."""
        return await run("get_ticket", GetTicketArgs(ticket_id=ticket_id), ctx)

    @mcp.tool(annotations=WRITES)
    async def create_ticket(title: str, description: str, priority: Literal["low", "medium", "high", "critical"],
                            category: Literal["network", "email", "hardware", "software", "access", "voip",
                                              "server", "other"], ctx: Context) -> dict[str, Any]:
        """WRITE: open a real support ticket for a person to handle. One ticket per category per server session:
        a second call in the same category returns status "already_open" with the first ticket's id."""
        return await run("create_ticket", CreateTicketArgs(title=title, description=description, priority=priority,
                                                           category=category), ctx)

    @mcp.tool(annotations=READ_ONLY)
    async def list_tickets(channel: Literal["phone", "chat"] | None = None, status: str | None = None,
                           limit: int = 20) -> dict[str, Any]:
        """List tickets, newest first. channel: "phone" (opened on a call) or "chat"; status e.g. "open"."""
        stmt = select(Ticket).order_by(Ticket.id.desc()).limit(max(1, min(limit, 100)))
        if channel:
            stmt = stmt.where(Ticket.channel == channel)
        if status:
            stmt = stmt.where(Ticket.status == status)
        if owner is not None:
            stmt = stmt.where(Ticket.owner == owner)
        async with db()() as s:
            rows = list((await s.execute(stmt)).scalars())
        return {"tickets": [ticket_dict(t) for t in rows]}

    @mcp.tool(annotations=READ_ONLY)
    async def get_call(ticket_id: int) -> dict[str, Any]:
        """The phone-call transcript(s) attached to a ticket by the phone line (empty list: no call on it)."""
        async with db()() as s:
            t = await s.get(Ticket, ticket_id)
        if not visible(t):
            raise ToolError(f"ticket {ticket_id} not found")
        return {"ticket_id": t.id, "channel": t.channel, "calls": phone_notes(t.description)}

    return mcp


def server_from_env(settings: Settings | None = None) -> MCPServer:
    settings = settings or Settings.from_env()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[dict[str, Any]]:
        from .api import RUNBOOK_DIR

        engine = make_engine(settings.database_url)
        await migrate(engine)  # the same Alembic path as the API
        sm = make_sessionmaker(engine)
        emb = HashingEmbedder(settings.embed_dim)
        async with sm() as s:
            if RUNBOOK_DIR.exists():
                await runbooks.seed(s, runbooks.load_dir(RUNBOOK_DIR), emb)
        state["sessions"], state["embedder"] = sm, emb
        try:
            yield state
        finally:
            await engine.dispose()

    return build_server(lambda: state["sessions"], lambda: state["embedder"], settings.services,
                        settings.check_timeout_s, lifespan=lifespan,
                        owner=os.environ.get("HELPDESK_MCP_OWNER") or None, min_score=settings.runbook_min_score)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="helpdesk-mcp", description="MCP server for the helpdesk agent's tools")
    ap.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    server = server_from_env()
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port, streamable_http_path="/mcp")
    else:
        server.run("stdio")


if __name__ == "__main__":
    main()
