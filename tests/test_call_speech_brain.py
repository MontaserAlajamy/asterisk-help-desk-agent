import pytest

from voice_agent.brain import Brain, Turn
from voice_agent.call import is_closing
from voice_agent.speech import clean_for_speech, sentences


@pytest.mark.parametrize("text", [
    "Thanks, bye.", "Okay, thank you so much, bye.", "Thank you!", "That's all, thanks.", "ok bye",
    "شكراً، مع السلامة", "شكرا يعطيك العافية", "تمام شكراً، تسلم", "خلاص مشكور",
])
def test_is_closing_true(text):
    assert is_closing(text)


@pytest.mark.parametrize("text", [
    "", "   ", "Thanks, but my VPN still fails.", "Thanks. Can you open a ticket?", "Thank you, one more question",
    "Thanks, bye, and the printer is jammed again today", "شكراً بس الطابعة ما زالت خربانة", "ممكن تفتح لي تذكرة؟",
])
def test_is_closing_false(text):
    assert not is_closing(text)


def test_is_closing_long_goodbye_over_seven_words_goes_to_the_model():
    assert not is_closing("okay okay thanks thanks bye bye bye bye")


def test_sentences_split_english_and_arabic():
    assert sentences("Got it. Is the VPN on? Great!") == ["Got it.", "Is the VPN on?", "Great!"]
    assert sentences("تمام. ممكن تعيد؟ شكراً!") == ["تمام.", "ممكن تعيد؟", "شكراً!"]


def test_sentences_empty_and_single():
    assert sentences("") == []
    assert sentences("  ") == []
    assert sentences("One sentence only") == ["One sentence only"]


def test_sentences_do_not_split_inside_numbers_or_words():
    assert sentences("Your ticket is 4.5 hours old") == ["Your ticket is 4.5 hours old"]


def test_clean_for_speech_strips_markup_and_urls():
    raw = "**Open** `Settings` > see https://example.com/help now\n- first step\n• second step"
    out = clean_for_speech(raw)
    assert "http" not in out and "*" not in out and "`" not in out and ">" not in out
    assert "first step second step" in out
    assert "  " not in out


def test_clean_for_speech_keeps_arabic():
    assert clean_for_speech("**تمام** يا  أخي") == "تمام يا أخي"


def test_payload_is_a_voice_turn_with_no_history():
    out = Brain.payload([], "My VPN is down")
    assert out == {"message": "My VPN is down", "channel": "voice", "history": []}


def test_payload_keeps_only_last_eight_turns_in_order():
    history = [Turn(caller=f"c{i}", agent=f"a{i}") for i in range(10)]
    out = Brain.payload(history, "now")
    assert [t["user"] for t in out["history"]] == [f"c{i}" for i in range(2, 10)]
    assert out["history"][-1] == {"user": "c9", "agent": "a9"}


def test_payload_length_caps():
    history = [Turn(caller="x" * 5000, agent="y" * 5000)]
    out = Brain.payload(history, "z" * 5000)
    assert len(out["message"]) == 4000
    assert len(out["history"][0]["user"]) == 4000 and len(out["history"][0]["agent"]) == 4000


def test_brain_headers_carry_the_session_and_never_spoof_the_client_address():
    from voice_agent.brain import Brain

    assert Brain(base_url="http://agent.test", gateway_key="").headers("abc12345") == {"X-Demo-Session": "abc12345"}
    h = Brain(base_url="http://agent.test", gateway_key="k1").headers("abc12345")
    assert h == {"X-Demo-Session": "abc12345", "X-Gateway-Key": "k1"} and "X-Forwarded-For" not in h


def test_brain_sends_the_gateway_key_and_call_id():
    import asyncio

    import httpx

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, json={"reply": {"answer": "hi", "language": "en"}, "steps": []})

    async def go():
        brain = Brain(base_url="http://agent.test", gateway_key="k3y")
        brain.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        await brain.reply([], "hello", session="call-x", call_id="u-1")
        await brain.close()

    asyncio.run(go())
    assert seen[0]["x-gateway-key"] == "k3y" and seen[0]["x-call-id"] == "u-1"
    assert seen[0]["x-demo-session"] == "call-x"


def test_scribe_retries_as_english_when_it_hears_another_language(monkeypatch):
    import httpx

    from voice_agent.speech import ScribeListener

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        forced = b'name="language_code"' in request.content
        asked.append(forced)
        body = {"text": "Yeah.", "language_code": "eng"} if forced else {"text": "हाँ।", "language_code": "hin"}
        return httpx.Response(200, json=body)

    lis = ScribeListener()
    lis.client = httpx.Client(transport=httpx.MockTransport(handler))
    heard = lis.hear(b"\x00\x00" * 800)
    assert asked == [False, True]
    assert heard.text == "Yeah." and heard.language == "en"


