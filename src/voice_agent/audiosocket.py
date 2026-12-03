"""Asterisk AudioSocket framing.

Every message is: kind (1 byte) + payload length (2 bytes, big-endian) + payload.
Asterisk sends KIND_UUID first, then KIND_AUDIO frames of 16-bit signed linear PCM, mono, 8 kHz
(20 ms = 320 bytes), and KIND_HANGUP when the caller hangs up. We answer with KIND_AUDIO frames the same way.
"""

from __future__ import annotations

import asyncio
import struct
import uuid as uuidlib

KIND_HANGUP = 0x00
KIND_UUID = 0x01
KIND_DTMF = 0x03
KIND_AUDIO = 0x10
KIND_ERROR = 0xFF

SAMPLE_RATE = 8000
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * FRAME_MS // 1000 * 2  # 320


def pack(kind: int, payload: bytes = b"") -> bytes:
    if len(payload) > 0xFFFF:
        raise ValueError("AudioSocket payload too large")
    return struct.pack(">BH", kind, len(payload)) + payload


async def read_message(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    """Read one message. Raises asyncio.IncompleteReadError when the socket closes."""
    head = await reader.readexactly(3)
    kind, length = struct.unpack(">BH", head)
    payload = await reader.readexactly(length) if length else b""
    return kind, payload


def uuid_from_payload(payload: bytes) -> str:
    return str(uuidlib.UUID(bytes=payload[:16]))


def uuid_payload(value: str) -> bytes:
    return uuidlib.UUID(value).bytes
