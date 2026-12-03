"""Call.run() over a fake AudioSocket: frames in through a StreamReader, frames out through a recording writer."""

import asyncio
import uuid as uuidlib

import pytest

from voice_agent import audiosocket as aso
from voice_agent import call as callmod
from voice_agent.brain import Reply
from voice_agent.call import Call, Segmenter
from voice_agent.speech import Heard

SILENT = b"\0" * aso.FRAME_BYTES
LONG = {"explain": 0x09, "engineers": 0x07}  # a sentence with this word is 60 frames (1.2 s) of this byte
HEARD = {1: "my vpn is broken", 2: "", 3: "actually it is the printer", 4: "can I talk to a person",
         5: "and my mouse too"}


class FakeVad:
    def is_speech(self, frame: bytes, rate: int) -> bool:
        return any(frame)


class Writer:
    def __init__(self):
        self.msgs: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.msgs.append(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    def frames(self, tag: int) -> int:
        return sum(1 for m in self.msgs if m[0] == aso.KIND_AUDIO and m[3] == tag)


class Speaker:
    def say(self, text: str, language: str, cache: bool = False) -> bytes:
        for word, tag in LONG.items():
            if word in text:
                return bytes([tag]) * aso.FRAME_BYTES * 60
        return b"\x01" * aso.FRAME_BYTES * 2


class Listener:
    def hear(self, pcm: bytes) -> Heard:
        code = next(b for b in pcm if b)
        return Heard(text=HEARD[code], language="en", seconds=len(pcm) / 16000)


class Brain:
    """Answers from a list; a step may be a coroutine function run before answering (to hold or act)."""

    def __init__(self, *answers):
        self.answers, self.asked, self.started, self.cancelled = list(answers), [], asyncio.Event(), False
        self.call: Call | None = None

    async def reply(self, history, said, session, call_id=""):
        self.asked.append(said)
        self.started.set()
        step = self.answers.pop(0)
        try:
            if callable(step):
                step = await step(self.call)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return Reply(text=step, language="en", needs_human=False, ticket_id=None)

    async def add_note(self, *a, **k):
        return None


class Line:
    def __init__(self, brain: Brain):
        self.reader, self.writer, self.brain = asyncio.StreamReader(), Writer(), brain
        self.call = Call(self.reader, self.writer, Listener(), Speaker(), brain, lambda rec: None)
        brain.call = self.call
        self.reader.feed_data(aso.pack(aso.KIND_UUID, aso.uuid_payload(str(uuidlib.uuid4()))))
        self.task = asyncio.create_task(self.call.run())

    def speak(self, code: int, voiced: int = 10) -> None:
        for frame in [bytes([code]) * aso.FRAME_BYTES] * voiced + [SILENT] * 30:
            self.reader.feed_data(aso.pack(aso.KIND_AUDIO, frame))

    def hang_up(self) -> None:
        self.reader.feed_data(aso.pack(aso.KIND_HANGUP))

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.call.rec.events] if self.call.rec else []

    async def until(self, cond, timeout: float = 5.0) -> None:
        async with asyncio.timeout(timeout):
            while not cond():
                await asyncio.sleep(0.01)

    async def greeted(self) -> None:
        await self.until(lambda: self.kinds().count("spoken") >= 2)

    async def end(self):
        self.hang_up()
        async with asyncio.timeout(10):
            return await self.task


@pytest.fixture(autouse=True)
def fake_vad(monkeypatch):
    monkeypatch.setattr(callmod, "Segmenter", lambda: Segmenter(vad=FakeVad()))


def test_a_short_sound_over_the_voice_is_ignored_without_a_pause():
    async def go():
        line = Line(Brain("Let me explain the fix."))
        await line.greeted()
        line.speak(1)
        await line.until(lambda: line.writer.frames(0x09) >= 5)
        line.speak(2)  # a cough (200 ms) over the answer
        await line.until(lambda: "noise_ignored" in line.kinds())
        await line.until(lambda: line.writer.frames(0x09) == 60)
        rec = await line.end()
        return line, rec

    line, rec = asyncio.run(go())
    kinds = line.kinds()
    assert "paused" not in kinds and "barge_in" not in kinds
    assert kinds.count("transcribing") == 1  # only the real question, the cough was never sent to speech to text
    assert rec.next_step == "hangup" and line.writer.msgs[-1][0] == aso.KIND_HANGUP