def test_call_record_events_are_numbered_in_order():
    from voice_agent.call import CallRecord

    rec = CallRecord(uuid="u1")
    rec.ev("answered")
    rec.ev("heard", text="hello", stt_s=0.4)
    assert [e["i"] for e in rec.events] == [0, 1]
    assert rec.events[1]["kind"] == "heard" and rec.events[1]["text"] == "hello" and rec.events[1]["t"] >= 0


def test_events_endpoint_returns_only_new_events():
    from fastapi.testclient import TestClient

    from voice_agent import server
    from voice_agent.call import CallRecord

    rec = CallRecord(uuid="live-1")
    for k in ("answered", "speech_start", "speech_end"):
        rec.ev(k)
    server.remember(rec)
    c = TestClient(server.build_http())
    body = c.get("/calls/live-1/events", params={"after": 0}).json()
    assert [e["kind"] for e in body["events"]] == ["speech_start", "speech_end"] and body["ended"] is False
    assert "events" not in c.get("/calls/live-1").json()
    assert c.get("/calls/nope/events").status_code == 404


def test_scribe_drops_sound_tags(monkeypatch):
    import httpx

    from voice_agent.speech import ScribeListener

    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    lis = ScribeListener()
    lis.client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"text": "[ticking clock] (music)", "language_code": "eng"})))
    assert lis.hear(b"\x00\x00" * 800).text == ""


def _bare_call():
    import asyncio

    from voice_agent.call import Call, CallRecord
    from voice_agent.speech import Heard

    class Brain:
        def __init__(self):
            self.asked = []

        async def reply(self, history, said, session, call_id=""):
            self.asked.append(said)
            await asyncio.sleep(0.3)
            from voice_agent.brain import Reply
            return Reply(text="ok", language="en", needs_human=False, ticket_id=None)

    call = Call(None, None, None, None, Brain(), lambda rec: None)
    call.rec = CallRecord(uuid="t")
    texts = {b"a": "connected to", b"n": ""}

    async def hear(pcm):
        return Heard(text=texts[pcm], language="en", seconds=0.5)

    async def say(*a, **k):
        return None

    call.hear, call.say = hear, say
    return call


def test_think_joins_a_sentence_the_caller_finishes_after_a_pause():
    import asyncio

    async def go():
        call = _bare_call()
        task = asyncio.create_task(call.think("yes it's", 0.0))
        await asyncio.sleep(0.05)
        call.utterances.put_nowait(b"a")  # the caller goes on talking while the agent thinks
        reply, said = await task
        return call, reply, said

    call, reply, said = asyncio.run(go())
    assert said == "yes it's connected to" and call.brain.asked[-1] == said and reply.text == "ok"
    assert any(e["kind"] == "heard" and e.get("merged") for e in call.rec.events)


def test_noise_while_thinking_does_not_restart_the_agent():
    import asyncio

    async def go():
        call = _bare_call()
        task = asyncio.create_task(call.think("printer jam", 0.0))
        await asyncio.sleep(0.05)
        call.utterances.put_nowait(b"n")  # a cough
        return call, await task

    call, (reply, said) = asyncio.run(go())
    assert said == "printer jam" and call.brain.asked == ["printer jam"]


def test_noise_resumes_the_voice_and_words_stop_it():
    call = _bare_call()
    call.playback += b"\x01" * 640
    call.paused = True
    call.resume_voice()
    assert not call.paused and call.playback and call.rec.events[-1]["kind"] == "resumed"
    call.paused = True
    call.stop_voice()
    assert not call.playback and call.voice_gen == 1 and call.rec.events[-1]["kind"] == "barge_in"


def test_filler_says_what_is_happening_and_varies():
    from voice_agent.call import filler_line

    assert filler_line("en", [{"name": "search_runbooks"}], 0) == "Let me look that up in our guides."
    assert filler_line("en", [{"name": "search_runbooks"}, {"name": "check_service", "svc": "mail"}], 0) == \
        "I'm checking the mail server right now."
    assert "الإيميل" in filler_line("ar", [{"name": "check_service", "svc": "mail"}], 0)
    generic = {filler_line("en", [], n) for n in range(3)}
    assert len(generic) == 3 and "Okay, one sec, let me check that." not in generic
