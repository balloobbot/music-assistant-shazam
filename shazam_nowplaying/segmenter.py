"""
Find the gaps between tracks in a live input.

A turntable at the end of a side, a stylus lifted between two records, a radio
station in dead air: all of them are a drop of level that lasts, and all of them
mean the track that was reported is no longer playing. This module watches the
level of the audio and says when such a drop starts and ends. It does no
recognition, imports nothing from Music Assistant and keeps no history, so the
same code can be driven from the provider, a test or an offline recording.

The detector is relative, not absolute. The groove between two tracks on a
pressing is not silence, it is surface noise 15 to 30 dB below the music, and a
fixed dBFS gate would either miss a quiet pressing or fire on a loud one. Every
frame is therefore compared with the median of the programme heard in the last
ten seconds.
"""

from __future__ import annotations

import math
import sys
from array import array
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

# Level is measured in frames of this length. Short enough to catch a 1 s groove
# gap, long enough that the arithmetic stays cheap on every audio chunk.
FRAME_SECONDS: Final[float] = 0.25
# How far back the reference level reaches.
BACKDROP_SECONDS: Final[float] = 10.0
# A frame this far below the reference is quiet.
DEFAULT_DROP_DB: Final[float] = 15.0
# A quiet run must last this long before it counts as a gap, so one silent
# frame in a gap-less track never moves the card.
DEFAULT_MIN_GAP_SECONDS: Final[float] = 0.6
# A gap this long means the track it interrupted is over. Longer than the gap
# between two tracks on a pressing, so a track change does not clear the card.
DEFAULT_LONG_GAP_SECONDS: Final[float] = 8.0
# A gap ends when the level comes back within this distance of what the silence
# itself was, not of the programme: a needle dropped into a quieter track still
# ends the gap.
CLOSE_DB: Final[float] = 6.0
# ...and only when it stays back: crackle in a run-out groove throws single loud
# frames, and closing the gap on one of them restarts the long-gap timer, so the
# end of a side is never announced.
CLOSE_HOLD_FRAMES: Final[int] = int(0.5 / FRAME_SECONDS)
# Below this the input is idle, not quiet, and nothing is learned from it.
FLOOR_DBFS: Final[float] = -55.0
# A drop gentler than this between two frames is a fade, not a gap.
GRADUAL_DROP_DB: Final[float] = 6.0
# A fade that keeps falling and stays down is a track ending after all: a
# pressing with high surface noise fades into its groove without a cliff.
GRADUAL_OPEN_SECONDS: Final[float] = 2.0
# Only a gap this deep means playback stopped. A quiet passage in the music is
# shallow, and clearing the card because a song went quiet is worse than
# showing the previous title for a few seconds.
DEEP_GAP_DB: Final[float] = 22.0
# A rise this far above the programme means something new and louder started,
# even though nothing fell far enough to register as a gap. Normal dynamics move
# 6 dB around the median, so the threshold has to clear them.
RISE_DB: Final[float] = 10.0
# A rise is only believed when it reaches audible programme: in a silent groove
# a pop is tens of dB above the median and would otherwise wake the caller every
# time the cooldown expired.
RISE_FLOOR_DBFS: Final[float] = -35.0
# ...and when it holds. One 250 ms frame is a click, not a track.
RISE_HOLD_FRAMES: Final[int] = int(1.0 / FRAME_SECONDS)
# At most one rise report per this long, so a loud passage does not wake the
# caller again and again.
RISE_COOLDOWN_SECONDS: Final[float] = 10.0
# Samples out of this many are measured: a level estimate does not need all of them.
SAMPLE_STRIDE: Final[int] = 8
# The reference is meaningless until this much programme has been heard.
MIN_BACKDROP_FRAMES: Final[int] = int(2.0 / FRAME_SECONDS)
# A gap that never ends is closed this long after it started, so a source that
# resumes much quieter can still be recognised again.
MAX_GAP_SECONDS: Final[float] = 300.0
_RING_FRAMES: Final[int] = int(BACKDROP_SECONDS / FRAME_SECONDS)
_GAP_LEVELS: Final[int] = 8


class SegmentEventKind(StrEnum):
    """What happened to the level of the input."""

    GAP_START = "gap_start"
    # The gap has lasted long enough that the track it interrupted is over,
    # whether or not audio has come back yet: a lifted stylus stays silent.
    GAP_LONG = "gap_long"
    GAP_END = "gap_end"
    # The level rose well above the programme without a gap first: a new, louder
    # track has started, as happens when the groove between two songs is shallow.
    LEVEL_RISE = "level_rise"


@dataclass(frozen=True, slots=True)
class SegmentEvent:
    """One transition of the input between playing and not playing."""

    kind: SegmentEventKind
    # Position in the audio, in seconds since the detector was created.
    at: float
    # For GAP_END: how long the quiet run lasted, in seconds.
    duration: float = 0.0
    # For GAP_LONG: how far below the programme the quiet run sits, in dB.
    depth: float = 0.0


