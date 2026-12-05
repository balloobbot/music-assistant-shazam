"""Unit tests for the transport-agnostic Shazam recogniser."""

from __future__ import annotations

import io
import math
import struct
import wave
from types import SimpleNamespace
from typing import Any

import pytest

from shazam_nowplaying.recognizer import (
    WINDOW_SECONDS,
    PcmRing,
    downconvert_to_s16,
    identify,
    parse_result,
    pcm_rms_dbfs,
    to_wav_bytes,
)

SAMPLE_RATE = 8
CHANNELS = 2
FRAME_SIZE = 2 * CHANNELS
BYTES_PER_SECOND = SAMPLE_RATE * FRAME_SIZE


def _samples(count: int) -> bytes:
    """Return ``count`` distinguishable 16-bit frames."""
    return b"".join(struct.pack("<h", index) * CHANNELS for index in range(count))


class FakeShazam:
    """Stand-in for shazamio.Shazam that records what it was handed."""

    def __init__(self, answer: Any) -> None:
        """Keep the canned answer and an empty log of payloads."""
        self.answer = answer
        self.received: list[bytes] = []

    async def recognize(self, data: bytes) -> Any:
        """Record the payload and answer with the canned result."""
        self.received.append(data)
        return self.answer


def _payload() -> dict[str, Any]:
    """Return a trimmed Shazam answer as shazamio 0.9 delivers it."""
    return {
        "matches": [{"id": "1", "offset": 42.5, "timeskew": 0.0002}],
        "track": {
            "key": "813096976",
            "title": "Wódeczka",
            "subtitle": "Nocny Kochanek",
            "images": {"coverarthq": "https://example.test/cover.jpg"},
            "sections": [
                {"type": "ARTIST", "metadata": []},
                {"type": "SONG", "metadata": [{"title": "Album", "text": "Urwany film"}]},
            ],
        },
    }


def test_ring_keeps_only_the_newest_audio() -> None:
    """Writing more than fits drops the oldest frames, not the newest."""
    ring = PcmRing(capacity_bytes=4 * FRAME_SIZE, frame_size=FRAME_SIZE, sample_rate=SAMPLE_RATE)
    ring.write(_samples(6))

    assert len(ring) == 4 * FRAME_SIZE
    assert ring.read_last(10.0) == _samples(6)[-4 * FRAME_SIZE :]


def test_ring_drops_a_partial_trailing_frame() -> None:
    """A chunk that is not frame aligned is trimmed before it is stored."""
    ring = PcmRing(capacity_bytes=8 * FRAME_SIZE, frame_size=FRAME_SIZE, sample_rate=SAMPLE_RATE)
    ring.write(_samples(2) + b"\x01\x02")

    assert len(ring) == 2 * FRAME_SIZE


