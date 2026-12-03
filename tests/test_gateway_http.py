import asyncio

import httpx

from voice_agent import server
from voice_agent.call import EVENTS_KEPT, CallRecord


def get(path: str, client=("127.0.0.1", 50000), headers=None) -> httpx.Response:
    async def go():
        transport = httpx.ASGITransport(app=server.build_http(), client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://gw") as c:
            return await c.get(path, headers=headers)

    return asyncio.run(go())


def fresh(uuid: str) -> CallRecord:
    server.CALLS.clear()
    rec = CallRecord(uuid=uuid)
    rec.turns.append({"caller": "hi", "agent": "hello", "tools": ["search_runbooks"]})
    rec.ev("answered")
    server.remember(rec)
    return rec


def test_call_list_and_next_step_only_from_this_machine():
    fresh("u-1")
    assert get("/calls").json()[0]["uuid"] == "u-1"
    assert get("/calls", client=("::1", 1)).status_code == 200
    assert get("/calls/u-1/next").text == "hangup"
    for kw in ({"client": ("203.0.113.9", 1)}, {"headers": {"X-Forwarded-For": "203.0.113.9"}}):
        assert get("/calls", **kw).status_code == 404
        assert get("/calls/u-1/next", **kw).status_code == 404


def test_one_call_by_its_id_without_events():
    fresh("u-2")
    body = get("/calls/u-2", client=("203.0.113.9", 1), headers={"X-Forwarded-For": "203.0.113.9"}).json()
    assert body["uuid"] == "u-2" and body["turns"][0]["agent"] == "hello" and "events" not in body
    assert body["next_step"] == "hangup" and body["ended"] is None
    assert get("/calls/nope").status_code == 404


def test_events_are_a_ring_buffer_that_keeps_counting():
    rec = fresh("u-3")
    for n in range(EVENTS_KEPT + 99):
        rec.ev("tick", n=n)
    rec.ended = 1.0
    rec.ev("ended", next_step="hangup")
    assert len(rec.events) == EVENTS_KEPT and rec.n_events == EVENTS_KEPT + 101
    body = get(f"/calls/u-3/events?after={EVENTS_KEPT + 97}").json()
    assert [e["i"] for e in body["events"]] == [EVENTS_KEPT + 98, EVENTS_KEPT + 99, EVENTS_KEPT + 100]
    assert body["events"][-1]["kind"] == "ended" and body["ended"] is True
    first = get("/calls/u-3/events").json()["events"][0]
    assert first["i"] == 101  # the oldest events fell off; numbers did not restart
