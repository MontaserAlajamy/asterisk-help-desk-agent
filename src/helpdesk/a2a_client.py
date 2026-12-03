"""A tiny A2A client: discover the helpdesk agent's card, hand it a problem, read the task back.

Sync, httpx only. `http` may be any httpx-compatible client (tests pass a FastAPI TestClient).

    client = A2AClient("http://localhost:8000")
    out = hand_over(client, "The registrar portal login fails for the whole team")
    # {"state": "completed", "text": "...", "ticket_id": 7, "transfer": False, "task_id": "...", "context_id": "..."}
"""

from __future__ import annotations

import itertools
import uuid
from typing import Any

import httpx


class A2AClientError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"A2A error {code}: {message}")
        self.code = code


class A2AClient:
    def __init__(self, base_url: str, http: Any = None, session: str | None = None, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=timeout)
        self.headers = {"X-Demo-Session": session} if session else {}
        self._ids = itertools.count(1)

    def card(self) -> dict[str, Any]:
        r = self.http.get(f"{self.base_url}/.well-known/agent.json")
        r.raise_for_status()
        return r.json()

    def rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        r = self.http.post(f"{self.base_url}/a2a", headers=self.headers,
                           json={"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params})
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise A2AClientError(body["error"]["code"], body["error"]["message"])
        return body["result"]

    def send(self, text: str, task_id: str | None = None, context_id: str | None = None) -> dict[str, Any]:
        parts = [{"kind": "text", "text": text}]
        msg: dict[str, Any] = {"role": "user", "messageId": str(uuid.uuid4()), "parts": parts}
        if task_id:
            msg["taskId"] = task_id
        if context_id:
            msg["contextId"] = context_id
        return self.rpc("message/send", {"message": msg})

    def get(self, task_id: str) -> dict[str, Any]:
        return self.rpc("tasks/get", {"id": task_id})


def summarize(task: dict[str, Any]) -> dict[str, Any]:
    status = task["status"]
    parts = (status.get("message") or {}).get("parts") or []
    meta = task.get("metadata") or {}
    return {"state": status["state"], "text": "\n".join(p.get("text", "") for p in parts),
            "ticket_id": meta.get("ticket_id"), "transfer": meta.get("transfer", False),
            "task_id": task["id"], "context_id": task["contextId"]}


def hand_over(client: A2AClient, problem: str) -> dict[str, Any]:
    """Send one IT problem; return a flat summary another agent can act on."""
    return summarize(client.send(problem))
