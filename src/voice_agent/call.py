"""One phone call: listen with a voice-activity detector, think with the Helpdesk, speak with Piper.

The caller can interrupt (barge-in): as soon as they start speaking, playback stops. A short filler line covers
slow thinking. When the Helpdesk says a person must act, the call is handed to the engineers' queue.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field

import webrtcvad

from . import audiosocket as aso
from .brain import Brain, Turn
from .speech import Heard, Listener, sentences

GREETING = {"en": "Hi, you've reached IT support. This call may be recorded. How can I help you today?",
            "ar": "ترى المكالمة ممكن تنسجل. وإذا تحب نتكلم عربي، تفضّل."}
FILLER = {"en": "Okay, one sec, let me check that.", "ar": "تمام، لحظة خلني أشيك."}
# A filler line only when the agent is slow, and it says what is really happening (from the live tool events),
# so the caller never hears the same "one sec" on every turn.
FILLER_AFTER_S = 2.6       # most answers come in 2-3 s: say nothing for those
FILLER_AGAIN_AFTER_S = 4.5  # the turn before had a filler: wait longer before another one
FILLERS = {
    "create_ticket": {"en": "I'm opening a ticket for you now.", "ar": "تمام، أفتح لك تذكرة الحين."},
    "check_service": {"en": "I'm checking the {svc} right now.", "ar": "لحظة، أتأكد من {svc} الحين."},
    "search_runbooks": {"en": "Let me look that up in our guides.", "ar": "خلني أشوف في الأدلة عندنا."},
}
GENERIC_FILLERS = {"en": ["Mm-hm, one moment.", "Sure, let me see.", "Okay, give me a second."],
                   "ar": ["لحظة بس.", "تمام، خلني أشوف.", "أوكي، ثواني بس."]}
SERVICE_NAMES = {"en": {"mail": "mail server", "pbx": "phone system", "intranet": "intranet"},
                 "ar": {"mail": "الإيميل", "pbx": "نظام الهاتف", "intranet": "الإنترانت"}}


def filler_line(language: str, tools: list[dict], turn_no: int) -> str:
    """The line to say while the agent works: the latest real step if there is one, else a short varied one."""
    lang = language if language in ("en", "ar") else "en"
    for t in reversed(tools):
        line = FILLERS.get(t.get("name", ""), {}).get(lang)
        if line:
            svc = SERVICE_NAMES[lang].get(t.get("svc") or "", "service" if lang == "en" else "الخدمة")
            return line.format(svc=svc)
    pool = GENERIC_FILLERS[lang]
    return pool[turn_no % len(pool)]
TRANSFER = {"en": "Alright, I'm putting you through to one of our engineers now. Please stay on the line.",
            "ar": "تمام، بحوّلك الحين لواحد من المهندسين. خلك على الخط لو سمحت."}
TRANSFER_AFTER = {"en": "I'm putting you through to one of our engineers now. Please stay on the line.",
                  "ar": "بحوّلك الحين لواحد من المهندسين. خلك على الخط لو سمحت."}  # follows an answer: no second "okay"
GOODBYE = {"en": "You're welcome! Have a great day.", "ar": "العفو، يومك سعيد!"}
CLOSING_WORDS = {"ok", "okay", "thanks", "thank", "you", "very", "much", "so", "bye", "goodbye", "that's", "thats",
                 "all", "cheers", "great", "شكرا", "شكراً", "مشكور", "يعطيك", "العافية", "مع", "السلامة", "خلاص", "تسلم",
                 "تمام", "الله", "يسلمك", "باي", "a", "lot", "alot", "again", "have", "nice", "day", "good"}


def wants_human(text: str) -> bool:
    """Whole words only ("personal" is not "person"); Arabic words may carry a prefix like لـ / بـ / الـ."""
    tokens = re.findall(r"[\w']+", re.sub(r"[،؟؛]", " ", text.lower()))
    human = set(HUMAN_WORDS)
    return any(t in human or t[1:] in human or (t.startswith("ال") and t[2:] in human) or
               (t.startswith("لل") and t[2:] in human) for t in tokens)


def is_closing(text: str) -> bool:
    """Only thanks/goodbye words (no question, no new problem): the call can end without a model call."""
    text = re.sub(r"[،؟؛]", " ", text.lower())  # Arabic comma, question mark, semicolon
    words = re.sub(r"[^\w\s'\u0600-\u06FF]", " ", text).split()
    return 0 < len(words) <= 7 and all(w in CLOSING_WORDS for w in words)


NOT_HEARD = {"en": "Sorry, I didn't quite catch that. Could you say it again?",
             "ar": "معليش، ما سمعتك زين. ممكن تعيد؟"}
log = logging.getLogger("voice-agent")
HUMAN_WORDS = ("human", "agent", "engineer", "person", "operator", "موظف", "مهندس", "شخص", "انسان", "إنسان")


@dataclass
class Segmenter:
    """Cuts the caller's audio into utterances: speech starts after 3 voiced frames of 5, ends after 700 ms quiet."""

    vad: webrtcvad.Vad = field(default_factory=lambda: webrtcvad.Vad(2))
    end_silence_frames: int = 28  # 560 ms
    max_frames: int = 750  # 15 s
    preroll: collections.deque = field(default_factory=lambda: collections.deque(maxlen=10))
    window: collections.deque = field(default_factory=lambda: collections.deque(maxlen=5))
    speaking: bool = False
    frames: list[bytes] = field(default_factory=list)
    quiet: int = 0
    voiced: int = 0       # voiced frames in the current utterance
    last_voiced: int = 0  # voiced frames of the utterance just finished

    def feed(self, frame: bytes) -> tuple[bool, bytes | None]:
        """Returns (speech_started_now, finished_utterance_or_None)."""
        if len(frame) != aso.FRAME_BYTES:
            return False, None
        voiced = self.vad.is_speech(frame, aso.SAMPLE_RATE)
        self.window.append(voiced)
        if not self.speaking:
            self.preroll.append(frame)
            if sum(self.window) >= 3:
                self.speaking, self.frames, self.quiet = True, list(self.preroll), 0
                self.voiced = sum(self.window)
                return True, None
            return False, None
        self.frames.append(frame)
        self.voiced += voiced
        self.quiet = 0 if voiced else self.quiet + 1
        if self.quiet >= self.end_silence_frames or len(self.frames) >= self.max_frames:
            done = b"".join(self.frames[: len(self.frames) - self.quiet + 5])
            self.last_voiced, self.voiced = self.voiced, 0
            self.speaking, self.frames, self.quiet = False, [], 0
            self.preroll.clear()
            self.window.clear()
            return False, done
        return False, None


