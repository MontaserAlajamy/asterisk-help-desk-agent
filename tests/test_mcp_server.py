"""The MCP server through the SDK's in-memory client (no network): schemas, each tool, the guards of tools.py."""

from __future__ import annotations

import pytest
from mcp import Client

from helpdesk.embeddings import HashingEmbedder
from helpdesk.mcp_server import build_server

TOOLS = {"search_runbooks", "check_service", "get_ticket", "create_ticket", "list_tickets", "get_call"}
TICKET = {"title": "Printer on floor 2 is jammed", "description": "Paper jam light stays on after clearing it.",
          "priority": "medium", "category": "hardware"}


@pytest.fixture
def server(sessions):
    return build_server(sessions, HashingEmbedder(256), {"mail": "tcp://127.0.0.1:1"}, check_timeout_s=0.5)


async def call(c: Client, name: str, args: dict) -> dict:
    r = await c.call_tool(name, args)
    assert not r.is_error, r
    return r.structured_content


async def test_lists_exactly_the_safe_tools_with_schemas(server):
    async with Client(server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == TOOLS  # no restart_service, no transfer_to_human
    for t in tools.values():
        assert t.description and t.input_schema["type"] == "object"
    assert set(tools["create_ticket"].input_schema["required"]) == {"title", "description", "priority", "category"}
    assert tools["create_ticket"].annotations.read_only_hint is False
    assert "WRITE" in tools["create_ticket"].description
    assert all(t.annotations.read_only_hint for n, t in tools.items() if n != "create_ticket")
    assert "mail" in tools["check_service"].description  # known services are listed, as for the agent


async def test_search_runbooks(server):
    async with Client(server) as c:
        out = await call(c, "search_runbooks", {"query": "my laptop is very slow", "k": 2})
    assert 1 <= len(out["results"]) <= 2 and out["results"][0]["content"]


async def test_check_service_up_down_and_unknown(server):
    async with Client(server) as c:
        out = await call(c, "check_service", {"name": "mail"})
        assert out["status"] == "down"  # nothing listens on port 1
        bad = await c.call_tool("check_service", {"name": "nope"})
    assert bad.is_error and "unknown service" in bad.content[0].text


async def test_create_then_get_round_trip_and_no_duplicates(server):
    async with Client(server) as c:
        made = await call(c, "create_ticket", TICKET)
        got = await call(c, "get_ticket", {"ticket_id": made["ticket_id"]})
        again = await call(c, "create_ticket", {**TICKET, "title": "Another printer problem here"})
    assert made["status"] == "open" and got["title"] == TICKET["title"] and got["priority"] == "medium"
    assert again["status"] == "already_open" and again["ticket_id"] == made["ticket_id"]


async def test_validation_and_missing_ticket_are_errors(server):
    async with Client(server) as c:
        short = await c.call_tool("create_ticket", {**TICKET, "title": "hi"})
        bad_cat = await c.call_tool("create_ticket", {**TICKET, "category": "magic"})
        missing = await c.call_tool("get_ticket", {"ticket_id": 999})
    assert short.is_error and bad_cat.is_error
    assert missing.is_error and "not found" in missing.content[0].text


async def test_list_tickets_filters_by_channel_and_status(server, sessions):
    from helpdesk.db import Ticket

    async with sessions() as s:
        s.add(Ticket(title="Caller cannot reach VPN", description="Phone call about VPN", priority="high",
                     category="network", channel="phone"))
        await s.commit()
    async with Client(server) as c:
        await call(c, "create_ticket", TICKET)  # chat
        everything = await call(c, "list_tickets", {})
        phone = await call(c, "list_tickets", {"channel": "phone"})
        chat = await call(c, "list_tickets", {"channel": "chat"})
        closed = await call(c, "list_tickets", {"status": "closed"})
        bad = await c.call_tool("list_tickets", {"channel": "fax"})
    assert len(everything["tickets"]) == 2
    assert [t["channel"] for t in phone["tickets"]] == ["phone"]
    assert [t["channel"] for t in chat["tickets"]] == ["chat"]
    assert closed["tickets"] == [] and bad.is_error


async def test_get_call_reads_the_phone_notes_of_a_ticket(server, sessions):
    from helpdesk.db import Ticket

    async with sessions() as s:
        t = Ticket(title="Caller cannot reach VPN", description="VPN fails\n\n--- phone note, 2026-11-30 10:15 ---\n"
                   "Caller: VPN fails\nAgent: I opened a ticket", priority="high", category="network", channel="phone")
        s.add(t)
        await s.commit()
        chat = Ticket(title="A chat ticket here", description="no calls here at all", priority="low",
                      category="other", channel="chat")
        s.add(chat)
        await s.commit()
    async with Client(server) as c:
        out = await call(c, "get_call", {"ticket_id": t.id})
        none = await call(c, "get_call", {"ticket_id": chat.id})
        missing = await c.call_tool("get_call", {"ticket_id": 404})
    assert out["calls"][0]["at"] == "2026-11-30 10:15" and "Agent: I opened a ticket" in out["calls"][0]["transcript"]
    assert none["calls"] == [] and missing.is_error


async def test_owner_scoped_server_sees_only_its_tickets(sessions):
    from helpdesk.db import Ticket

    async with sessions() as s:
        s.add(Ticket(title="Someone else's", description="x" * 12, priority="low", category="other", owner="other"))
        await s.commit()
    scoped = build_server(sessions, HashingEmbedder(256), {}, owner="me-12345678")
    async with Client(scoped) as c:
        assert (await call(c, "list_tickets", {}))["tickets"] == []
        assert (await c.call_tool("get_call", {"ticket_id": 1})).is_error
        made = await call(c, "create_ticket", TICKET)
        assert [t["ticket_id"] for t in (await call(c, "list_tickets", {}))["tickets"]] == [made["ticket_id"]]
