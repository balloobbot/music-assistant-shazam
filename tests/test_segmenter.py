"""Unit tests for the gap detector."""

from __future__ import annotations

import math
import struct

import pytest

from shazam_nowplaying.segmenter import (
    GapDetector,
    SegmentEventKind,
    frame_dbfs,
)

SAMPLE_RATE = 8000
CHANNELS = 2
FRAME_SECONDS = 0.25
BLOCK_SECONDS = 0.9


def _tone(seconds: float, dbfs: float = -6.0) -> bytes:
    """Return a square wave at the given level."""
    amplitude = int(32767 * 10 ** (dbfs / 20))
    frames = int(SAMPLE_RATE * seconds)
    return struct.pack("<h", amplitude) * CHANNELS * frames


def _silence(seconds: float) -> bytes:
    """Return digital silence."""
    return b"\x00" * (int(SAMPLE_RATE * seconds) * CHANNELS * 2)


def _feed(detector: GapDetector, pcm: bytes) -> list[SegmentEventKind]:
    """Feed audio in blocks, as the provider receives it, and collect the kinds."""
    step = int(SAMPLE_RATE * BLOCK_SECONDS) * CHANNELS * 2
    events: list[SegmentEventKind] = []
    for start in range(0, len(pcm), step):
        events.extend(event.kind for event in detector.feed(pcm[start : start + step]))
    return events


def test_level_of_a_tone_and_of_silence() -> None:
    """A frame's level is its RMS in dBFS."""
    assert frame_dbfs(_silence(FRAME_SECONDS), 2, float_samples=False) == -math.inf
    level = frame_dbfs(_tone(FRAME_SECONDS), 2, float_samples=False)
    assert level == pytest.approx(-6.0, abs=0.1)


def test_a_gap_is_reported_where_it_happened() -> None:
    """A long silence is one gap, with the quiet run as its duration."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS, long_gap_seconds=3.0)

    events = detector.feed(_tone(3.0) + _silence(4.0) + _tone(3.0))

    assert [event.kind for event in events] == [
        SegmentEventKind.GAP_START,
        SegmentEventKind.GAP_LONG,
        SegmentEventKind.GAP_END,
    ]
    assert events[0].at == pytest.approx(3.0, abs=FRAME_SECONDS)
    assert events[2].duration == pytest.approx(4.0, abs=FRAME_SECONDS)


def test_a_lifted_stylus_is_a_long_gap_without_audio_returning() -> None:
    """A needle lifted off the record never brings audio back, and still ends the track."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS, long_gap_seconds=3.0)

    events = detector.feed(_tone(3.0) + _silence(10.0))

    assert [event.kind for event in events] == [
        SegmentEventKind.GAP_START,
        SegmentEventKind.GAP_LONG,
    ]
    assert events[1].duration == pytest.approx(3.0, abs=FRAME_SECONDS)


def test_one_gap_is_announced_once_per_stage() -> None:
    """A silence that lasts is not reported again while it lasts."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS, long_gap_seconds=3.0)

    events = detector.feed(_tone(3.0) + _silence(6.0) + _tone(3.0))

    assert [event.kind for event in events] == [
        SegmentEventKind.GAP_START,
        SegmentEventKind.GAP_LONG,
        SegmentEventKind.GAP_END,
    ]


def test_a_short_pause_is_not_a_gap() -> None:
    """Half a second without audio is below the threshold."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)

    assert _feed(detector, _tone(3.0) + _silence(0.5) + _tone(3.0)) == []


def test_a_fade_is_not_a_gap() -> None:
    """A level that walks down and comes back is not a track boundary."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)
    fade = bytearray()
    for step in range(6):
        fade += _tone(FRAME_SECONDS, -6.0 - step * 4.0)

    assert _feed(detector, _tone(3.0) + bytes(fade) + _tone(3.0)) == []


def test_an_idle_input_reports_nothing() -> None:
    """Silence before the first record is not a gap either."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)

    assert _feed(detector, _silence(10.0)) == []


