"""A2A: agent card, JSON-RPC message/send + tasks/get, errors, demo limits. LLM_PROVIDER=fake, no network."""

from __future__ import annotations

from fastapi.testclient import TestClient

from helpdesk.api import RateLimiter, create_app
from helpdesk.config import Settings

AUTH = {"Authorization": "Bearer t"}  # ADMIN_TOKEN of these test apps


def make(tmp_path, demo=False, limiter=None) -> TestClient:
    settings = Settings(admin_token="t", database_url=f"sqlite+aiosqlite:///{tmp_path}/a2a.db", llm_provider="fake",
                        demo_mode=demo,
                        services={"mail": "tcp://127.0.0.1:1"})
    return TestClient(create_app(settings, limiter=limiter), headers=AUTH)


def send(c, text="my printer is jammed and I need help", method="message/send", headers=None, **msg):
    message = {"role": "user", "messageId": "m1", "parts": [{"kind": "text", "text": text}], **msg}
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"message": message}}
    return c.post("/a2a", json=body, headers=headers or {})


def test_agent_card(tmp_path):
    with make(tmp_path) as c:
        for path in ("/.well-known/agent.json", "/.well-known/agent-card.json"):
            card = c.get(path).json()
            assert card["name"] and card["description"] and card["url"].endswith("/a2a")
            assert card["defaultInputModes"] == ["text/plain"] and card["defaultOutputModes"] == ["text/plain"]
            assert card["capabilities"]["streaming"] is False
            skill = card["skills"][0]
            assert skill["id"] == "it-support" and {"en", "ar"} <= set(skill["tags"])
            assert skill["inputModes"] == ["text/plain"]


def test_message_send_completes_and_tasks_get_returns_it(tmp_path):
    with make(tmp_path) as c:
        r = send(c).json()
        task = r["result"]
        assert r["jsonrpc"] == "2.0" and r["id"] == 1
        assert task["kind"] == "task" and task["status"]["state"] == "completed"
        text = task["artifacts"][0]["parts"][0]["text"]
        assert "ticket" in text.lower()
        assert task["status"]["message"]["parts"][0]["text"] == text
        assert task["metadata"]["ticket_id"] == 1 and task["metadata"]["transfer"] is False
        got = c.post("/a2a", json={"jsonrpc": "2.0", "id": "g", "method": "tasks/get",
                                   "params": {"id": task["id"]}}).json()["result"]
        assert got["id"] == task["id"] and got["status"]["state"] == "completed"
        assert c.get("/v1/tickets/1").json()["status"] == "open"  # same path as /v1/chat: a real ticket exists


def test_arabic_message_gets_arabic_reply(tmp_path):
    with make(tmp_path) as c:
        task = send(c, "الطابعة لا تعمل وأحتاج مساعدة").json()["result"]
    assert task["status"]["state"] == "completed"
    assert "تذكرة" in task["artifacts"][0]["parts"][0]["text"]


def test_errors(tmp_path):
    with make(tmp_path) as c:
        assert send(c, method="nope/never").json()["error"]["code"] == -32601
        assert c.post("/a2a", content=b"{not json").json()["error"]["code"] == -32700
        assert c.post("/a2a", json={"id": 1, "method": "message/send"}).json()["error"]["code"] == -32600
        no_msg = c.post("/a2a", json={"jsonrpc": "2.0", "id": 2, "method": "message/send", "params": {}}).json()
        assert no_msg["error"]["code"] == -32602
        no_text = c.post("/a2a", json={"jsonrpc": "2.0", "id": 3, "method": "message/send", "params": {
            "message": {"role": "user", "messageId": "x", "parts": [{"kind": "data", "data": {}}]}}}).json()
        assert no_text["error"]["code"] == -32602
        missing = c.post("/a2a", json={"jsonrpc": "2.0", "id": 4, "method": "tasks/get",
                                       "params": {"id": "nope"}}).json()
        assert missing["error"]["code"] == -32001
        assert send(c, method="message/stream").json()["error"]["code"] == -32004


def test_unconfigured_llm_is_failed_task_not_a_crash(tmp_path):
    settings = Settings(admin_token="t", database_url=f"sqlite+aiosqlite:///{tmp_path}/x.db", llm_provider="anthropic",
                        llm_model="")
    with TestClient(create_app(settings), headers=AUTH) as c:
        r = send(c).json()
    assert r["result"]["status"]["state"] == "failed"


def test_demo_mode_requires_session_and_rate_limits(tmp_path):
    lim = RateLimiter(per_ip=1)
    with make(tmp_path, demo=True, limiter=lim) as c:
        assert send(c).status_code == 400  # no X-Demo-Session
        h = {"X-Demo-Session": "visitor-aaaa"}
        assert send(c, headers=h).json()["result"]["status"]["state"] == "completed"
        assert send(c, headers=h).status_code == 429
        # the visitor's tasks and tickets stay theirs
        assert c.get("/v1/tickets", headers={"X-Demo-Session": "visitor-bbbb"}).json() == []


def test_input_required_continues_with_the_same_task_id(tmp_path):
    from conftest import call, respond
    from helpdesk.llm import ScriptedLLM

    asks = respond(call("final_answer", 0, answer="Which floor is the printer on?", language="en", needs_human=False))
    done = respond(call("final_answer", 1, answer="Thanks, floor 2 noted.", language="en", needs_human=False))
    settings = Settings(admin_token="t", database_url=f"sqlite+aiosqlite:///{tmp_path}/ir.db")
    with TestClient(create_app(settings, llm=ScriptedLLM([asks, done])), headers=AUTH) as c:
        t1 = send(c, "printer broken").json()["result"]
        assert t1["status"]["state"] == "input-required"
        t2 = send(c, "floor 2", taskId=t1["id"], contextId=t1["contextId"]).json()["result"]
        assert t2["id"] == t1["id"] and t2["status"]["state"] == "completed"
        assert len(t2["history"]) >= 4