FIRST_READ_S = 5.0       # Asterisk sends the call id at once: a silent connection is dropped
BRAIN_DEADLINE_S = 20.0  # a turn with no answer by then goes to the engineers
DRAIN_S = 8.0            # the last line may finish playing before the hang-up is sent
MERGES = 2               # the caller may go on talking twice while the agent thinks; then the words wait a turn
SIDE_EFFECT_TOOLS = {"create_ticket", "restart_service"}  # once one ran, the answer is kept, never asked again
EVENTS_KEPT = 600
# While the agent speaks, a sound only pauses it after this much voiced audio (400 ms). Shorter sounds over its voice
# (a cough, a click, its own echo, "mm-hm") are dropped without pausing or transcribing, so the voice never stutters.
BARGE_IN_FRAMES = 20
_NO_CARRY = object()     # "nothing carried" (a carried None means the caller hung up)
_BACKGROUND: set[asyncio.Task] = set()  # keeps fire-and-forget tasks alive until they finish


def spawn(coro: Coroutine) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def _settle(task: asyncio.Task):
    """Wait for a task that may have been cancelled; its result or None. Our own cancellation still goes through."""
    try:
        return await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
    except Exception:
        pass
    return None


@dataclass
class CallRecord:
    uuid: str
    started: float = field(default_factory=time.time)
    language: str = "en"
    turns: list[dict] = field(default_factory=list)
    next_step: str = "hangup"  # what the dialplan does after the AI leg: "hangup" or "queue"
    ticket_id: int | None = None
    ended: float | None = None
    # what is happening now, for the live diagram: the last EVENTS_KEPT, numbered from the start of the call
    events: collections.deque = field(default_factory=lambda: collections.deque(maxlen=EVENTS_KEPT))
    n_events: int = 0

    def ev(self, kind: str, **data) -> int:
        """Record one live event (caller speaks, heard, thinking, tool, reply, speaking...); returns its number."""
        i = self.n_events
        self.n_events += 1
        self.events.append({"i": i, "t": round(time.time() - self.started, 2), "kind": kind, **data})
        return i

    def summary(self) -> dict:
        """The record without its events, as plain data (copied, so it can be sent while the call goes on)."""
        return {"uuid": self.uuid, "started": self.started, "language": self.language,
                "turns": [dict(t, tools=list(t.get("tools") or [])) for t in self.turns],
                "next_step": self.next_step, "ticket_id": self.ticket_id, "ended": self.ended}


