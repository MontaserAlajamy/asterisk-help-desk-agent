"""A2A (Agent2Agent) endpoint: the support agent as an agent other agents can hand IT problems to.

  GET  /.well-known/agent.json         the agent card (also at /.well-known/agent-card.json)
  POST /a2a                            JSON-RPC 2.0: message/send, tasks/get, tasks/cancel
                                       (the 1.0 names SendMessage, GetTask, CancelTask also work)

Same method names, task states and error codes as the sister project's eduverify.a2a (protocol 0.3). A message/send runs
the same path as POST /v1/chat on channel "chat" (same guards, same demo-mode limits and visitor isolation) and is
answered synchronously with the task: completed (reply as artifact "reply" + status message), input-required (the
reply is a question: send the next message with the same taskId), or failed (no model, a provider error, or the
agent hit a limit and answered with its safe fallback). Metadata carries ticket_id, transfer, needs_human, run_id.
Tasks live in memory; the ticket, if any, is in the database.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import __version__
from .agent import run_agent

PROTOCOL_VERSION = "0.3.0"
COMPLETED, FAILED, INPUT_REQUIRED, CANCELED = "completed", "failed", "input-required", "canceled"
TERMINAL = {COMPLETED, FAILED, CANCELED}
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
TASK_NOT_FOUND, TASK_NOT_CANCELABLE, UNSUPPORTED_OPERATION = -32001, -32002, -32004
METHODS = {"message/send": "send", "SendMessage": "send", "tasks/get": "get", "GetTask": "get",
           "tasks/cancel": "cancel", "CancelTask": "cancel"}
UNSUPPORTED = {"message/stream", "SendStreamingMessage", "tasks/resubscribe", "SubscribeToTask",
               "tasks/pushNotificationConfig/set", "tasks/pushNotificationConfig/get", "ListTasks", "tasks/list"}
MAX_TASKS = 2000


class A2AError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **({"data": self.data} if self.data is not None else {})}


def new_id() -> str:
    return str(uuid.uuid4())


def text_message(role: str, text: str, task_id: str, context_id: str) -> dict[str, Any]:
    return {"kind": "message", "role": role, "parts": [{"kind": "text", "text": text}], "messageId": new_id(),
            "taskId": task_id, "contextId": context_id}


@dataclass
class Task:
    id: str
    context_id: str
    owner: str | None
    state: str = "submitted"
    status_message: dict[str, Any] | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    turns: list[tuple[str, str]] = field(default_factory=list)  # (user text, agent text) fed back to the agent

    def wire(self) -> dict[str, Any]:
        status: dict[str, Any] = {"state": self.state, "timestamp": self.timestamp}
        if self.status_message:
            status["message"] = self.status_message
        return {"kind": "task", "id": self.id, "contextId": self.context_id, "status": status,
                "artifacts": self.artifacts, "history": self.history, "metadata": self.metadata}


def agent_card(url: str) -> dict[str, Any]:
    modes = ["text/plain"]
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "name": "Helpdesk Agent",
        "description": "An IT support agent for a small company. It searches the runbooks, checks internal services, "
                       "opens tickets for a person to handle and answers in Arabic or English. It never restarts "
                       "anything itself: risky actions are queued for a human.",
        "url": url, "preferredTransport": "JSONRPC", "version": __version__,
        "supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": PROTOCOL_VERSION}],
        "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
        "defaultInputModes": modes, "defaultOutputModes": modes,
        "skills": [{
            "id": "it-support", "name": "IT support (chat)",
            "description": "Describe an IT problem in English or Arabic (VPN, mail, printer, passwords, servers...). "
                           "Returns the agent's reply; metadata.ticket_id is set when a ticket was opened.",
            "tags": ["it", "helpdesk", "tickets", "en", "ar"],
            "examples": ["My VPN keeps disconnecting after the update", "الطابعة في الطابق الثاني لا تعمل"],
            "inputModes": modes, "outputModes": modes}],
    }


def request_text(params: dict[str, Any]) -> tuple[dict[str, Any], str]:
    msg = params.get("message")
    if not isinstance(msg, dict):
        raise A2AError(INVALID_PARAMS, "params.message is required")
    if msg.get("role") not in ("user", "ROLE_USER"):
        raise A2AError(INVALID_PARAMS, "message.role must be 'user'")
    parts = msg.get("parts")
    texts = [str(p.get("text", "")) for p in parts if isinstance(p, dict) and "text" in p] \
        if isinstance(parts, list) else []
    text = "\n".join(t for t in texts if t.strip()).strip()
    if not text:
        raise A2AError(INVALID_PARAMS, "message.parts needs at least one non-empty text part")
    return msg, text


def build_router(get_llm: Callable[[Request], Any], get_owner: Callable[[Request], str | None],
                 start_run: Callable[..., Any], tools_for: Callable[..., dict], save_run: Callable[..., Any],
                 request_cls: type, max_steps: int, limits: dict[str, float] | None = None) -> APIRouter:
    router = APIRouter(tags=["a2a"])
    tasks: dict[str, Task] = {}

    def get_task(task_id: Any, owner: str | None) -> Task:
        t = tasks.get(task_id) if isinstance(task_id, str) else None
        if t is None or t.owner != owner:
            raise A2AError(TASK_NOT_FOUND, "Task not found", {"taskId": task_id})
        return t

    async def send(request: Request, params: dict[str, Any], owner: str | None) -> dict[str, Any]:
        msg, text = request_text(params)
        task = None
        if msg.get("taskId"):
            task = get_task(msg["taskId"], owner)
            if task.state != INPUT_REQUIRED:
                raise A2AError(INVALID_PARAMS, f"task is {task.state}: only an input-required task takes more input")
        elif len(tasks) >= MAX_TASKS:  # drop the oldest finished tasks
            for tid in [k for k, t in tasks.items() if t.state in TERMINAL][: MAX_TASKS // 5]:
                del tasks[tid]
        if task is None:
            task = Task(new_id(), msg.get("contextId") or new_id(), owner)
            tasks[task.id] = task
        task.history.append({**msg, "kind": "message", "taskId": task.id, "contextId": task.context_id})

        def finish(state: str, answer: str, **meta: Any) -> dict[str, Any]:
            task.state, task.timestamp = state, datetime.now(UTC).isoformat()
            task.status_message = text_message("agent", answer, task.id, task.context_id)
            task.history.append(task.status_message)
            task.metadata.update(meta)
            return task.wire()

        body = request_cls(message=text[:4000], channel="chat",
                           history=[{"user": u[:4000], "agent": a[:4000]} for u, a in task.turns[-12:]])
        try:
            llm = get_llm(request)
        except HTTPException as e:  # no model configured: a failed task, not a crashed endpoint
            return finish(FAILED, str(e.detail))
        ctx = start_run(body, request, owner)  # demo-mode limits raise HTTPException here, as in /v1/chat
        ctx.session = ctx.session or f"a2a-{task.id}"[:80]  # server-made id: one ticket per category per task
        sessions = request.app.state.sessions
        run = await run_agent(body.message, llm, tools_for(body, request.app.state), ctx, max_steps=max_steps,
                              history=[(t.user, t.agent) for t in body.history], **(limits or {}),
                              save=lambda r: save_run(sessions, body.message, r))
        reply = run.reply
        meta = {"run_id": run.run_id, "ticket_id": reply.ticket_id, "transfer": ctx.transfer,
                "needs_human": reply.needs_human, "language": reply.language,
                "pending_action_ids": ctx.pending_action_ids, "stop_reason": run.stop_reason}
        if run.stop_reason != "final_answer":
            state = FAILED  # the agent did not finish; reply is its safe fallback
        elif not reply.needs_human and reply.answer.rstrip().endswith(("?", "؟")):
            state = INPUT_REQUIRED
        else:
            state = COMPLETED
        task.turns.append((text, reply.answer))
        if state != FAILED:
            task.artifacts = [{"artifactId": new_id(), "name": "reply",
                               "parts": [{"kind": "text", "text": reply.answer}]}]
        return finish(state, reply.answer, **meta)

    async def handle(request: Request, op: str, params: dict[str, Any], owner: str | None) -> Any:
        if op == "send":
            return await send(request, params, owner)
        task = get_task(params.get("id"), owner)
        if op == "cancel":
            if task.state in TERMINAL:
                raise A2AError(TASK_NOT_CANCELABLE, f"Task is already {task.state}")
            task.state = CANCELED
        return task.wire()

    @router.get("/.well-known/agent.json")
    @router.get("/.well-known/agent-card.json")
    async def card(request: Request) -> dict:
        return agent_card(str(request.base_url).rstrip("/") + "/a2a")

    @router.post("/a2a")
    async def rpc(request: Request) -> JSONResponse:
        owner = get_owner(request)  # demo mode: X-Demo-Session required, tasks are the visitor's own

        def err(rid: Any, e: A2AError) -> JSONResponse:
            return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": e.as_dict()})

        try:
            payload = json.loads(await request.body() or b"null")
        except ValueError:
            return err(None, A2AError(PARSE_ERROR, "Parse error"))
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0" or not isinstance(
                payload.get("method"), str):
            rid = payload.get("id") if isinstance(payload, dict) else None
            return err(rid, A2AError(INVALID_REQUEST, "Invalid Request: a JSON-RPC 2.0 object is required"))
        rid, method, params = payload.get("id"), payload["method"], payload.get("params") or {}
        if not isinstance(params, dict):
            return err(rid, A2AError(INVALID_PARAMS, "params must be an object"))
        if method in UNSUPPORTED:
            return err(rid, A2AError(UNSUPPORTED_OPERATION, f"{method} is not supported by this agent"))
        op = METHODS.get(method)
        if op is None:
            return err(rid, A2AError(METHOD_NOT_FOUND, f"Method not found: {method}"))
        try:
            result = await handle(request, op, params, owner)
        except A2AError as e:
            return err(rid, e)
        except HTTPException:
            raise  # 422 / 429 from the demo-mode checks, exactly as /v1/chat answers them
        except Exception as e:
            return err(rid, A2AError(INTERNAL_ERROR, f"Internal error: {type(e).__name__}"))
        return JSONResponse(json.loads(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}, default=str)))

    return router