def test_long_noise_pauses_the_voice_and_it_resumes_to_the_end():
    async def go():
        line = Line(Brain("Let me explain the fix."))
        await line.greeted()
        line.speak(1)
        await line.until(lambda: line.writer.frames(0x09) >= 5)
        line.speak(2, voiced=30)  # 600 ms of sound with no words
        await line.until(lambda: "resumed" in line.kinds())
        await line.until(lambda: line.writer.frames(0x09) == 60)
        rec = await line.end()
        return line, rec

    line, rec = asyncio.run(go())
    kinds = line.kinds()
    assert kinds.index("paused") < kinds.index("resumed") and "barge_in" not in kinds
    assert rec.next_step == "hangup" and line.writer.msgs[-1][0] == aso.KIND_HANGUP


def test_real_words_stop_the_voice():
    async def go():
        line = Line(Brain("Let me explain the fix.", "Okay, the printer."))
        await line.greeted()
        line.speak(1)
        await line.until(lambda: line.writer.frames(0x09) >= 5)
        line.speak(3, voiced=30)  # real words, longer than a cough
        await line.until(lambda: len(line.brain.asked) == 2 and line.kinds().count("reply") == 2)
        played = line.writer.frames(0x09)
        await line.end()
        return line, played

    line, played = asyncio.run(go())
    assert "barge_in" in line.kinds() and played < 60
    assert line.brain.asked == ["my vpn is broken", "actually it is the printer"]


def test_transfer_line_is_not_cut_by_a_sound():
    async def go():
        line = Line(Brain())
        await line.greeted()
        line.speak(4)
        await line.until(lambda: line.writer.frames(0x07) >= 5)
        line.speak(2, voiced=30)  # a long sound while the caller is being put through
        async with asyncio.timeout(10):
            rec = await line.task  # the gateway ends the AI leg itself
        return line, rec

    line, rec = asyncio.run(go())
    kinds = line.kinds()
    assert rec.next_step == "queue" and line.writer.frames(0x07) == 60
    assert "paused" not in kinds[kinds.index("transfer"):]
    assert line.writer.msgs[-1][0] == aso.KIND_HANGUP and kinds[-1] == "ended"


def test_hang_up_while_thinking_cancels_the_brain():
    async def forever(call):
        await asyncio.Event().wait()

    async def go():
        line = Line(Brain(forever))
        await line.greeted()
        line.speak(1)
        await line.brain.started.wait()
        rec = await line.end()
        return line, rec

    line, rec = asyncio.run(go())
    assert line.brain.cancelled and "reply" not in line.kinds()
    assert rec.next_step == "hangup" and rec.turns == []


def test_words_after_a_ticket_was_opened_become_the_next_turn():
    release = asyncio.Event
    state = {}

    async def opens_ticket(call):
        call.rec.ev("tool", name="create_ticket", ok=True)
        state["acted"].set()
        await state["release"].wait()
        return "I opened ticket 7."

    async def go():
        state["acted"], state["release"] = release(), release()
        line = Line(Brain(opens_ticket, "Sure, the mouse."))
        await line.greeted()
        line.speak(1)
        await state["acted"].wait()
        line.speak(5)  # the caller goes on talking after the ticket exists
        await line.until(lambda: isinstance(line.call.carry, Heard))
        state["release"].set()
        await line.until(lambda: line.kinds().count("reply") == 2)
        await line.end()
        return line

    line = asyncio.run(go())
    assert line.brain.asked == ["my vpn is broken", "and my mouse too"]  # not asked again with both parts
    assert not any(e.get("merged") for e in line.call.rec.events)
    assert [t["agent"] for t in line.call.rec.turns] == ["I opened ticket 7.", "Sure, the mouse."]


def test_a_silent_connection_is_dropped(monkeypatch):
    monkeypatch.setattr(callmod, "FIRST_READ_S", 0.05)

    async def go():
        call = Call(asyncio.StreamReader(), Writer(), Listener(), Speaker(), Brain(), lambda rec: None)
        return await call.run()

    rec = asyncio.run(go())
    assert rec.uuid == "unknown" and rec.ended is not None