def frame_dbfs(pcm: bytes, sample_width: int, *, float_samples: bool) -> float:
    """
    Return the RMS level of one frame of PCM as dBFS.

    :param pcm: Raw little-endian PCM of any supported width.
    :param sample_width: Bytes per sample (2, 3 or 4).
    :param float_samples: True when a 4-byte input is IEEE float rather than int.
    """
    total, count, full_scale = _energy(pcm, sample_width, float_samples=float_samples)
    if count == 0:
        return -math.inf
    rms = math.sqrt(total / count) / full_scale
    if rms <= 0:
        return -math.inf
    return 20.0 * math.log10(rms)


def _energy(pcm: bytes, sample_width: int, *, float_samples: bool) -> tuple[float, int, float]:
    """Return the sum of squares, the sample count and the full scale of a frame."""
    if sample_width == 2:
        return _energy_of_array(pcm, "h", 32768.0)
    if sample_width == 3:
        return _energy_of_int24(pcm)
    if sample_width == 4 and float_samples:
        return _energy_of_array(pcm, "f", 1.0)
    if sample_width == 4:
        return _energy_of_array(pcm, "i", 2147483648.0)
    msg = f"unsupported sample width: {sample_width}"
    raise ValueError(msg)


def _energy_of_array(pcm: bytes, typecode: str, full_scale: float) -> tuple[float, int, float]:
    """Measure every eighth sample of little-endian integer or float PCM."""
    samples = array(typecode)
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    measured = samples[::SAMPLE_STRIDE]
    total = 0.0
    for value in measured:
        total += float(value) * value
    return total, len(measured), full_scale


def _energy_of_int24(pcm: bytes) -> tuple[float, int, float]:
    """Measure every eighth sample of 24-bit PCM, which has no array typecode."""
    offsets = range(0, len(pcm) - 2, 3 * SAMPLE_STRIDE)
    total = 0.0
    for offset in offsets:
        value = int.from_bytes(pcm[offset : offset + 3], "little", signed=True)
        total += float(value) * value
    return total, len(offsets), 8388608.0


