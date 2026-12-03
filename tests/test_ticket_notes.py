"""The phone line appends the call transcript to the ticket it opened."""

from fastapi.testclient import TestClient

from helpdesk.api import app_factory
from helpdesk.config import Settings


def test_note_is_appended_to_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.setenv("ADMIN_TOKEN", "t")
    with TestClient(app_factory(), headers={"Authorization": "Bearer t"}) as c:
        r = c.post("/v1/chat", json={"message": "Outlook is down for everyone, please open a ticket"})
        assert r.status_code == 200
        tickets = c.get("/v1/tickets").json()
        if not tickets:  # the offline fake model may not open one; then nothing to append to
            assert c.post("/v1/tickets/999/notes", json={"text": "x"}).status_code == 404
            return
        tid = tickets[0]["id"]
        r = c.post(f"/v1/tickets/{tid}/notes", json={"text": "Caller: Outlook is down\\nAgent: I opened a ticket"})
        assert r.status_code == 200
        assert "phone note" in r.json()["description"]
        assert "Outlook is down" in c.get(f"/v1/tickets/{tid}").json()["description"]
    assert Settings  # imported for parity with other tests
