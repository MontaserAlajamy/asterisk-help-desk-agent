"""The ElevenLabs-free speech engines: an audio LLM for listening, Edge voices for speaking. No network."""

import json

import pytest

from voice_agent import speech
from voice_agent.speech import EdgeSpeaker, LLMListener, make_listener, make_speaker, parse_transcript


class FakeResponse:
    def __init__(self, content: str, status: int = 200) -> None:
        self.content, self.status = content, status

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def json(self) -> dict:
        return {"choices": [{"message": {"content": self.content}}]}


class FakeClient:
    def __init__(self, replies: dict) -> None:
        self.replies, self.calls = replies, []

    def post(self, url, headers, json):  # noqa: A002 - same name as httpx
        self.calls.append((url, headers, json))
        return self.replies[json["model"]]


def listener(monkeypatch, replies: dict, models: str = "a,b") -> LLMListener:
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("STT_MODEL", models)
    lis = LLMListener()
    lis.client = FakeClient(replies)
    return lis


def test_parse_transcript_reads_fenced_json_and_plain_text():
    assert parse_transcript('```json\n{"text": "hi", "language": "en"}\n```') == {"text": "hi", "language": "en"}
    assert parse_transcript("hello there") == {"text": "hello there", "language": ""}
    assert parse_transcript('{"text": null}') == {"text": "", "language": ""}


def test_llm_listener_sends_wav_audio_and_reads_arabic(monkeypatch):
    lis = listener(monkeypatch, {"a": FakeResponse(json.dumps({"text": "الـ VPN ما يشتغل", "language": "ar"}))})
    heard = lis.hear(b"\x00\x00" * 8000)
    assert heard.text == "الـ VPN ما يشتغل" and heard.language == "ar" and heard.seconds == 1.0
    url, headers, body = lis.client.calls[0]
    assert url.endswith("/chat/completions") and headers["Authorization"] == "Bearer k"
    part = body["messages"][1]["content"][0]
    assert part["type"] == "input_audio" and part["input_audio"]["format"] == "wav"


def test_llm_listener_tries_the_next_model_then_drops_sound_tags(monkeypatch):
    lis = listener(monkeypatch, {"a": FakeResponse("", 404),
                                 "b": FakeResponse('{"text": "[music] my Outlook (cough) is down", "language": "en"}')})
    heard = lis.hear(b"\x00\x00" * 800)
    assert [c[2]["model"] for c in lis.client.calls] == ["a", "b"]
    assert heard.text == "my Outlook is down" and heard.language == "en"


def test_llm_listener_falls_back_to_local_whisper(monkeypatch):
    lis = listener(monkeypatch, {"a": FakeResponse("", 500)}, models="a")

    class Local:
        def hear(self, pcm):
            return speech.Heard(text="local", language="en", seconds=0.1)

    lis._local = Local()
    assert lis.hear(b"\x00\x00").text == "local"


def test_engines_are_picked_from_the_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("STT_ENGINE", "llm")
    monkeypatch.setenv("TTS_ENGINE", "edge")
    monkeypatch.setenv("VOICE_MODELS", "/tmp")
    assert isinstance(make_listener(), LLMListener)
    assert isinstance(make_speaker(), EdgeSpeaker)


def test_edge_speaker_falls_back_to_piper_and_skips_empty_text(monkeypatch, tmp_path):
    monkeypatch.setattr(speech, "MODELS", tmp_path)

    class Piper:
        def say(self, text, language):
            return b"piper"

    sp = EdgeSpeaker(fallback=Piper())

    async def broken(text, voice):
        raise OSError("offline")

    sp._mp3 = broken
    assert sp.say("Hello", "en") == b"piper"
    assert sp.say("**", "en") == b""


@pytest.mark.parametrize("lang,voice", [("ar", "ar-AE-HamdanNeural"), ("en", "en-US-AndrewNeural"),
                                        ("fr", "en-US-AndrewNeural")])
def test_edge_speaker_picks_a_voice_per_language_and_caches(monkeypatch, tmp_path, lang, voice):
    monkeypatch.setattr(speech, "MODELS", tmp_path)
    sp = EdgeSpeaker()
    used = []

    async def fake_mp3(text, v):
        used.append(v)
        return b"mp3"

    sp._mp3 = fake_mp3
    monkeypatch.setattr(speech.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": b"\x01\x00"})())
    assert sp.say("Hi there", lang, cache=True) == b"\x01\x00"
    assert sp.say("Hi there", lang, cache=True) == b"\x01\x00"
    assert used == [voice]  # the second call came from the disk cache
