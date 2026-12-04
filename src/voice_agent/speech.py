"""Listening and speaking, local (faster-whisper, Piper) or cloud (ElevenLabs, an audio LLM, Edge voices).

All audio in and out is 8 kHz int16 mono."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soxr

PHONE_RATE = 8000
MODELS = Path(os.environ.get("VOICE_MODELS", Path(__file__).resolve().parents[2] / "models"))
VOICES = {"en": "en_US-lessac-medium", "ar": "ar_JO-kareem-medium"}
log = logging.getLogger("voice-agent")


@dataclass
class Heard:
    text: str
    language: str  # "ar" or "en"
    seconds: float


class Listener:
    """Speech to text. Language is detected per utterance and limited to Arabic or English."""

    def __init__(self, model: str | None = None) -> None:
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model or os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
        self.lock = threading.Lock()  # one transcription at a time on the shared CPU model

    def hear(self, pcm8k: bytes) -> Heard:
        audio = np.frombuffer(pcm8k, np.int16).astype(np.float32) / 32768.0
        audio16 = soxr.resample(audio, PHONE_RATE, 16000)
        with self.lock:
            probs = self.model.detect_language(audio16)[-1]  # (language, probability, all probabilities)
            choice = max(("ar", "en"), key=lambda code: dict(probs).get(code, 0.0))
            segments, _ = self.model.transcribe(audio16, language=choice, beam_size=1, vad_filter=False,
                                                condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segments).strip()
        return Heard(text=text, language=choice, seconds=len(audio) / PHONE_RATE)


class ScribeListener:
    """Speech to text with ElevenLabs Scribe: ~0.7-1.0 s per turn and strong Arabic. Falls back to local Whisper."""

    API = "https://api.elevenlabs.io/v1/speech-to-text"
    CODES = {"ara": "ar", "arb": "ar", "ar": "ar", "eng": "en", "en": "en"}

    def __init__(self) -> None:
        import httpx

        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not self.key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set")
        self.model = os.environ.get("SCRIBE_MODEL", "scribe_v2")
        self.client = httpx.Client(timeout=20.0)
        self._local: Listener | None = None
        self.seconds = 0.0

    def local(self) -> Listener:
        if self._local is None:
            self._local = Listener()
        return self._local

    def _scribe(self, wav: bytes, language: str | None = None) -> dict:
        data = {"model_id": self.model, "tag_audio_events": "false"} | ({"language_code": language} if language else {})
        r = self.client.post(self.API, headers={"xi-api-key": self.key}, data=data,
                             files={"file": ("turn.wav", wav, "audio/wav")})
        r.raise_for_status()
        return r.json()

    def hear(self, pcm8k: bytes) -> Heard:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(PHONE_RATE)
            w.writeframes(pcm8k)
        wav = buf.getvalue()
        try:
            body = self._scribe(wav)
            # The line speaks Arabic and English only. A short or noisy turn ("yeah") can be detected as another
            # language (seen: Hindi), and the agent would answer in it: transcribe again as English.
            arabic = re.search(r"[\u0600-\u06FF]", body.get("text") or "")
            if not self.CODES.get(body.get("language_code", "")) and not arabic:
                body = self._scribe(wav, "en")
        except Exception as e:
            log.warning("Scribe failed (%s); using local Whisper", type(e).__name__)
            return self.local().hear(pcm8k)
        # sound descriptions such as "[ticking clock]" or "(music)" are not words: noise must not start a reply
        text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", body.get("text") or "")
        text = re.sub(r"\s+", " ", text).strip()
        lang = self.CODES.get(body.get("language_code", ""), "")
        if not lang:
            lang = "ar" if re.search(r"[\u0600-\u06FF]", text) else "en"
        seconds = len(pcm8k) / 2 / PHONE_RATE
        self.seconds += seconds
        return Heard(text=text, language=lang, seconds=seconds)


class LLMListener:
    """Speech to text with an audio-capable model through an OpenAI-compatible API (OpenRouter by default).

    No extra account: it uses the same key as the agent. Models are tried in order (``STT_MODEL``, comma-separated);
    if all fail, local Whisper takes the turn.
    """

    PROMPT = ("You transcribe one turn of an IT-support phone call. The caller speaks Arabic (any dialect) or English "
              "and often mixes English IT words into Arabic. Write exactly what was said, in its own script; keep "
              "English terms such as VPN, Outlook or Wi-Fi in Latin letters. Never translate, answer or add words. "
              'Reply only with JSON: {"text": "...", "language": "ar" or "en"}. If there is no speech, text is "".')

    def __init__(self) -> None:
        import httpx

        self.key = os.environ.get("STT_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
        if not self.key:
            raise RuntimeError("STT_API_KEY / OPENAI_API_KEY is not set")
        self.url = (os.environ.get("STT_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
                    or "https://openrouter.ai/api/v1").rstrip("/") + "/chat/completions"
        self.models = [m.strip() for m in os.environ.get(
            "STT_MODEL", "google/gemini-3.5-flash-lite,google/gemini-3-flash-preview").split(",") if m.strip()]
        self.client = httpx.Client(timeout=float(os.environ.get("STT_TIMEOUT", "8")))
        self._local: Listener | None = None
        self.seconds = 0.0

    def local(self) -> Listener:
        if self._local is None:
            self._local = Listener()
        return self._local

    def _ask(self, model: str, wav: bytes) -> dict:
        audio = base64.b64encode(wav).decode()
        r = self.client.post(self.url, headers={"Authorization": f"Bearer {self.key}"}, json={
            "model": model, "temperature": 0,
            "messages": [{"role": "system", "content": self.PROMPT},
                         {"role": "user", "content": [{"type": "input_audio",
                                                       "input_audio": {"data": audio, "format": "wav"}}]}]})
        r.raise_for_status()
        return parse_transcript(r.json()["choices"][0]["message"]["content"] or "")

    def hear(self, pcm8k: bytes) -> Heard:
        wav = to_wav(pcm8k)
        body = None
        for model in self.models:
            try:
                body = self._ask(model, wav)
                break
            except Exception as e:
                log.warning("STT model %s failed (%s)", model, type(e).__name__)
        if body is None:
            log.warning("all STT models failed; using local Whisper")
            return self.local().hear(pcm8k)
        text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", body.get("text") or "")
        text = re.sub(r"\s+", " ", text).strip()
        lang = "ar" if re.search(r"[\u0600-\u06FF]", text) else "en"
        seconds = len(pcm8k) / 2 / PHONE_RATE
        self.seconds += seconds
        return Heard(text=text, language=lang, seconds=seconds)


def to_wav(pcm8k: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(PHONE_RATE)
        w.writeframes(pcm8k)
    return buf.getvalue()


def parse_transcript(content: str) -> dict:
    """The model's JSON reply, also when wrapped in a code fence; plain text is taken as the transcript."""
    m = re.search(r"\{.*\}", content, re.S)
    if m:
        with contextlib.suppress(ValueError):
            body = json.loads(m.group(0))
            if isinstance(body, dict):
                return {"text": str(body.get("text") or ""), "language": str(body.get("language") or "")}
    return {"text": content.strip().strip("`").strip(), "language": ""}


