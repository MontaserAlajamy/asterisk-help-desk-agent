"""The tiny A2A client against the app itself (ASGI/TestClient transport, no network)."""

from fastapi.testclient import TestClient

from helpdesk.a2a_client import A2AClient, hand_over
from helpdesk.api import create_app
from helpdesk.config import Settings

AUTH = {"Authorization": "Bearer t"}  # ADMIN_TOKEN of these test apps


def test_client_discovers_card_and_hands_over(tmp_path):
    settings = Settings(admin_token="t", database_url=f"sqlite+aiosqlite:///{tmp_path}/cl.db", llm_provider="fake")
    with TestClient(create_app(settings), headers=AUTH) as tc:
        client = A2AClient("http://testserver", http=tc)
        card = client.card()
        assert card["skills"][0]["id"] == "it-support"
        out = hand_over(client, "The registrar's portal login fails for the whole team")
        assert out["state"] == "completed" and out["ticket_id"] == 1 and out["text"]