class GapDetector:
    """Watch the level of a live input and report the gaps in it."""

    def __init__(  # noqa: PLR0913 - one detector is built per session, once
        self,
        sample_rate: int,
        channels: int,
        sample_width: int = 2,
        *,
        float_samples: bool = False,
        drop_db: float = DEFAULT_DROP_DB,
        min_gap_seconds: float = DEFAULT_MIN_GAP_SECONDS,
        long_gap_seconds: float = DEFAULT_LONG_GAP_SECONDS,
        deep_gap_db: float = DEEP_GAP_DB,
    ) -> None:
        """
        Initialize the detector for one audio format.

        :param sample_rate: Sample rate in Hz.
        :param channels: Number of interleaved channels.
        :param sample_width: Bytes per sample.
        :param float_samples: True when a 4-byte input is IEEE float.
        :param drop_db: How far below the programme a frame must fall to be quiet.
        :param min_gap_seconds: How long a quiet run must last to count as a gap.
        :param long_gap_seconds: How long a gap must last to mean the track is over.
        :param deep_gap_db: How far below the programme a gap must sit to mean playback
            stopped. A run-out groove is quieter than the music but not silent, and a
            deck with a noisy pressing can sit only 15 to 20 dB down.
        """
        if sample_rate <= 0 or channels <= 0 or sample_width <= 0:
            msg = "the audio format must be positive"
            raise ValueError(msg)
        self._frame_bytes = int(sample_rate * FRAME_SECONDS) * sample_width * channels
        if self._frame_bytes <= 0:
            msg = "the frame size must be positive"
            raise ValueError(msg)
        self._sample_width = sample_width
        self._float_samples = float_samples
        self._drop_db = drop_db
        self._deep_gap_db = float(deep_gap_db)
        self._last_rise: float = -math.inf
        self._rise_frames: int = 0
        self._close_frames: int = 0
        self._min_gap_frames = max(1, math.ceil(min_gap_seconds / FRAME_SECONDS))
        self._long_gap = long_gap_seconds
        self._pending = bytearray()
        self._seconds = 0.0
        self._levels: deque[float] = deque(maxlen=_RING_FRAMES)
        self._last_level: float | None = None
        self._quiet_since: float | None = None
        self._quiet_frames = 0
        self._gradual = False
        self._in_gap = False
        self._gap_start = 0.0
        self._gap_reference = 0.0
        self._long_emitted = False
        self._gap_levels: deque[float] = deque(maxlen=_GAP_LEVELS)

    @property
    def seconds(self) -> float:
        """Return how much audio has been fed, in seconds."""
        return self._seconds

    @property
    def in_gap(self) -> bool:
        """Return whether a gap is currently open."""
        return self._in_gap

    @property
    def gap_started_at(self) -> float | None:
        """Return where the open gap started, in audio seconds."""
        return self._gap_start if self._in_gap else None

    @property
    def level_dbfs(self) -> float | None:
        """Return the level of the last complete frame."""
        return self._last_level

    def feed(self, pcm: bytes) -> tuple[SegmentEvent, ...]:
        """
        Measure the audio and return the transitions it caused.

        A caller may hand over any number of bytes; partial frames are kept
        until the next call. The cost is one level estimate per 250 ms of audio.

        :param pcm: Raw little-endian PCM, of the format the detector was built for.
        """
        self._pending += pcm
        events: list[SegmentEvent] = []
        while len(self._pending) >= self._frame_bytes:
            frame = bytes(self._pending[: self._frame_bytes])
            del self._pending[: self._frame_bytes]
            event = self._classify(frame)
            if event is not None:
                events.append(event)
        return tuple(events)

    def _classify(  # noqa: C901, PLR0912, PLR0915 - one pass over the states
        self, frame: bytes
    ) -> SegmentEvent | None:
        """Compare one frame with the programme and open or close a gap."""
        level = frame_dbfs(frame, self._sample_width, float_samples=self._float_samples)
        start = self._seconds
        self._seconds += FRAME_SECONDS
        reference = self._reference()
        event: SegmentEvent | None = None

        if self._in_gap:
            if level > self._close_threshold():
                self._close_frames += 1
            else:
                self._close_frames = 0
            if (
                self._close_frames >= CLOSE_HOLD_FRAMES
                or self._seconds - self._gap_start >= MAX_GAP_SECONDS
            ):
                self._close_frames = 0
                event = SegmentEvent(
                    SegmentEventKind.GAP_END,
                    at=start,
                    duration=start - self._gap_start,
                )
                self._in_gap = False
                self._end_quiet()
                # The next programme sets its own reference: a needle dropped
                # into a much quieter track must not look like another gap.
                self._levels.clear()
            else:
                self._gap_levels.append(level)
                if (
                    not self._long_emitted
                    and self._seconds - self._gap_start >= self._long_gap
                    and self._gap_is_deep()
                ):
                    self._long_emitted = True
                    event = SegmentEvent(
                        SegmentEventKind.GAP_LONG,
                        at=self._seconds,
                        duration=self._seconds - self._gap_start,
                        depth=self._gap_reference - self._gap_level(),
                    )
        elif reference is None or len(self._levels) < MIN_BACKDROP_FRAMES:
            # Nothing to compare against yet, or the input is idle.
            self._end_quiet()
        elif level > reference - self._drop_db:
            rising = level > reference + RISE_DB and level > RISE_FLOOR_DBFS
            if rising:
                self._rise_frames += 1
            else:
                self._rise_frames = 0
            if (
                rising
                and self._rise_frames >= RISE_HOLD_FRAMES
                and (self._seconds - self._last_rise >= RISE_COOLDOWN_SECONDS)
            ):
                # Louder than everything around it, and for long enough to be
                # programme: a new track began without a detachable gap.
                self._last_rise = self._seconds
                self._rise_frames = 0
                event = SegmentEvent(SegmentEventKind.LEVEL_RISE, at=start)
            self._end_quiet()
        else:
            if self._quiet_since is None:
                self._quiet_since = start
                self._quiet_frames = 0
                # A fade crosses the threshold gently, a gap drops off a cliff.
                self._gradual = (
                    self._last_level is not None and self._last_level - level < GRADUAL_DROP_DB
                )
            self._quiet_frames += 1
            self._gap_levels.append(level)
            long_enough = self._quiet_frames >= self._min_gap_frames and (
                not self._gradual or self._quiet_frames * FRAME_SECONDS >= GRADUAL_OPEN_SECONDS
            )
            if long_enough:
                self._in_gap = True
                self._long_emitted = False
                self._gap_start = self._quiet_since
                self._gap_reference = reference
                event = SegmentEvent(SegmentEventKind.GAP_START, at=self._quiet_since)

        self._last_level = level
        if level > FLOOR_DBFS and not self._in_gap:
            self._levels.append(level)
        return event

    def _end_quiet(self) -> None:
        """Forget the quiet run that was being measured."""
        self._quiet_since = None
        self._quiet_frames = 0
        self._gradual = False
        self._gap_levels.clear()

    def _reference(self) -> float | None:
        """Return the median programme level, or None when it cannot be known."""
        if not self._levels:
            return None
        ordered = sorted(self._levels)
        reference = ordered[len(ordered) // 2]
        return reference if reference > FLOOR_DBFS else None

    def _gap_is_deep(self) -> bool:
        """Return whether the open gap is deep enough to mean playback stopped."""
        return self._gap_level() <= self._gap_reference - self._deep_gap_db

    def _gap_level(self) -> float:
        """Return the median level of the quiet frames seen in the open gap."""
        if not self._gap_levels:
            return -math.inf
        ordered = sorted(self._gap_levels)
        return ordered[len(ordered) // 2]

    def _close_threshold(self) -> float:
        """Return the level above which the open gap is over."""
        if not self._gap_levels:
            return FLOOR_DBFS
        ordered = sorted(self._gap_levels)
        silence = ordered[len(ordered) // 2]
        return max(FLOOR_DBFS, silence + CLOSE_DB)