def make_listener() -> Listener | ScribeListener | LLMListener:
    engine = os.environ.get("STT_ENGINE", "elevenlabs" if os.environ.get("ELEVENLABS_API_KEY") else "local").lower()
    if engine == "elevenlabs":
        return ScribeListener()
    if engine in ("llm", "openrouter"):
        return LLMListener()
    return Listener()


class Speaker:
    """Text to speech with one Piper voice per language, resampled to the phone rate."""

    def __init__(self) -> None:
        from piper import PiperVoice

        self.voices = {lang: PiperVoice.load(str(MODELS / f"{name}.onnx")) for lang, name in VOICES.items()}

    def say(self, text: str, language: str, cache: bool = False) -> bytes:
        voice = self.voices.get(language) or self.voices["en"]
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            voice.synthesize_wav(clean_for_speech(text), w)
        buf.seek(0)
        with wave.open(buf) as w:
            rate = w.getframerate()
            audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        phone = soxr.resample(audio, rate, PHONE_RATE)
        return (np.clip(phone, -1, 1) * 32767).astype(np.int16).tobytes()


def clean_for_speech(text: str) -> str:
    """Strip what a voice should not read: markdown, URLs, bullet marks."""
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`#>]+", "", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


class ElevenSpeaker:
    """Natural voice: ElevenLabs Flash (low latency), one multilingual voice for Arabic and English.

    Fixed phrases (greeting, filler, transfer) are cached on disk so they cost nothing after the first call.
    Any API error falls back to Piper for that sentence, so a call never goes silent.
    """

    API = "https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream"

    def __init__(self, fallback: Speaker | None = None) -> None:
        import httpx

        self.key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not self.key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set")
        self.voice = os.environ.get("ELEVEN_VOICE", "rUaPbzcZIu8df8iNL9WZ")  # el-ae-sultan (Emirati, m)
        self.model = os.environ.get("ELEVEN_MODEL", "eleven_flash_v2_5")
        self.client = httpx.Client(timeout=30.0)
        self.fallback = fallback
        self.cache = MODELS / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.chars = 0

    def say(self, text: str, language: str, cache: bool = False) -> bytes:
        text = clean_for_speech(text)
        if not text:
            return b""
        path = self.cache / (hashlib.sha1(f"{self.voice}|{self.model}|{language}|{text}".encode()).hexdigest() + ".pcm")
        if cache and path.exists():
            return path.read_bytes()
        try:
            r = self.client.post(self.API.format(voice=self.voice), params={"output_format": "pcm_16000"},
                                 headers={"xi-api-key": self.key},
                                 json={"text": text, "model_id": self.model, "language_code": language,
                                       "voice_settings": {"stability": 0.45, "similarity_boost": 0.8,
                                                          "style": 0.0, "speed": 1.0}})
            r.raise_for_status()
            self.chars += len(text)
        except Exception as e:  # never go silent: fall back to the local voice
            log.warning("ElevenLabs failed (%s); using Piper", type(e).__name__)
            if self.fallback is None:
                self.fallback = Speaker()  # loaded only when first needed (saves ~200 MB RAM on small servers)
            return self.fallback.say(text, language)
        audio = np.frombuffer(r.content[: len(r.content) // 2 * 2], np.int16).astype(np.float32) / 32768.0
        pcm = (np.clip(soxr.resample(audio, 16000, PHONE_RATE), -1, 1) * 32767).astype(np.int16).tobytes()
        if cache:
            write_atomic(path, pcm)
        return pcm


def write_atomic(path: Path, data: bytes) -> None:
    """Write to a temporary file in the same folder, then rename: a reader never sees half a file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class EdgeSpeaker:
    """Free neural voices (Microsoft Edge read-aloud), one voice per language; no account or key.

    Fixed phrases are cached on disk like ElevenSpeaker. Any error falls back to Piper for that sentence.
    """

    VOICES = {"ar": "ar-AE-HamdanNeural", "en": "en-US-AndrewNeural"}

    def __init__(self, fallback: Speaker | None = None) -> None:
        self.voices = {"ar": os.environ.get("EDGE_VOICE_AR", self.VOICES["ar"]),
                       "en": os.environ.get("EDGE_VOICE_EN", self.VOICES["en"])}
        self.rate = os.environ.get("EDGE_RATE", "+0%")
        self.fallback = fallback
        self.cache = MODELS / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.chars = 0

    async def _mp3(self, text: str, voice: str) -> bytes:
        import edge_tts

        out = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate=self.rate,
                                                proxy=os.environ.get("HTTPS_PROXY") or None).stream():
            if chunk["type"] == "audio":
                out += chunk["data"]
        return bytes(out)

    def say(self, text: str, language: str, cache: bool = False) -> bytes:
        text = clean_for_speech(text)
        if not text:
            return b""
        voice = self.voices.get(language) or self.voices["en"]
        path = self.cache / (hashlib.sha1(f"edge|{voice}|{self.rate}|{text}".encode()).hexdigest() + ".pcm")
        if cache and path.exists():
            return path.read_bytes()
        try:
            mp3 = asyncio.run(asyncio.wait_for(self._mp3(text, voice), timeout=10))
            if not mp3:
                raise RuntimeError("no audio")
            pcm = subprocess.run(["ffmpeg", "-v", "error", "-f", "mp3", "-i", "pipe:0", "-ac", "1",
                                  "-ar", str(PHONE_RATE), "-f", "s16le", "pipe:1"],
                                 input=mp3, capture_output=True, check=True, timeout=10).stdout
            self.chars += len(text)
        except Exception as e:  # never go silent: fall back to the local voice
            log.warning("Edge voice failed (%s); using Piper", type(e).__name__)
            if self.fallback is None:
                self.fallback = Speaker()
            return self.fallback.say(text, language)
        if cache:
            write_atomic(path, pcm)
        return pcm


def make_speaker() -> Speaker | ElevenSpeaker | EdgeSpeaker:
    engine = os.environ.get("TTS_ENGINE", "piper").lower()
    if engine == "elevenlabs":
        return ElevenSpeaker()
    if engine == "edge":
        return EdgeSpeaker()
    return Speaker()


def sentences(text: str) -> list[str]:
    """Split a reply into sentences so the first one can play while the rest is still being made."""
    parts = re.split(r"(?<=[.!?؟。])\s+", clean_for_speech(text))
    return [p for p in parts if p.strip()]
