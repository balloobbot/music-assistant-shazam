"""
Shazam recognition over a rolling PCM window.

Transport agnostic on purpose: nothing here imports Music Assistant, so the same
code can be driven from a test script, a provider, or a plain asyncio loop.

The one hard constraint of the Shazam API is the window length: a signature
covers 12 seconds of audio and from 15 seconds upward Shazam answers "no match"
at all. ``WINDOW_SECONDS`` is therefore a ceiling, not a default to tune up.
"""

from __future__ import annotations

import io
import math
import sys
import wave
from array import array
from dataclasses import dataclass
from typing import Any

# The window Shazam clients send. Longer finds nothing, shorter loses accuracy.
WINDOW_SECONDS = 12.0
# Keep a little more than the window so a recognition never reads a short buffer.
RING_SECONDS = 15.0
# Full scale for signed 16-bit PCM, used to turn RMS into dBFS.
_S16_FULL_SCALE = 32768.0
# Subsampling stride for the RMS estimate: a gate does not need every sample.
_RMS_STRIDE = 4


@dataclass(frozen=True, slots=True)
class Recognition:
    """What Shazam answered, trimmed to what a now-playing card shows."""

    title: str
    artist: str
    album: str | None = None
    artwork_url: str | None = None
    shazam_id: str | None = None
    shazam_url: str | None = None
    # Offset of the matched window inside the reference track, in seconds.
    offset_seconds: float | None = None
    # Time/pitch skew of the match; a wrong answer tends to carry a larger one.
    skew: float | None = None

    @property
    def identity(self) -> tuple[str, str]:
        """Return the pair used to tell one track from the next."""
        return (self.title.casefold(), self.artist.casefold())


def pcm_rms_dbfs(pcm: bytes, sample_width: int = 2) -> float:
    """
    Return the RMS level of signed little-endian PCM as dBFS.

    :param pcm: Raw PCM bytes.
    :param sample_width: Bytes per sample (2 = signed 16-bit).
    """
    if sample_width != 2:
        msg = f"rms only supports 16-bit PCM, got {sample_width} bytes per sample"
        raise ValueError(msg)
    if len(pcm) < sample_width:
        return -math.inf
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    # Byteswap on big-endian hosts so the samples read as little-endian.
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return -math.inf
    total = 0
    count = 0
    for index in range(0, len(samples), _RMS_STRIDE):
        value = samples[index]
        total += value * value
        count += 1
    if count == 0:
        return -math.inf
    rms = math.sqrt(total / count)
    if rms <= 0:
        return -math.inf
    return 20.0 * math.log10(rms / _S16_FULL_SCALE)