def test_ring_read_last_counts_seconds_not_frames() -> None:
    """Half a second of audio is half a second of bytes."""
    ring = PcmRing(capacity_bytes=BYTES_PER_SECOND, frame_size=FRAME_SIZE, sample_rate=SAMPLE_RATE)
    ring.write(_samples(SAMPLE_RATE))

    half = ring.read_last(0.5)

    assert len(half) == BYTES_PER_SECOND // 2
    assert half == _samples(SAMPLE_RATE)[-BYTES_PER_SECOND // 2 :]


def test_ring_reports_its_duration() -> None:
    """The ring knows how much audio it holds."""
    ring = PcmRing.for_format(sample_rate=44100, channels=2, seconds=15.0)
    ring.write(b"\x00" * 44100 * 4)

    assert ring.seconds == pytest.approx(1.0)


def test_rms_of_silence_is_negative_infinity() -> None:
    """Digital silence has no level."""
    assert pcm_rms_dbfs(b"\x00\x00" * 1000) == -math.inf


def test_rms_of_a_full_scale_sine_is_about_minus_three_dbfs() -> None:
    """A full scale sine measures its RMS, not its peak."""
    pcm = b"".join(
        struct.pack("<h", int(32767 * math.sin(2 * math.pi * index / 64))) for index in range(1024)
    )

    assert pcm_rms_dbfs(pcm) == pytest.approx(-3.0, abs=0.2)


def test_rms_rejects_non_16_bit_audio() -> None:
    """Only 16-bit PCM is measured; anything else is a programming error."""
    with pytest.raises(ValueError, match="16-bit"):
        pcm_rms_dbfs(b"\x00" * 16, sample_width=3)


def test_parse_reads_the_raw_payload() -> None:
    """A dict answer yields title, artist, album, art and the match offsets."""
    result = parse_result(_payload())

    assert result is not None
    assert (result.title, result.artist) == ("Wódeczka", "Nocny Kochanek")
    assert result.album == "Urwany film"
    assert result.artwork_url == "https://example.test/cover.jpg"
    assert result.shazam_id == "813096976"
    assert result.offset_seconds == pytest.approx(42.5)


def test_parse_reads_the_typed_model() -> None:
    """A typed answer from a newer shazamio parses the same way."""
    track = SimpleNamespace(
        key=7,
        title="Song",
        subtitle="Artist",
        photo_url="https://example.test/typed.jpg",
        sections=[
            SimpleNamespace(type="SONG", metadata=[SimpleNamespace(title="Album", text="A")])
        ],
    )
    result = parse_result(SimpleNamespace(track=track, matches=[SimpleNamespace(offset=1.0)]))

    assert result is not None
    assert (result.title, result.artist, result.album) == ("Song", "Artist", "A")
    assert result.artwork_url == "https://example.test/typed.jpg"


@pytest.mark.parametrize("answer", [{}, {"track": None}, {"track": {"title": ""}}])
def test_parse_returns_none_without_a_track(answer: dict[str, Any]) -> None:
    """No match, an empty title and a missing track all mean nothing to report."""
    assert parse_result(answer) is None


def test_identity_ignores_case() -> None:
    """Two answers about the same track compare equal regardless of casing."""
    first = parse_result(_payload())
    second = parse_result({**_payload(), "track": {**_payload()["track"], "title": "WÓDECZKA"}})

    assert first is not None
    assert second is not None
    assert first.identity == second.identity


@pytest.mark.asyncio
async def test_identify_sends_at_most_one_window() -> None:
    """Twenty seconds of audio go out as a single 12 second WAV."""
    shazam = FakeShazam(_payload())
    pcm = b"\x00" * BYTES_PER_SECOND * 20

    result = await identify(shazam, pcm, SAMPLE_RATE, CHANNELS)

    assert result is not None
    sent = shazam.received[0]
    assert sent.startswith(b"RIFF")
    header = 44
    assert len(sent) - header == int(WINDOW_SECONDS * BYTES_PER_SECOND)


@pytest.mark.asyncio
async def test_identify_handles_a_short_buffer() -> None:
    """A buffer shorter than the window is sent whole rather than padded."""
    shazam = FakeShazam({"track": None})

    assert await identify(shazam, _samples(4), SAMPLE_RATE, CHANNELS) is None
    assert len(shazam.received[0]) == 44 + 4 * FRAME_SIZE


def test_wav_header_matches_the_declared_format() -> None:
    """The wrapper declares the format the audio really has."""
    with wave.open(io.BytesIO(to_wav_bytes(b"\x00" * 16, 44100, 2, 16))) as handle:
        assert (handle.getframerate(), handle.getnchannels(), handle.getsampwidth()) == (
            44100,
            2,
            2,
        )


def test_downconvert_takes_the_upper_two_bytes_of_24_bit() -> None:
    """24-bit little-endian keeps its most significant two bytes."""
    pcm = b"\x11\x22\x33" * 3

    assert downconvert_to_s16(pcm, 3, float_samples=False) == b"\x22\x33" * 3


def test_downconvert_shifts_int32_down_to_s16() -> None:
    """32-bit integers lose their low half, keeping the loudest bits."""
    pcm = struct.pack("<ii", 1 << 30, -(1 << 30))

    out = struct.unpack("<hh", downconvert_to_s16(pcm, 4, float_samples=False))

    assert out == (1 << 14, -(1 << 14))


def test_downconvert_scales_float32_to_full_scale() -> None:
    """Float samples map -1.0..1.0 onto the signed 16-bit range."""
    pcm = struct.pack("<fff", 1.0, -1.0, 0.0)

    out = struct.unpack("<hhh", downconvert_to_s16(pcm, 4, float_samples=True))

    assert out == (32767, -32767, 0)


def test_downconvert_clips_float_above_full_scale() -> None:
    """A float sample past 1.0 clips instead of wrapping around."""
    pcm = struct.pack("<ff", 1.8, -1.8)

    out = struct.unpack("<hh", downconvert_to_s16(pcm, 4, float_samples=True))

    assert out == (32767, -32767)


def test_downconvert_turns_float_nan_into_silence() -> None:
    """A NaN float sample becomes silence rather than a full-scale click."""
    pcm = struct.pack("<ff", float("nan"), 0.5)

    out = struct.unpack("<hh", downconvert_to_s16(pcm, 4, float_samples=True))

    assert out == (0, 16383)


def test_downconvert_leaves_16_bit_alone() -> None:
    """16-bit input needs no conversion at all."""
    pcm = _samples(4)

    assert downconvert_to_s16(pcm, 2, float_samples=False) is pcm


def test_downconvert_rejects_an_unknown_width() -> None:
    """A width Shazam cannot represent is an error, not silent corruption."""
    with pytest.raises(ValueError, match="sample width"):
        downconvert_to_s16(b"\x00" * 4, 8, float_samples=False)
