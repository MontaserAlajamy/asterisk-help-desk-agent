"""A pretend Asterisk: dials the gateway over AudioSocket, speaks the caller's lines (Piper), records both sides.

  uv run python -m voice_agent.simulate --line "en:My VPN is not working" --line "en:Yes, I restarted it" \
      --out out/call.wav

Each line waits until the agent has been quiet for a moment, like a person would. The output WAV is stereo:
left = caller, right = agent. The transcript and timings come from the gateway's /calls/<uuid> API.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid as uuidlib
import wave
from pathlib import Path

import httpx
import numpy as np

from . import audiosocket as aso
from .speech import Speaker

SILENCE = b"\0" * aso.FRAME_BYTES


CALLER_VOICES = {"en": "en-GB-SoniaNeural", "ar": "ar-AE-FatimaNeural"}  # free Edge voices: a different person


async def edge_say(text: str, lang: str) -> bytes:
    """The caller's line in a natural (free) Microsoft Edge voice, as 8 kHz int16 mono."""
    import subprocess
    import tempfile

    import edge_tts

    with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
        await edge_tts.Communicate(text, CALLER_VOICES.get(lang, CALLER_VOICES["en"])).save(f.name)
        return subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-ac", "1", "-ar", str(aso.SAMPLE_RATE),
                               "-f", "s16le", "-"], capture_output=True, check=True).stdout


async def run_call(lines: list[tuple[str, str]], host: str, port: int, http: str, out: Path | None,
                   quiet_s: float = 1.6, first_wait_s: float = 60.0, caller: str = "edge") -> dict:
    if caller == "edge":
        voices = [(lang, await edge_say(text, lang), text) for lang, text in lines]
    elif caller == "eleven":  # a different ElevenLabs person: Janet (en, f) and Razan (ar, f)

        from .speech import ElevenSpeaker
        eleven = ElevenSpeaker()
        ids = {"en": "eLDc7xhWxG2FElT3kUTj", "ar": "EUojVLG1QfxaqqH4ce6s"}
        voices = []
        for lang, text in lines:
            eleven.voice = ids.get(lang, ids["en"])
            voices.append((lang, eleven.say(text, lang, cache=True), text))
    else:
        speaker = Speaker()
        voices = [(lang, speaker.say(text, lang), text) for lang, text in lines]
    call_id = str(uuidlib.uuid4())
    reader, writer = await asyncio.open_connection(host, port)
    writer.write(aso.pack(aso.KIND_UUID, aso.uuid_payload(call_id)))
    caller_track, agent_track = bytearray(), bytearray()
    state = {"last_agent": time.monotonic(), "agent_frames": 0, "closed": False}
    outgoing: asyncio.Queue[bytes] = asyncio.Queue()

    async def receive() -> None:
        try:
            while True:
                kind, payload = await aso.read_message(reader)
                if kind == aso.KIND_AUDIO:
                    agent_track.extend(payload)
                    state["last_agent"] = time.monotonic()
                    state["agent_frames"] += 1
                elif kind == aso.KIND_HANGUP:
                    break
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        state["closed"] = True

    async def send() -> None:
        t_next = time.monotonic()
        while not state["closed"]:
            frame = outgoing.get_nowait() if not outgoing.empty() else SILENCE
            caller_track.extend(frame)
            # keep the agent track aligned in time with the caller track
            if len(agent_track) < len(caller_track) - aso.FRAME_BYTES * 2:
                agent_track.extend(b"\0" * (len(caller_track) - len(agent_track) - aso.FRAME_BYTES))
            try:
                writer.write(aso.pack(aso.KIND_AUDIO, frame))
                await writer.drain()
            except ConnectionError:
                return
            t_next += aso.FRAME_MS / 1000
            await asyncio.sleep(max(0.0, t_next - time.monotonic()))

    async def agent_done(min_frames: int, timeout: float) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout and not state["closed"]:
            if state["agent_frames"] >= min_frames and time.monotonic() - state["last_agent"] > quiet_s:
                return
            await asyncio.sleep(0.1)

    rx, tx = asyncio.create_task(receive()), asyncio.create_task(send())
    await agent_done(1, first_wait_s)  # the greeting
    async def turns_done(n: int, timeout: float) -> None:
        """Wait until the gateway has logged n turns (the real reply, not the filler)."""
        t0 = time.monotonic()
        async with httpx.AsyncClient() as c:
            while time.monotonic() - t0 < timeout and not state["closed"]:
                try:
                    r = await c.get(f"{http}/calls/{call_id}")
                    rec = r.json() if r.status_code == 200 else None
                    if rec and (len(rec["turns"]) >= n or rec.get("next_step") == "queue"):
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.3)

    for n, (_, pcm, _) in enumerate(voices, start=1):
        for i in range(0, len(pcm), aso.FRAME_BYTES):
            outgoing.put_nowait(pcm[i:i + aso.FRAME_BYTES].ljust(aso.FRAME_BYTES, b"\0"))
        while not outgoing.empty() and not state["closed"]:
            await asyncio.sleep(0.05)
        await turns_done(n, 180.0)
        await asyncio.sleep(0.4)
        await agent_done(0, 120.0)
    if not state["closed"]:
        writer.write(aso.pack(aso.KIND_HANGUP))
        await writer.drain()
    await asyncio.sleep(0.3)
    state["closed"] = True
    tx.cancel()
    rx.cancel()
    writer.close()

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        n = max(len(caller_track), len(agent_track)) // 2
        left = np.frombuffer(bytes(caller_track).ljust(n * 2, b"\0"), np.int16)
        right = np.frombuffer(bytes(agent_track).ljust(n * 2, b"\0"), np.int16)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(aso.SAMPLE_RATE)
            w.writeframes(np.stack([left, right], axis=1).tobytes())
    async with httpx.AsyncClient() as c:
        r = await c.get(f"{http}/calls/{call_id}")
    return r.json() if r.status_code == 200 else {"uuid": call_id, "turns": []}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--line", action="append", required=True, help='"en:text" or "ar:text"')
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9092)
    ap.add_argument("--http", default="http://127.0.0.1:8090")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--caller", choices=["eleven", "edge", "piper"], default="eleven",
                    help="voice of the simulated caller")
    a = ap.parse_args()
    lines = [(s.split(":", 1)[0], s.split(":", 1)[1]) for s in a.line]
    rec = asyncio.run(run_call(lines, a.host, a.port, a.http, a.out, caller=a.caller))
    print(json.dumps(rec, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
