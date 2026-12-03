from voice_agent import audiosocket as aso
from voice_agent.call import Segmenter

VOICED = b"\x01" * aso.FRAME_BYTES
SILENT = b"\x00" * aso.FRAME_BYTES


class FakeVad:
    """Stands in for webrtcvad: a frame counts as speech when it is not all zeros."""

    def is_speech(self, frame: bytes, rate: int) -> bool:
        return any(frame)


def run(frames: list[bytes]):
    seg = Segmenter(vad=FakeVad())
    started, done = 0, []
    for f in frames:
        s, d = seg.feed(f)
        started += s
        if d is not None:
            done.append(d)
    return started, done


def test_one_utterance_between_silences():
    started, done = run([SILENT] * 15 + [VOICED] * 25 + [SILENT] * 40)
    assert started == 1
    assert len(done) == 1
    assert len(done[0]) % aso.FRAME_BYTES == 0
    assert 25 * aso.FRAME_BYTES <= len(done[0]) <= (25 + 10 + 5 + 3) * aso.FRAME_BYTES  # speech + preroll + tail


def test_short_pause_does_not_split_the_utterance():
    pause = [SILENT] * 10  # shorter than the 28-frame end of speech
    started, done = run([VOICED] * 10 + pause + [VOICED] * 10 + [SILENT] * 40)
    assert started == 1 and len(done) == 1


def test_two_utterances():
    burst = [VOICED] * 15 + [SILENT] * 40
    started, done = run(burst + burst)
    assert started == 2 and len(done) == 2


def test_silence_only_gives_nothing():
    started, done = run([SILENT] * 200)
    assert started == 0 and done == []


def test_one_or_two_voiced_frames_are_noise():
    started, done = run([SILENT] * 10 + [VOICED, SILENT, VOICED] + [SILENT] * 60)
    assert started == 0 and done == []


def test_max_length_cut():
    seg = Segmenter(vad=FakeVad())
    done = []
    for _ in range(800):  # 16 s of non-stop speech
        _, d = seg.feed(VOICED)
        if d is not None:
            done.append(d)
    assert len(done) == 1
    assert len(done[0]) == seg.max_frames * aso.FRAME_BYTES  # cut at 15 s


def test_wrong_size_frame_is_ignored():
    seg = Segmenter(vad=FakeVad())
    assert seg.feed(b"\x01" * 100) == (False, None)
    assert not seg.speaking