class Call:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, listener: Listener,
                 speaker, brain: Brain, on_record: Callable[[CallRecord], None]):
        self.reader, self.writer = reader, writer
        self.listener, self.speaker, self.brain = listener, speaker, brain
        self.on_record = on_record
        self.utterances: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.playback = bytearray()
        self.playing = asyncio.Event()
        self.closed = False
        self.history: list[Turn] = []
        self.rec: CallRecord | None = None
        # Barge-in in two steps: when the caller makes a sound the voice PAUSES (audio kept); only real words stop
        # it. A cough, a click or a clock resumes the sentence where it stopped.
        self.paused = False
        self.locked = False  # a final line (transfer, goodbye) is playing: no pausing
        self.voice_gen = 0  # bumped when a reply is abandoned, so a sentence still being made is not queued
        self.carry: object = _NO_CARRY  # taken from the queue but not used yet: audio, Heard words, or None
        self.filler_last_turn = False  # the turn before used a filler line
        self.warned_frame = False

    # ------------------------------------------------------------------ audio in / out
    async def _reader(self) -> None:
        seg = Segmenter()
        vad_mode, over_voice = 2, False
        try:
            while True:
                kind, payload = await aso.read_message(self.reader)
                if kind == aso.KIND_AUDIO:
                    if len(payload) != aso.FRAME_BYTES and not self.warned_frame:
                        self.warned_frame = True
                        log.warning("call %s: audio frames of %d bytes, expected %d (slin, 8 kHz, 20 ms)",
                                    self.rec.uuid if self.rec else "?", len(payload), aso.FRAME_BYTES)
                    mode = 3 if self.playback else 2  # stricter voice detection while our own voice may echo back
                    if mode != vad_mode and hasattr(seg.vad, "set_mode"):
                        seg.vad.set_mode(mode)
                        vad_mode = mode
                    started, done = seg.feed(payload)
                    if started:
                        over_voice = bool(self.playback)  # the sound began while the agent was speaking
                        if self.rec:
                            self.rec.ev("speech_start")
                    if (seg.speaking and over_voice and seg.voiced >= BARGE_IN_FRAMES and self.playback
                            and not self.paused and not self.locked):  # sustained speech over the voice: pause
                        self.paused = True
                        if self.rec:
                            self.rec.ev("paused")
                    if done:
                        # still talking and the sound was short: keep talking. (If the agent has just finished, a
                        # quick "yes" is a real answer and is transcribed as usual.)
                        if over_voice and self.playback and not self.paused and seg.last_voiced < BARGE_IN_FRAMES:
                            if self.rec:  # a short sound over the voice: keep talking, nothing to transcribe
                                self.rec.ev("noise_ignored")
                        else:
                            if self.rec:
                                self.rec.ev("speech_end", seconds=round(len(done) / 2 / 8000, 2))
                            await self.utterances.put(done)
                        over_voice = False
                elif kind in (aso.KIND_HANGUP, aso.KIND_ERROR):
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        self.closed = True
        await self.utterances.put(None)

    async def _player(self) -> None:
        """Send queued audio at real-time pace, one 20 ms frame at a time."""
        t_next = time.monotonic()
        while not self.closed:
            if not self.playback or self.paused:
                self.playing.clear()
                await asyncio.sleep(0.02)
                t_next = time.monotonic()
                continue
            self.playing.set()
            frame = bytes(self.playback[: aso.FRAME_BYTES]).ljust(aso.FRAME_BYTES, b"\0")
            del self.playback[: aso.FRAME_BYTES]
            try:
                self.writer.write(aso.pack(aso.KIND_AUDIO, frame))
                await self.writer.drain()
            except ConnectionError:
                self.closed = True
                return
            t_next += aso.FRAME_MS / 1000
            await asyncio.sleep(max(0.0, t_next - time.monotonic()))

    async def _drain(self, stop_on_pause: bool = True, timeout: float | None = None) -> None:
        """Wait until what is queued has played (or the caller paused it, or the call closed)."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.playback and not self.closed and not (stop_on_pause and self.paused):
            if deadline is not None and time.monotonic() >= deadline:
                return
            await asyncio.sleep(0.02)

    async def say(self, text: str, language: str, wait: bool = True, cache: bool = False,
                  interruptible: bool = True) -> None:
        """Speak sentence by sentence: the first one starts playing while the next ones are made.

        interruptible=False is for final lines (transfer, goodbye): a sound from the caller does not pause them and
        the call waits until they have played."""
        if self.closed:
            return
        if self.rec:
            self.rec.ev("speaking", text=text, lang=language, filler=not wait)
        gen = self.voice_gen
        if not interruptible:
            self.locked, self.paused = True, False
        try:
            for part in sentences(text) or [text]:
                pcm = await asyncio.to_thread(self.speaker.say, part, language, cache)
                if self.closed or gen != self.voice_gen:
                    return
                self.playback += pcm
            if wait or not interruptible:
                await asyncio.sleep(0.05)
                await self._drain(stop_on_pause=interruptible)  # paused: let the caller be heard
                if self.rec and not self.playback:
                    self.rec.ev("spoken")
        finally:
            if not interruptible:
                self.locked = False

    def stop_voice(self) -> None:
        """Real barge-in: drop what was left to say."""
        self._abandon_voice()
        if self.rec:
            self.rec.ev("barge_in")

    def _abandon_voice(self) -> None:
        self.voice_gen += 1
        self.playback.clear()
        self.paused = False

    def resume_voice(self) -> None:
        """It was only noise: carry on speaking where we paused."""
        if self.paused:
            self.paused = False
            if self.rec:
                self.rec.ev("resumed")

    async def next_utterance(self) -> bytes | Heard | None:
        if self.carry is not _NO_CARRY:
            item, self.carry = self.carry, _NO_CARRY
            return item  # type: ignore[return-value]
        return await self.utterances.get()

    async def _drop_getter(self, getter: asyncio.Task) -> None:
        """Stop waiting for the next utterance; one that arrived meanwhile is kept for later."""
        if not getter.done():
            getter.cancel()
            try:
                await getter
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                return
        if not getter.cancelled() and getter.exception() is None:
            self.carry = getter.result()

    async def hear(self, pcm: bytes) -> Heard:
        return await asyncio.to_thread(self.listener.hear, pcm)

    # ------------------------------------------------------------------ the conversation
    async def run(self) -> CallRecord:
        try:
            kind, payload = await asyncio.wait_for(aso.read_message(self.reader), FIRST_READ_S)
            uuid = aso.uuid_from_payload(payload) if kind == aso.KIND_UUID else "unknown"
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, ValueError):
            self.closed = True
            rec = CallRecord(uuid="unknown")
            rec.ended = time.time()
            with contextlib.suppress(Exception):
                self.writer.close()
            return rec
        self.rec = CallRecord(uuid=uuid)
        self.rec.ev("answered")
        self.on_record(self.rec)
        tasks = [asyncio.create_task(self._reader()), asyncio.create_task(self._player())]
        try:
            await self.say(GREETING["en"], "en", cache=True)
            await self.say(GREETING["ar"], "ar", cache=True)
            while not self.closed:
                item = await self.next_utterance()
                if item is None:
                    break
                try:
                    if await self.turn(item) in ("transfer", "hangup"):
                        break
                except Exception:
                    log.exception("turn failed")
                    self._abandon_voice()  # a paused or half-made reply must not come back after the apology
                    await self.say(NOT_HEARD[self.rec.language], self.rec.language)
        finally:
            await self._finish(tasks)
        return self.rec

    async def _finish(self, tasks: list[asyncio.Task]) -> None:
        rec = self.rec
        try:
            self.locked, self.paused = True, False  # the last line plays to the end
            await self._drain(stop_on_pause=False, timeout=DRAIN_S)
        finally:
            rec.ended = time.time()
            rec.ev("ended", next_step=rec.next_step)
            self.closed = True
            if rec.ticket_id:
                spawn(self._note_ticket(rec))
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                self.writer.write(aso.pack(aso.KIND_HANGUP))
                await self.writer.drain()
                self.writer.close()
            except Exception:
                pass

    async def _note_ticket(self, rec: CallRecord) -> None:
        lines = [f"Phone call {rec.uuid}, {len(rec.turns)} turns, language {rec.language}, "
                 f"handed to engineers: {'yes' if rec.next_step == 'queue' else 'no'}."]
        for t in rec.turns:
            lines += [f"Caller: {t['caller']}", f"Agent: {t['agent']}"]
        try:
            await self.brain.add_note(rec.ticket_id, "\n".join(lines)[:7900], session=f"call-{rec.uuid[:24]}")
        except Exception as e:
            log.warning("could not add the transcript to ticket %s: %s", rec.ticket_id, e)

    async def _ask(self, said: str):
        """One brain call with a deadline. None when it fails or is too slow (the caller goes to the engineers)."""
        rec = self.rec
        try:
            return await asyncio.wait_for(
                self.brain.reply(self.history, said, session=f"call-{rec.uuid[:24]}", call_id=rec.uuid),
                BRAIN_DEADLINE_S)
        except TimeoutError:
            log.warning("call %s: no answer from the agent in %.0f s", rec.uuid, BRAIN_DEADLINE_S)
        except Exception as e:
            log.warning("brain failed: %s", e)
        return None

    def _side_effect_since(self, since: int) -> bool:
        return any(e["kind"] == "tool" and e.get("name") in SIDE_EFFECT_TOOLS and e["i"] > since
                   for e in self.rec.events)

    async def think(self, said: str, t0: float):
        """Ask the agent. If the caller goes on talking before the answer is spoken (a pause in the middle of a
        sentence), join the two parts and ask again, so the agent never answers half a sentence. When the answer is
        already there, or the agent already did something (opened a ticket, restarted a service), the answer is
        kept and the new words become the next turn. Returns (reply or None, what was said)."""
        rec = self.rec
        filler = False
        wait_s = FILLER_AGAIN_AFTER_S if self.filler_last_turn else FILLER_AFTER_S
        started = time.monotonic()
        for attempt in range(MERGES + 1):
            since = rec.ev("thinking")
            ask = asyncio.create_task(self._ask(said))
            getter: asyncio.Task | None = None
            more: Heard | None = None
            try:
                while True:
                    getter = asyncio.create_task(self.next_utterance())
                    left = None if filler else max(0.05, wait_s - (time.monotonic() - started))
                    done, _ = await asyncio.wait({ask, getter}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
                    if getter in done:
                        item, getter = getter.result(), None
                        if item is None:  # the caller hung up: stop thinking
                            ask.cancel()
                            await _settle(ask)
                            self.carry = None
                            return None, said
                        extra = item if isinstance(item, Heard) else await self.hear(item)
                        if extra.text:
                            more = extra
                            break
                        self.resume_voice()  # noise: keep the filler going and wait for the answer
                        continue
                    await self._drop_getter(getter)
                    getter = None
                    if ask in done:
                        break
                    tools = [e for e in rec.events if e["kind"] == "tool" and e["i"] > since]
                    await self.say(filler_line(rec.language, tools, len(rec.turns)), rec.language, wait=False,
                                   cache=True)
                    filler = True
                if more is not None and (ask.done() or self._side_effect_since(since) or attempt == MERGES):
                    self.carry = more  # the answer stands; the new words are the next turn
                    more = None
                if more is None:
                    self.filler_last_turn = filler
                    return await ask, said
            except BaseException:
                ask.cancel()
                await _settle(ask)
                if getter is not None:
                    await self._drop_getter(getter)
                raise
            ask.cancel()
            await _settle(ask)
            if self.paused or self.playback:  # the filler for the half sentence is not wanted any more
                self.stop_voice()
                filler, started, wait_s = False, time.monotonic(), FILLER_AGAIN_AFTER_S
            said = f"{said} {more.text}"
            rec.ev("heard", text=said, lang=rec.language, merged=True, stt_s=round(time.monotonic() - t0, 2))
        return None, said  # not reached: the last attempt always keeps its answer

    async def turn(self, item: bytes | Heard) -> str:
        """One caller turn. Returns "again", "continue", "transfer" (the AI leg ends) or "hangup" (caller left)."""
        rec = self.rec
        t0 = time.monotonic()
        if isinstance(item, Heard):  # words said while the last answer was being made
            heard = item
            rec.ev("heard", text=heard.text, lang=heard.language, stt_s=0, carried=True)
        else:
            rec.ev("transcribing")
            heard = await self.hear(item)
            rec.ev("heard", text=heard.text, lang=heard.language, stt_s=round(time.monotonic() - t0, 2))
        t_stt = time.monotonic() - t0
        if not heard.text:  # only noise (a cough, a clock, music): keep speaking if we were, keep listening
            self.resume_voice()
            return "again"
        if self.paused or self.playback:  # real words over our voice: stop it
            self.stop_voice()
        if len(heard.text) < 2:
            await self.say(NOT_HEARD[rec.language], rec.language, cache=True)
            return "again"
        rec.language = heard.language
        if self.history and is_closing(heard.text):  # "thanks, bye": answer at once, no model call
            rec.turns.append({"caller": heard.text, "agent": GOODBYE[rec.language], "lang": rec.language,
                              "stt_s": round(t_stt, 2), "think_s": 0, "tools": []})
            rec.next_step = "hangup"
            rec.ev("goodbye")
            await self.say(GOODBYE[rec.language], rec.language, cache=True, interruptible=False)
            return "transfer"  # ends the AI leg; the dialplan hangs up
        asks_ticket = re.search(r"ticket|تذكر[ةه]", heard.text, re.IGNORECASE)
        if wants_human(heard.text) and len(heard.text.split()) <= 8 and not asks_ticket:  # a ticket needs the brain
            rec.turns.append({"caller": heard.text, "agent": TRANSFER[rec.language], "lang": rec.language,
                              "stt_s": round(t_stt, 2), "think_s": 0, "tools": []})
            rec.next_step = "queue"
            rec.ev("transfer", shortcut=True)
            await self.say(TRANSFER[rec.language], rec.language, cache=True, interruptible=False)
            return "transfer"
        reply, said = await self.think(heard.text, t0)
        if self.closed:  # hung up while the agent was thinking
            return "hangup"
        heard.text = said
        t_think = time.monotonic() - t0 - t_stt
        if reply is None:
            text, lang = TRANSFER[rec.language], rec.language
            rec.next_step = "queue"
        else:
            text, lang = reply.text, reply.language if reply.language in ("ar", "en") else rec.language
            if reply.ticket_id:
                rec.ticket_id = reply.ticket_id
            if reply.transfer:  # the agent called transfer_to_human: hand the caller to the engineers' queue
                keep = [p for p in sentences(text) if not p.rstrip().endswith(("?", "؟"))]  # no new question
                text = " ".join(keep) if keep else TRANSFER_AFTER[lang]
                rec.next_step = "queue"
        if self.paused:  # a sound during the filler: nothing to resume, the answer comes now
            self.paused = False
        rec.turns.append({"caller": heard.text, "agent": text, "lang": lang, "stt_s": round(t_stt, 2),
                          "think_s": round(t_think, 2), "tools": reply.tools if reply else []})
        rec.ev("reply", text=text, lang=lang, think_s=round(t_think, 2), ticket_id=rec.ticket_id,
               tools=reply.tools if reply else [])
        final = rec.next_step == "queue"
        if final:
            rec.ev("transfer")
        self.history.append(Turn(caller=heard.text, agent=text))
        await self._drain()  # let the filler finish before the answer
        await self.say(text, lang, interruptible=not final)
        return "transfer" if final else "continue"
