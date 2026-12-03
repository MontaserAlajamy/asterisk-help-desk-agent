import asyncio
import uuid

import pytest

from voice_agent import audiosocket as aso


def feed(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def test_frame_size_is_20ms_of_8k_int16():
    assert aso.FRAME_BYTES == 320


def test_pack_layout():
    assert aso.pack(aso.KIND_AUDIO, b"\x01\x02") == b"\x10\x00\x02\x01\x02"
    assert aso.pack(aso.KIND_HANGUP) == b"\x00\x00\x00"


def test_pack_too_large():
    with pytest.raises(ValueError):
        aso.pack(aso.KIND_AUDIO, b"\0" * 0x10000)


def test_round_trip_several_messages():
    frame = bytes(range(256)) + bytes(64)
    stream = aso.pack(aso.KIND_AUDIO, frame) + aso.pack(aso.KIND_DTMF, b"5") + aso.pack(aso.KIND_HANGUP)

    async def go():
        r = feed(stream)
        return [await aso.read_message(r) for _ in range(3)]

    assert asyncio.run(go()) == [(aso.KIND_AUDIO, frame), (aso.KIND_DTMF, b"5"), (aso.KIND_HANGUP, b"")]


def test_read_message_truncated_raises():
    async def go():
        await aso.read_message(feed(aso.pack(aso.KIND_AUDIO, b"\0" * 10)[:-4]))

    with pytest.raises(asyncio.IncompleteReadError):
        asyncio.run(go())


def test_uuid_payload_round_trip():
    value = str(uuid.uuid4())
    payload = aso.uuid_payload(value)
    assert len(payload) == 16
    assert aso.uuid_from_payload(payload) == value


def test_uuid_message_through_the_wire():
    value = "123e4567-e89b-12d3-a456-426614174000"

    async def go():
        kind, payload = await aso.read_message(feed(aso.pack(aso.KIND_UUID, aso.uuid_payload(value))))
        return kind, aso.uuid_from_payload(payload)

    assert asyncio.run(go()) == (aso.KIND_UUID, value)
