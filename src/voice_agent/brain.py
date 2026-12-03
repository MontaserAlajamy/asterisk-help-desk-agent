"""The thinking part is the Helpdesk Agent: same tools, runbooks, tickets and guardrails, reached over HTTP.

The Helpdesk answers one message at a time, so each spoken turn carries the call so far and asks for a reply fit
for a phone line (short, no lists or links).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import httpx

# The phone style lives in the agent (helpdesk.agent.VOICE_PROMPT, channel "voice"); the gateway sends plain turns.


@dataclass
class Turn:
    caller: str
    agent: str


@dataclass
class Reply:
    text: str
    language: str
    needs_human: bool
    ticket_id: int | None
    transfer: bool = False
    tools: list[str] = field(default_factory=list)
    latency_ms: float = 0.0


class Brain:
    """The agent, reached in-process (default: the Helpdesk app runs inside the gateway, no network hop) or over
    HTTP when HELPDESK_URL points at a separate agent service."""

    def __init__(self, base_url: str | None = None, timeout_s: float = 90.0, app=None,
                 gateway_key: str | None = None) -> None:
        url = base_url or os.environ.get("HELPDESK_URL", "")
        # proves to the agent that a request comes from this gateway (only then are X-Call-Id and the per-call
        # rate-limit key honoured); in-process it is made at startup, for a separate agent it comes from the env
        self.gateway_key = gateway_key if gateway_key is not None else os.environ.get("GATEWAY_KEY", "")
        if app is not None and not url:
            self.base_url = "http://agent"
            self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), timeout=timeout_s)
        else:
            self.base_url = (url or "http://127.0.0.1:8080").rstrip("/")
            self.client = httpx.AsyncClient(timeout=timeout_s)

    def headers(self, session: str) -> dict:
        """Each call is its own demo session. The gateway key proves the request comes from this gateway; the agent
        then gives the call its own rate-limit budget (keyed by X-Call-Id)."""
        h = {"X-Demo-Session": session}
        return h | ({"X-Gateway-Key": self.gateway_key} if self.gateway_key else {})

    @staticmethod
    def payload(history: list[Turn], said: str) -> dict:
        """One phone turn for the agent: what the caller said now, and the call so far as real turns."""
        return {"message": said[:4000], "channel": "voice",
                "history": [{"user": t.caller[:4000], "agent": t.agent[:4000]} for t in history[-8:]]}

    async def reply(self, history: list[Turn], said: str, session: str, call_id: str = "") -> Reply:
        headers = self.headers(session) | ({"X-Call-Id": call_id} if call_id else {})
        r = await self.client.post(f"{self.base_url}/v1/chat", json=self.payload(history, said), headers=headers)
        r.raise_for_status()
        body = r.json()
        ans = body["reply"]
        return Reply(text=ans["answer"], language=ans.get("language", "en"), needs_human=bool(ans.get("needs_human")),
                     ticket_id=ans.get("ticket_id"), tools=[s["tool"] for s in body.get("steps", [])],
                     latency_ms=float(body.get("latency_ms", 0.0)), transfer=bool(body.get("transfer")))

    async def add_note(self, ticket_id: int, text: str, session: str) -> None:
        """Append the call transcript to the ticket the call opened, so the engineer sees the whole conversation."""
        r = await self.client.post(f"{self.base_url}/v1/tickets/{ticket_id}/notes",
                                   json={"text": text, "channel": "phone"}, headers=self.headers(session))
        r.raise_for_status()

    async def close(self) -> None:
        await self.client.aclose()