def test_a_quieter_track_after_a_gap_is_not_another_gap() -> None:
    """The reference is learned again after a gap, so a quiet pressing is fine."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)

    events = detector.feed(_tone(3.0, -6.0) + _silence(2.0) + _tone(5.0, -30.0))

    assert [event.kind for event in events] == [
        SegmentEventKind.GAP_START,
        SegmentEventKind.GAP_END,
    ]


def test_the_drop_threshold_is_configurable() -> None:
    """A shallower drop can be made a gap, which a louder pressing needs."""
    quiet = _tone(3.0, -18.0)
    detector = GapDetector(SAMPLE_RATE, CHANNELS, drop_db=10.0)

    events = detector.feed(_tone(3.0) + quiet + _tone(3.0))

    # 12 dB down is quiet, but not quiet enough to mean playback stopped.
    assert [event.kind for event in events] == [
        SegmentEventKind.GAP_START,
        SegmentEventKind.GAP_END,
    ]


def test_a_quiet_passage_is_not_a_long_gap() -> None:
    """A song that goes quiet keeps its card: only a deep gap means the track is over."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)

    events = detector.feed(_tone(3.0) + _tone(6.0, -22.0) + _tone(3.0))

    assert SegmentEventKind.GAP_START in [event.kind for event in events]
    assert SegmentEventKind.GAP_LONG not in [event.kind for event in events]


def test_a_fade_that_stays_down_is_a_gap() -> None:
    """A pressing with high surface noise fades into the gap instead of dropping off a cliff."""
    detector = GapDetector(SAMPLE_RATE, CHANNELS)
    fade = b"".join(_tone(FRAME_SECONDS, -6.0 - step * 3.0) for step in range(12))

    events = detector.feed(_tone(3.0) + fade + _tone(2.0, -40.0) + _tone(3.0))

    assert SegmentEventKind.GAP_START in [event.kind for event in events]
    assert SegmentEventKind.GAP_END in [event.kind for event in events]

def test_a_runout_only_eighteen_db_down_still_reads_as_the_end() -> None:
    """A deck whose run-out sits 18 dB down must still report a deep gap."""
    import math, struct

    rate, channels, frame = 8000, 2, 0.25
    samples = int(rate * frame)
    loud = struct.pack("<h", 12000) * (samples * channels)
    quiet = struct.pack("<h", 1500) * (samples * channels)  # ~18 dB down

    detector = GapDetector(rate, channels, long_gap_seconds=2.0, deep_gap_db=15.0)
    events = []
    for _ in range(40):
        events.extend(detector.feed(loud))
    for _ in range(40):
        events.extend(detector.feed(quiet))

    kinds = [event.kind for event in events]
    assert SegmentEventKind.GAP_START in kinds
    assert SegmentEventKind.GAP_LONG in kinds

def test_a_louder_track_wakes_the_caller_without_a_gap() -> None:
    """A step up to a louder track reports a rise, so nothing waits out the interval."""
    import struct

    rate, channels, frame = 8000, 2, 0.25
    samples = int(rate * frame)
    quiet = struct.pack("<h", 2500) * (samples * channels)
    loud = struct.pack("<h", 12000) * (samples * channels)

    detector = GapDetector(rate, channels)
    for _ in range(60):
        detector.feed(quiet)
    events = []
    for _ in range(8):
        events.extend(detector.feed(loud))

    assert SegmentEventKind.LEVEL_RISE in [event.kind for event in events]

def test_a_pop_in_a_silent_groove_is_not_a_new_track() -> None:
    """Near silence plus a click must not look like a louder track starting."""
    import struct

    rate, channels, frame = 8000, 2, 0.25
    samples = int(rate * frame)
    silence = struct.pack("<h", 60) * (samples * channels)      # about -55 dBFS
    swell = struct.pack("<h", 430) * (samples * channels)       # about -38 dBFS, stays below the floor
    pop = struct.pack("<h", 6000) * (samples * channels)        # a loud click

    detector = GapDetector(rate, channels)
    for _ in range(40):
        detector.feed(silence)
    events = []
    events.extend(detector.feed(pop))      # a single frame, not programme
    for _ in range(20):
        events.extend(detector.feed(swell))

    assert SegmentEventKind.LEVEL_RISE not in [event.kind for event in events]


def test_crackle_in_a_runout_does_not_close_the_gap() -> None:
    """One loud frame inside a quiet run-out must not restart the long-gap timer."""
    import struct

    rate, channels, frame = 8000, 2, 0.25
    samples = int(rate * frame)
    music = struct.pack("<h", 12000) * (samples * channels)
    quiet = struct.pack("<h", 150) * (samples * channels)     # run-out, about -47 dBFS
    crackle = struct.pack("<h", 4000) * (samples * channels)  # a single loud frame

    detector = GapDetector(rate, channels, long_gap_seconds=1.0, deep_gap_db=15.0)
    events = []
    for _ in range(40):
        events.extend(detector.feed(music))
    for index in range(40):
        events.extend(detector.feed(crackle if index == 8 else quiet))

    kinds = [event.kind for event in events]
    assert SegmentEventKind.GAP_LONG in kinds
