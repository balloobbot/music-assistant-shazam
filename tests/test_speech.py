"""Unit tests for the speech gate: the state machine and the PCM conversion."""

from __future__ import annotations

import struct

import numpy as np

from shazam_nowplaying.speech import (
    DEFAULT_ENTER_SECONDS,
    LIVE_ENTER_SECONDS,
    MODEL_ID,
    MODEL_REVISION,
    SAMPLE_RATE,
    SpeechGate,
    SpeechTracker,
    available_memory_mb,
    enter_seconds_for,
    is_speech,
    to_mono_48k,
)

WINDOW = 2.0


def _stereo_s16(
    seconds: float, sample_rate: int = 8000, left: int = 1000, right: int = 3000
) -> bytes:
    """Return interleaved stereo 16-bit PCM with different levels per channel."""
    frames = int(sample_rate * seconds)
    return struct.pack("<hh", left, right) * frames


def test_a_live_input_needs_a_longer_run() -> None:
    """Vinyl wobbles at track boundaries, so a line-in must talk for longer."""
    assert enter_seconds_for(is_radio=True) == DEFAULT_ENTER_SECONDS
    assert enter_seconds_for(is_radio=False) == LIVE_ENTER_SECONDS
    assert LIVE_ENTER_SECONDS > DEFAULT_ENTER_SECONDS


def test_available_memory_is_reported_in_megabytes() -> None:
    """The check reads the cgroup or the host, whichever is smaller."""
    value = available_memory_mb()

    assert value is None or value > 0


def test_the_bias_keeps_a_music_bed_on_the_speech_side() -> None:
    """A weak music win still counts as speech; a clear one does not."""
    assert is_speech(0.05) is True
    assert is_speech(-0.05) is True
    assert is_speech(-0.20) is False


def test_speech_starts_after_three_seconds() -> None:
    """Two seconds of speech is not enough; the next one is."""
    tracker = SpeechTracker()

    assert tracker.update("speech", WINDOW) is None
    assert tracker.update("speech", WINDOW) == "speech_start"
    assert tracker.speech is True


def test_a_short_music_verdict_does_not_end_speech() -> None:
    """One music window inside talk does not bring the song back."""
    tracker = SpeechTracker()
    tracker.update("speech", WINDOW)
    tracker.update("speech", WINDOW)

    assert tracker.update("music", WINDOW) is None
    assert tracker.speech is True


def test_speech_ends_after_four_seconds_of_music() -> None:
    """Two consecutive music windows end the talk break."""
    tracker = SpeechTracker()
    tracker.update("speech", WINDOW)
    tracker.update("speech", WINDOW)

    assert tracker.update("music", WINDOW) is None
    assert tracker.update("music", WINDOW) == "speech_end"
    assert tracker.speech is False


def test_a_flapping_verdict_never_starts_speech() -> None:
    """Alternating verdicts reset the run, so a sung line cannot clear the card."""
    tracker = SpeechTracker()

    for _ in range(5):
        tracker.update("speech", WINDOW)
        tracker.update("music", WINDOW)

    assert tracker.speech is False


def test_stereo_is_mixed_down() -> None:
    """Both channels contribute equally to the mono signal."""
    mono = to_mono_48k(_stereo_s16(0.1), 8000, 2, 2, float_samples=False)

    assert mono.dtype == np.float32
    assert mono.size == int(SAMPLE_RATE * 0.1)
    assert abs(float(mono.mean()) - (1000 + 3000) / 2 / 32768) < 0.01


def test_a_low_rate_is_resampled_to_the_model_rate() -> None:
    """The classifier always sees 48 kHz, whatever the source delivers."""
    mono = to_mono_48k(_stereo_s16(1.0, sample_rate=24000), 24000, 2, 2, float_samples=False)

    assert mono.size == SAMPLE_RATE


def test_float_input_is_taken_as_is() -> None:
    """A Sendspin-style float source needs no scaling."""
    frames = np.full(480, 0.5, dtype=np.float32)
    stereo = np.repeat(frames, 2)
    mono = to_mono_48k(stereo.tobytes(), SAMPLE_RATE, 2, 4, float_samples=True)

    assert mono.size == 480
    assert abs(float(mono.mean()) - 0.5) < 1e-6


def test_the_gate_waits_for_a_full_window() -> None:
    """No verdict is asked for until two seconds of audio exist."""
    gate = SpeechGate(8000, 2, 2, float_samples=False)

    gate.feed(_stereo_s16(1.0))
    ready_after_one_second = gate.ready
    gate.feed(_stereo_s16(1.0))
    ready_after_two = gate.ready
    window = gate.window()

    assert ready_after_one_second is False
    assert ready_after_two is True
    assert window.size == int(SAMPLE_RATE * WINDOW)


def test_the_gate_keeps_only_the_newest_audio() -> None:
    """The ring is bounded, however long the session runs."""
    gate = SpeechGate(8000, 2, 2, float_samples=False)

    for _ in range(10):
        gate.feed(_stereo_s16(1.0))

    assert gate._buffer.size <= gate.capacity


def test_the_radio_speech_threshold_can_be_raised() -> None:
    """Radio uses the configured threshold; a live input keeps its eight seconds."""
    assert enter_seconds_for(True) == 3.0
    assert enter_seconds_for(True, 6.0) == 6.0
    assert enter_seconds_for(False, 6.0) == 8.0


def test_the_model_is_pinned_to_a_commit() -> None:
    """The weights are data: a release must not change under a pinned revision."""
    assert MODEL_ID == "laion/clap-htsat-fused"
    assert len(MODEL_REVISION) == 40
    assert all(character in "0123456789abcdef" for character in MODEL_REVISION)