def downconvert_to_s16(pcm: bytes, sample_width: int, *, float_samples: bool) -> bytes:
    """
    Convert PCM of any width to signed 16-bit, which is what Shazam's decoder takes.

    Live sources rarely hand over 16-bit audio: a Sendspin source sends 32-bit
    float, so the window is converted once per recognition rather than on every
    chunk.

    :param pcm: Raw little-endian PCM bytes.
    :param sample_width: Bytes per sample of the input (2, 3 or 4).
    :param float_samples: True when a 4-byte input is IEEE float rather than int.
    """
    if sample_width == 2:
        return pcm
    if sample_width == 3:
        # 24-bit little-endian: the upper two bytes of each sample are the s16 value
        usable = len(pcm) - len(pcm) % 3
        trimmed = bytearray(usable // 3 * 2)
        for index in range(0, usable, 3):
            offset = index // 3 * 2
            trimmed[offset] = pcm[index + 1]
            trimmed[offset + 1] = pcm[index + 2]
        return bytes(trimmed)
    if sample_width == 4:
        if float_samples:
            floats: array[float] = array("f")
            floats.frombytes(pcm[: len(pcm) - len(pcm) % 4])
            if sys.byteorder == "big":
                floats.byteswap()
            from_float = array("h", (int(max(-1.0, min(1.0, value)) * 32767) for value in floats))
            if sys.byteorder == "big":
                from_float.byteswap()
            return from_float.tobytes()
        integers: array[int] = array("i")
        integers.frombytes(pcm[: len(pcm) - len(pcm) % 4])
        if sys.byteorder == "big":
            integers.byteswap()
        from_int = array("h", (value >> 16 for value in integers))
        if sys.byteorder == "big":
            from_int.byteswap()
        return from_int.tobytes()
    msg = f"unsupported sample width: {sample_width}"
    raise ValueError(msg)


def to_wav_bytes(pcm: bytes, sample_rate: int, channels: int, bit_depth: int = 16) -> bytes:
    """
    Wrap raw PCM in a WAV header so Shazam's decoder accepts it.

    Shazam's decoder rejects a WAV whose header carries streaming placeholder
    sizes (the kind ``ffmpeg -f wav -`` writes), so the frame count must be
    known before the header is written. Building the file in memory guarantees
    that.

    :param pcm: Raw little-endian PCM bytes.
    :param sample_rate: Sample rate in Hz.
    :param channels: Number of interleaved channels.
    :param bit_depth: Bits per sample.
    """
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(bit_depth // 8)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class PcmRing:
    """A fixed-size buffer of the most recent PCM audio, frame aligned."""

    def __init__(self, capacity_bytes: int, frame_size: int, sample_rate: int) -> None:
        """
        Initialize the ring.

        :param capacity_bytes: How much audio to keep, in bytes.
        :param frame_size: Bytes per sample frame (sample width * channels).
        :param sample_rate: Sample rate in Hz, used only to report the duration.
        """
        if frame_size <= 0:
            msg = "frame_size must be positive"
            raise ValueError(msg)
        self._frame_size = frame_size
        self._sample_rate = sample_rate
        self._bytes_per_second = sample_rate * frame_size
        self._capacity = max(frame_size, capacity_bytes - capacity_bytes % frame_size)
        self._buffer = bytearray()

    @classmethod
    def for_format(
        cls,
        sample_rate: int,
        channels: int,
        seconds: float = RING_SECONDS,
        sample_width: int = 2,
    ) -> PcmRing:
        """Build a ring that holds ``seconds`` of PCM of the given format."""
        frame_size = sample_width * channels
        return cls(int(sample_rate * frame_size * seconds), frame_size, sample_rate)

    def __len__(self) -> int:
        """Return the number of bytes currently held."""
        return len(self._buffer)

    @property
    def seconds(self) -> float:
        """Return how much audio the ring currently holds, in seconds."""
        frames = len(self._buffer) / self._frame_size
        return frames / self._sample_rate

    def write(self, pcm: bytes) -> None:
        """Append PCM, dropping the oldest audio beyond the capacity."""
        usable = len(pcm) - len(pcm) % self._frame_size
        if usable <= 0:
            return
        self._buffer += pcm[:usable]
        excess = len(self._buffer) - self._capacity
        if excess > 0:
            excess += (-excess) % self._frame_size
            del self._buffer[:excess]

    def read_last(self, seconds: float) -> bytes:
        """Return up to ``seconds`` of the newest audio, as whole frames."""
        wanted = int(seconds * self._bytes_per_second)
        wanted -= wanted % self._frame_size
        usable = len(self._buffer) - len(self._buffer) % self._frame_size
        if wanted >= usable:
            return bytes(self._buffer[:usable])
        start = usable - wanted
        start -= start % self._frame_size
        return bytes(self._buffer[start:usable])

    def clear(self) -> None:
        """Drop everything held."""
        self._buffer.clear()


def _artwork_from_track(track: Any) -> str | None:
    """Return the cover art URL, from the typed model or the raw payload."""
    for key in ("photo_url", "artwork_url"):
        value = _get(track, key)
        if value:
            return str(value).strip() or None
    images = _get(track, "images")
    if isinstance(images, dict):
        for key in ("coverarthq", "coverart", "background"):
            value = images.get(key)
            if value:
                return str(value).strip() or None
    return None


def _album_from_sections(sections: Any) -> str | None:
    """Return the album title Shazam repeats in the SONG section metadata."""
    if not isinstance(sections, list):
        return None
    for section in sections:
        section_type = getattr(section, "type", None) or (
            section.get("type") if isinstance(section, dict) else None
        )
        if section_type != "SONG":
            continue
        metadata = getattr(section, "metadata", None) or (
            section.get("metadata") if isinstance(section, dict) else None
        )
        for item in metadata or []:
            title = getattr(item, "title", None) or (
                item.get("title") if isinstance(item, dict) else None
            )
            text = getattr(item, "text", None) or (
                item.get("text") if isinstance(item, dict) else None
            )
            if title == "Album" and text:
                return str(text).strip() or None
    return None


def _get(container: Any, key: str) -> Any:
    """Read a field from a pydantic model or a plain dict."""
    if container is None:
        return None
    return getattr(container, key, None) if not isinstance(container, dict) else container.get(key)


def parse_result(result: Any) -> Recognition | None:
    """
    Map a shazamio answer to a Recognition, or None when nothing matched.

    Accepts the typed model shazamio returns and the plain dict newer or older
    releases may produce, so a library update cannot silently break the parse.

    :param result: The value ``Shazam.recognize`` returned.
    """
    track = _get(result, "track")
    if track is None:
        return None
    title = str(_get(track, "title") or "").strip()
    if not title:
        return None
    artist = str(_get(track, "subtitle") or "").strip()
    matches = _get(result, "matches") or []
    offset = _get(matches[0], "offset") if matches else None
    skew = _get(matches[0], "time_skew") if matches else None
    shazam_key = _get(track, "key")
    return Recognition(
        title=title,
        artist=artist,
        album=_album_from_sections(_get(track, "sections")),
        artwork_url=_artwork_from_track(track),
        shazam_id=str(shazam_key) if shazam_key is not None else None,
        shazam_url=(
            str(_get(track, "shazam_url") or "").strip()
            or (f"https://www.shazam.com/track/{shazam_key}" if shazam_key is not None else None)
        ),
        offset_seconds=float(offset) if offset is not None else None,
        skew=float(skew) if skew is not None else None,
    )


async def identify(
    shazam: Any,
    pcm: bytes,
    sample_rate: int,
    channels: int,
    bit_depth: int = 16,
) -> Recognition | None:
    """
    Recognise the newest audio in a PCM buffer.

    :param shazam: A ready ``shazamio.Shazam`` client, reused across calls.
    :param pcm: Raw PCM bytes; only the last 12 seconds are sent.
    :param sample_rate: Sample rate in Hz.
    :param channels: Number of interleaved channels.
    :param bit_depth: Bits per sample.
    """
    frame_size = (bit_depth // 8) * channels
    max_bytes = int(sample_rate * WINDOW_SECONDS) * frame_size
    window = pcm[-max_bytes:] if len(pcm) > max_bytes else pcm
    window = window[: len(window) - len(window) % frame_size]
    if not window:
        return None
    wav = to_wav_bytes(window, sample_rate, channels, bit_depth)
    return parse_result(await shazam.recognize(wav))
