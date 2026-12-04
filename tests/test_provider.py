"""
Integration tests of the provider against the real Music Assistant base class.

These need ``music_assistant`` importable, so they only run inside an MA
environment (a checkout, or the beta container). The standalone recogniser
tests next to this file run anywhere.

The Shazam client is faked: what is under test is the provider's own logic —
lifecycle, silence gate, consensus, reporting — not Shazam.
"""

from __future__ import annotations

import asyncio
import math
import struct
import tempfile
import time
from array import array
from collections import deque
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("music_assistant")

from music_assistant_models.config_entries import ProviderConfig
from music_assistant_models.enums import (
    ContentType,
    MediaType,
    PlayerType,
    ProviderStage,
    ProviderType,
    StreamType,
)
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.provider import ProviderManifest
from music_assistant_models.streamdetails import StreamDetails, StreamMetadata

from shazam_nowplaying.constants import (
    ANNOUNCE_EVENT_TYPE,
    ANNOUNCE_MODE_CHIME,
    ANNOUNCE_MODE_CHIME_TEXT,
    ANNOUNCE_MODE_OFF,
    ANNOUNCE_MODE_TEXT,
    ANNOUNCE_REASON_GAP,
    ANNOUNCE_REASON_REPEAT,
    CONF_ANNOUNCE,
    CONF_ANNOUNCE_AFTER,
    CONF_ANNOUNCE_CHIME_URL,
    CONF_ANNOUNCE_EVENT,
    CONF_ANNOUNCE_MODE,
    CONF_ANNOUNCE_REPEAT,
    CONF_ANNOUNCE_REPEAT_INTERVAL,
    CONF_ANNOUNCE_REPEAT_MAX,
    CONF_ANNOUNCE_TTS,
    CONF_GAP_DROP,
    CONF_RADIO_GAP_DROP,
    CONF_SPEECH,
    DEFAULT_ANNOUNCE_CHIME_URL,
)
from shazam_nowplaying.provider import ShazamNowPlayingProvider
from shazam_nowplaying.recognizer import Recognition, downconvert_to_s16
from shazam_nowplaying.segmenter import SegmentEvent, SegmentEventKind

PCM = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=8000, bit_depth=16, channels=2)
SECOND = PCM.sample_rate * PCM.channels * 2
ANSWER = {
    "matches": [{"id": "1", "offset": 42.0, "timeskew": 0.0002}],
    "track": {
        "key": "813096976",
        "title": "Wódeczka",
        "subtitle": "Nocny Kochanek",
        "images": {"coverarthq": "https://example.test/cover.jpg"},
        "sections": [{"type": "SONG", "metadata": [{"title": "Album", "text": "Urwany film"}]}],
    },
}


class FakeMass:
    """The small part of MusicAssistant a provider touches while recognising."""

    def __init__(self) -> None:
        """Build the fake controller surface the provider talks to."""
        self.cache = MagicMock()
        # the server's storage directory, which the diagnostic dump writes under
        self.storage_path = tempfile.gettempdir()
        self.config = MagicMock()
        self.config.get_raw_core_config_value = MagicMock(return_value=None)
        self.get_provider: Any = MagicMock(return_value=None)
        self.get_providers_supporting_feature: Any = MagicMock(return_value=[])
        self.players: Any = MagicMock()
        self.streams = MagicMock()
        self.music = MagicMock()
        self.music.get_library_item_by_prov_id = AsyncMock(
            return_value=SimpleNamespace(name="Radio Freccia")
        )
        self.streams.audio_analysis.get_audio_analysis_version = AsyncMock(return_value=None)
        self.shown: list[tuple[str, StreamMetadata]] = []
        self.accept = True

        def show(_provider: Any, session_key: str, metadata: StreamMetadata) -> bool:
            self.shown.append((session_key, metadata))
            return self.accept

        self.streams.audio_analysis.show_stream_metadata = show

    def create_task(self, coro: Any) -> asyncio.Task[Any]:
        """Run provider tasks on the test loop."""
        return asyncio.create_task(coro)


class SequenceShazam:
    """A Shazam client that answers from a script, then matches nothing."""

    def __init__(self, answers: list[Any]) -> None:
        """Keep the script and a request counter."""
        self.answers = list(answers)
        self.calls = 0

    async def recognize(self, data: bytes) -> Any:
        """Answer with the next scripted result, or nothing."""
        self.calls += 1
        return self.answers.pop(0) if self.answers else None

    async def close(self) -> None:
        """Match the real client's teardown."""
        return


class FakeShazam:
    """A Shazam client that answers the same track every time."""

    def __init__(self, answer: Any = None) -> None:
        """Keep the canned answer and a request counter."""
        self.answer = ANSWER if answer is None else answer
        self.calls = 0
        self.data: bytes | None = None

    async def recognize(self, data: bytes) -> Any:
        """Count the request, keep the audio it was asked about, and answer."""
        self.calls += 1
        self.data = data
        return self.answer

    async def close(self) -> None:
        """Match the real client's teardown."""
        return


def _provider(mass: FakeMass | None = None) -> ShazamNowPlayingProvider:
    """Build a provider with test defaults and a fake mass."""
    config = ProviderConfig(
        type=ProviderType.AUDIO_ANALYSIS,
        domain="shazam_nowplaying",
        instance_id="shazam_nowplaying--test",
        values={},
    )
    manifest = ProviderManifest(
        type=ProviderType.AUDIO_ANALYSIS,
        domain="shazam_nowplaying",
        name="Shazam Now Playing",
        description="test",
        codeowners=["@test"],
        stage=ProviderStage.EXPERIMENTAL,
    )
    provider = ShazamNowPlayingProvider(mass or FakeMass(), manifest, config)
    # Config entries are persisted through the mass config store in real life; the
    # defaults are what these tests exercise.
    _set_config(provider)
    return provider


def _set_config(provider: ShazamNowPlayingProvider, **overrides: Any) -> None:
    """Replace the persisted config lookup with what a test needs."""
    cast("Any", provider).get_config_value = lambda key, default=None, **_: overrides.get(
        key, default
    )


def _streamdetails(media_type: MediaType = MediaType.AUDIO_SOURCE) -> StreamDetails:
    """Return the stream details of a live source."""
    return StreamDetails(
        provider="sendspin--test",
        item_id="turntable",
        audio_format=PCM,
        media_type=media_type,
        stream_type=StreamType.CUSTOM,
    )


def _tone_float(seconds: float) -> bytes:
    """Return a loud float32 tone, the format a Sendspin source declares."""
    frame = struct.pack("<ff", 0.6, 0.6)
    return frame * int(PCM.sample_rate * seconds)


def _tone(seconds: float) -> bytes:
    """Return a loud square wave so the silence gate lets it through."""
    frames = int(PCM.sample_rate * seconds)
    sample = struct.pack("<h", 20000) * PCM.channels
    return sample * frames


async def _wait_for(predicate: Any, timeout: float = 3.0) -> None:
    """Wait until the predicate holds, or fail the test."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_recognises_and_reports_a_live_source() -> None:
    """Audio above the gate is recognised and reported to the player."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "session-1"

    assert await provider.start_analysis(session_id, _streamdetails(), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (key, metadata) = mass.shown[0]
    assert key == session_id
    assert (metadata.title, metadata.artist) == ("Wódeczka", "Nocny Kochanek")
    assert metadata.album == "Urwany film"
    assert metadata.image_url == "https://example.test/cover.jpg"
    await provider.cancel(session_id)


async def test_silence_is_never_sent() -> None:
    """A silent live source costs no Shazam request."""
    mass = FakeMass()
    provider = _provider(mass)
    shazam = FakeShazam()
    provider._shazam = shazam
    session_id = "session-2"

    await provider.start_analysis(session_id, _streamdetails(), PCM)
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, b"\x00" * SECOND * 13)
    await asyncio.sleep(0.3)

    assert shazam.calls == 0
    assert mass.shown == []
    await provider.cancel(session_id)


async def test_two_answers_can_be_required() -> None:
    """With consensus raised to two, one answer is not enough."""
    mass = FakeMass()
    provider = _provider(mass)
    shazam = FakeShazam()
    _set_config(provider, consensus=2)
    provider._shazam = shazam
    session_id = "session-3"

    await provider.start_analysis(session_id, _streamdetails(), PCM)
    state = provider._state[session_id]
    state.interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: shazam.calls == 1)
    assert mass.shown == []

    await _wait_for(lambda: bool(mass.shown))
    await provider.cancel(session_id)


async def test_a_refused_report_stops_recognition() -> None:
    """When the source reports its own metadata the recogniser stands down."""
    mass = FakeMass()
    mass.accept = False
    provider = _provider(mass)
    shazam = FakeShazam()
    provider._shazam = shazam
    session_id = "session-4"

    await provider.start_analysis(session_id, _streamdetails(), PCM)
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: provider._state[session_id].stopped)
    calls = shazam.calls
    await asyncio.sleep(0.2)

    assert shazam.calls == calls
    await provider.cancel(session_id)


async def test_only_live_sources_are_accepted() -> None:
    """A track is not a live source and is left to the analysing providers."""
    provider = _provider()
    provider._shazam = FakeShazam()

    assert await provider.start_analysis("s", _streamdetails(MediaType.TRACK), PCM) is False
    assert provider._state == {}


async def test_an_unsupported_bit_depth_is_declined() -> None:
    """A width that cannot be converted to 16-bit is declined up front."""
    provider = _provider()
    provider._shazam = FakeShazam()
    details = _streamdetails()
    details.audio_format = AudioFormat(
        content_type=ContentType.PCM_S16LE, sample_rate=8000, bit_depth=8, channels=2
    )

    assert await provider.start_analysis("s", details, details.audio_format) is False


async def test_finalize_stores_nothing() -> None:
    """A live source produces no analysis row."""
    provider = _provider()
    provider._shazam = FakeShazam()

    assert await provider._finalize("nope") is None


async def test_radio_is_recognised_by_default() -> None:
    """A radio station that sends no metadata is recognised like a live source."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "radio-1"
    details = _streamdetails(MediaType.RADIO)
    details.duration = None

    assert await provider.start_analysis(session_id, details, PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (_, metadata) = mass.shown[0]
    assert metadata.title == "Wódeczka"
    await provider.cancel(session_id)


async def test_radio_can_be_switched_off() -> None:
    """With the option off, only live sources are recognised."""
    provider = _provider()
    provider._shazam = FakeShazam()
    _set_config(provider, radio=False)

    assert await provider.start_analysis("r", _streamdetails(MediaType.RADIO), PCM) is False
    assert await provider.start_analysis("s", _streamdetails(), PCM) is True


async def test_a_float_source_is_converted_and_recognised() -> None:
    """A 32-bit float source is downconverted before it reaches Shazam."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    audio_format = AudioFormat(
        content_type=ContentType.PCM_F32LE, sample_rate=8000, bit_depth=32, channels=2
    )
    details = StreamDetails(
        provider="sendspin--test",
        item_id="turntable",
        audio_format=audio_format,
        media_type=MediaType.AUDIO_SOURCE,
        stream_type=StreamType.CUSTOM,
    )
    session_id = "float-1"

    assert await provider.start_analysis(session_id, details, audio_format) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone_float(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (_, metadata) = mass.shown[0]
    assert metadata.title == "Wódeczka"
    # The window handed to Shazam must be the float converted as float: a 0.6
    # amplitude tone is about -4.4 dBFS. Read as int32 it pins near -6 dBFS
    # whatever the input level, which is the bug this guards against.
    assert provider._shazam.data is not None
    samples = array("h")
    samples.frombytes(provider._shazam.data)
    rms = (sum(sample * sample for sample in samples) / len(samples)) ** 0.5
    assert -5.5 < 20 * math.log10(rms / 32768) < -3.0
    await provider.cancel(session_id)


async def test_preparing_a_window_does_not_stall_the_event_loop(monkeypatch: Any) -> None:
    """The window is converted in a thread, so the server keeps feeding its players."""

    def slow_convert(pcm: bytes, sample_width: int, *, float_samples: bool) -> bytes:
        # As slow as a 12 s window takes in Python on a small ARM host
        time.sleep(0.5)
        return downconvert_to_s16(pcm, sample_width, float_samples=float_samples)

    monkeypatch.setattr("shazam_nowplaying.provider.downconvert_to_s16", slow_convert)
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    audio_format = AudioFormat(
        content_type=ContentType.PCM_F32LE, sample_rate=8000, bit_depth=32, channels=2
    )
    details = StreamDetails(
        provider="sendspin--test",
        item_id="turntable",
        audio_format=audio_format,
        media_type=MediaType.AUDIO_SOURCE,
        stream_type=StreamType.CUSTOM,
    )
    session_id = "stall-1"
    longest = 0.0

    async def tick() -> None:
        nonlocal longest
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest = max(longest, now - last)
            last = now

    ticker = asyncio.create_task(tick())
    assert await provider.start_analysis(session_id, details, audio_format) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone_float(13.0))
    await _wait_for(lambda: bool(mass.shown))
    ticker.cancel()
    await provider.cancel(session_id)

    assert longest < 0.25


async def test_a_known_track_is_checked_rarely_until_its_end() -> None:
    """The middle of a track is checked rarely; from the arm point it is quick again."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "cadence-1"

    assert await provider.start_analysis(session_id, _streamdetails(), PCM) is True
    state = provider._state[session_id]
    state.interval = 25.0
    state.fast_interval = 12.0
    state.quiet_interval = 90.0
    state.arm_percent = 80.0
    state.settled_offset = 45.0

    result = Recognition(title="Move On Up", artist="Curtis Mayfield", offset_seconds=60.0)
    state.reported = result.identity
    state.recent.append(result.identity)
    state.track_key = result.identity
    state.track_duration = 200.0
    state.track_offset = 60.0
    state.track_started_at = time.monotonic()

    # 30 % into a known 200 s track: nothing can change, so wait the quiet interval.
    assert provider._interval_for(state, result) == pytest.approx(90.0)

    # 82 % in: the run-out and the next track are close, so ask quickly again.
    state.track_offset = 164.0
    state.track_started_at = time.monotonic()
    assert provider._interval_for(state, result) == pytest.approx(12.0)

    # A record the library does not know falls back to the fixed arm offset.
    state.track_duration = None
    state.arm_offset = 180.0
    state.track_offset = 30.0
    state.track_started_at = time.monotonic()
    assert provider._interval_for(state, result) == pytest.approx(90.0)
    state.track_offset = 181.0
    state.track_started_at = time.monotonic()
    assert provider._interval_for(state, result) == pytest.approx(12.0)

    # Never sleep past the arm point: 159s of a 208s track arms at 166s.
    state.track_duration = 208.0
    state.arm_offset = 180.0
    state.end_margin = 15.0
    state.track_offset = 159.0
    state.track_started_at = time.monotonic()
    assert provider._interval_for(state, result) == pytest.approx(7.0, abs=0.5)

    # Nor past the point the track must have ended: with a late arm point the end
    # margin is what wins (208 - 180 - 15 = 13 s, versus 17.6 s to the arm point).
    state.arm_percent = 95.0
    state.track_offset = 180.0
    state.track_started_at = time.monotonic()
    assert provider._interval_for(state, result) == pytest.approx(13.0, abs=0.5)

    await provider.cancel(session_id)


async def test_the_station_name_joins_the_album_line() -> None:
    """A recognised track keeps showing which station it came from."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "radio-label"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (_, metadata) = mass.shown[0]
    assert metadata.album == "Urwany film · Radio Freccia"
    await provider.cancel(session_id)


async def test_the_source_name_can_be_switched_off() -> None:
    """With the option off the album line holds only the album."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    _set_config(provider, source_label=False)
    session_id = "radio-nolabel"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (_, metadata) = mass.shown[0]
    assert metadata.album == "Urwany film"
    await provider.cancel(session_id)


ANSWER_AT_START = {
    **ANSWER,
    "matches": [{"id": "1", "offset": 4.0, "timeskew": 0.0002}],
}


async def test_a_long_gap_falls_back_to_the_station() -> None:
    """When a record ends, the card shows the source again instead of the last track."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "gap-reset"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    assert mass.shown[-1][1].title == "Wódeczka"

    await provider.process_pcm_chunk(session_id, b"\x00" * SECOND * 10)

    await _wait_for(lambda: len(mass.shown) == 2)
    assert mass.shown[-1][1].title == "Radio Freccia"
    await provider.cancel(session_id)


async def test_a_short_gap_keeps_the_track() -> None:
    """A gap between two tracks is too short to clear the card."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "gap-short"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    await provider.process_pcm_chunk(session_id, b"\x00" * SECOND)
    await asyncio.sleep(0.2)

    assert len(mass.shown) == 1
    assert mass.shown[0][1].title == "Wódeczka"
    await provider.cancel(session_id)


async def test_a_gap_relocks_on_one_answer() -> None:
    """After a gap, a match at the start of a track is reported at once."""
    mass = FakeMass()
    provider = _provider(mass)
    shazam = FakeShazam(ANSWER_AT_START)
    provider._shazam = shazam
    _set_config(provider, consensus=2)
    session_id = "gap-relock"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    # No interval request may fire any more: only the gap can wake the loop.
    provider._state[session_id].interval = 30.0

    await provider.process_pcm_chunk(session_id, b"\x00" * SECOND * 10)
    await provider.process_pcm_chunk(session_id, _tone(13.0))

    await _wait_for(lambda: len(mass.shown) == 3)
    assert shazam.calls == 3
    assert mass.shown[-1][1].title == "Wódeczka"
    await provider.cancel(session_id)


async def test_a_mid_track_match_after_a_gap_still_needs_two() -> None:
    """A match deep inside a track says nothing about a track starting, so it waits."""
    mass = FakeMass()
    provider = _provider(mass)
    shazam = FakeShazam()
    _set_config(provider, consensus=2)
    provider._shazam = shazam
    session_id = "gap-skipped"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    provider._state[session_id].interval = 30.0

    await provider.process_pcm_chunk(session_id, b"\x00" * SECOND * 10)
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await asyncio.sleep(0.3)

    assert shazam.calls == 3
    assert len(mass.shown) == 2
    assert mass.shown[-1][1].title == "Radio Freccia"
    await provider.cancel(session_id)


async def test_a_station_that_matches_nothing_shows_its_name() -> None:
    """An advert or a talk break clears the song, and the next match brings it back."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = SequenceShazam([ANSWER, ANSWER, None, None, ANSWER])
    session_id = "talk-1"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    assert mass.shown[-1][1].title == "Wódeczka"

    await _wait_for(lambda: len(mass.shown) == 2)
    assert mass.shown[-1][1].title == "Radio Freccia"

    await _wait_for(lambda: len(mass.shown) == 3)
    assert mass.shown[-1][1].title == "Wódeczka"
    await provider.cancel(session_id)


async def test_a_live_source_keeps_its_track_when_nothing_matches() -> None:
    """A record Shazam cannot identify is still playing; only a station falls back."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = SequenceShazam([ANSWER, ANSWER, None, None, None])
    session_id = "talk-line-in"

    assert await provider.start_analysis(session_id, _streamdetails(), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    await asyncio.sleep(0.3)

    assert len(mass.shown) == 1
    assert mass.shown[0][1].title == "Wódeczka"
    await provider.cancel(session_id)


async def test_the_talk_fallback_can_be_switched_off() -> None:
    """With the option off the last title stays, however long nothing matches."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = SequenceShazam([ANSWER, ANSWER, None, None, None])
    _set_config(provider, radio_talk_fallback=False)
    session_id = "talk-off"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    await asyncio.sleep(0.3)

    assert len(mass.shown) == 1
    await provider.cancel(session_id)


async def test_settings_apply_without_dropping_the_session() -> None:
    """Saving settings must not end recognition: MA does not re-attach a playing source."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "settings"
    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    _set_config(provider, interval=40, fast_interval=9)
    config = ProviderConfig(
        type=ProviderType.AUDIO_ANALYSIS,
        domain="shazam_nowplaying",
        instance_id="shazam_nowplaying--test",
        values={},
    )
    await provider.update_config(config, {"values/interval"})

    state = provider._state[session_id]
    assert state.interval == 40.0
    assert state.fast_interval == 9.0
    await provider.cancel(session_id)


def test_speech_detection_follows_the_source_scope() -> None:
    """Radio and casts get CLAP by default; a turntable does not."""
    provider = _provider()
    radio: Any = SimpleNamespace(media_type=MediaType.RADIO, provider="tunein--test")
    line_in: Any = SimpleNamespace(media_type=MediaType.AUDIO_SOURCE, provider="sendspin--test")
    cast: Any = SimpleNamespace(
        media_type=MediaType.AUDIO_SOURCE, provider="airplay_receiver--test"
    )

    assert provider._speech_wanted(radio) is True
    assert provider._speech_wanted(cast) is True
    assert provider._speech_wanted(line_in) is False

    _set_config(provider, speech_detection="all")
    assert provider._speech_wanted(line_in) is True

    _set_config(provider, speech_detection="off")
    assert provider._speech_wanted(radio) is False


async def test_speech_detection_is_skipped_when_memory_is_short(monkeypatch: Any) -> None:
    """A host without room for the model keeps recognising, just without CLAP."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    monkeypatch.setattr("shazam_nowplaying.provider.available_memory_mb", lambda: 200)
    session_id = "low-mem"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    assert provider._state[session_id].speech is None
    await provider.cancel(session_id)


async def test_speech_detection_starts_when_memory_is_plenty(monkeypatch: Any) -> None:
    """With room to spare the gate is created, but only once a report is accepted."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    monkeypatch.setattr("shazam_nowplaying.provider.available_memory_mb", lambda: 8000)
    session_id = "plenty"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    state = provider._state[session_id]
    assert state.speech is None, "CLAP must not load before the station is accepted"

    provider._enable_speech(session_id, state)
    assert cast("Any", state).speech is not None
    await provider.cancel(session_id)


async def test_a_live_input_that_matches_nothing_shows_its_name() -> None:
    """A stylus in the run-out matches nothing; three misses clear the card."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = SequenceShazam([ANSWER, None, None, None])
    source = SimpleNamespace(item_id="turntable", name="Line-in", owner_player_id=None)

    class _SourceProvider:
        async def get_audio_sources(self) -> list[SimpleNamespace]:
            """Return the one input the plugin exposes."""
            return [source]

    mass.get_provider = lambda _provider_id: _SourceProvider()
    mass.players = SimpleNamespace(
        get_audio_source_name=lambda _source, _pid: "Line-in (Turntable Pi)"
    )
    session_id = "run-out"

    assert await provider.start_analysis(session_id, _streamdetails(), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))
    assert mass.shown[-1][1].title == "Wódeczka"

    await _wait_for(lambda: len(mass.shown) == 2)
    assert mass.shown[-1][1].title == "Line-in (Turntable Pi)"
    await provider.cancel(session_id)


def test_a_flat_input_is_recognised() -> None:
    """A level that never moves is the signature of a clipped or humming input."""
    provider = _provider()

    assert provider._is_flat(deque([-6.0] * 10, maxlen=10)) is True
    assert provider._is_flat(deque([-6.0] * 9, maxlen=10)) is False
    assert provider._is_flat(deque([-6.0, -12.0], maxlen=2)) is False


async def test_diagnostics_report_the_input_health() -> None:
    """The provider exposes level, peak and clipped share for each session."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    session_id = "diag"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    diagnostics = await provider.get_diagnostics()
    session = diagnostics["sessions"][session_id]
    assert session["peak_dbfs"] > -20
    # the synthetic tone is a constant level, so its mean is the tone itself
    assert session["dc_dbfs"] > -10
    assert session["clipped_share"] == 0.0
    assert session["showing_source_name"] is False
    await provider.cancel(session_id)


def test_peak_and_clip_are_measured() -> None:
    """A signal pinned at full scale is reported as clipped."""
    provider = _provider()

    quiet = struct.pack("<h", 1000) * 480
    peak, mean, clipped = provider._window_stats(quiet)
    assert peak < -20
    assert clipped == 0.0

    loud = struct.pack("<h", 32767) * 480
    peak, mean, clipped = provider._window_stats(loud)
    assert peak > -0.1
    assert clipped == 1.0

    offset = struct.pack("<h", 16384) * 480  # half scale, no music
    peak, mean, clipped = provider._window_stats(offset)
    assert -6.1 < peak < -5.9
    assert -6.1 < mean < -5.9
    assert clipped == 0.0


def test_an_unsettled_answer_is_checked_again_quickly() -> None:
    """Quick polls while a track is new or unresolved, normal once it is settled."""
    provider = _provider()
    result = Recognition(title="Zick Zack", artist="Rammstein", offset_seconds=5.0)
    state: Any = SimpleNamespace(
        reported=result.identity,
        recent=deque([result.identity], maxlen=2),
        fast_interval=6.0,
        settled_offset=45.0,
        interval=25.0,
        misses=0,
        talk_after_misses=2,
        # No track length known here, so the cadence falls back to the interval.
        track_offset=None,
        track_started_at=None,
        track_duration=None,
        quiet_interval=90.0,
        arm_percent=80.0,
        idle=False,
        idle_interval=300.0,
    )

    assert provider._interval_for(state, result) == 6.0
    state.recent.append(result.identity)
    assert provider._interval_for(state, result) == 6.0

    deep = Recognition(title="Zick Zack", artist="Rammstein", offset_seconds=120.0)
    assert provider._interval_for(state, deep) == 25.0

    other = Recognition(title="Zeit", artist="Rammstein", offset_seconds=200.0)
    assert provider._interval_for(state, other) == 6.0

    assert provider._interval_for(state, None) == 6.0
    state.misses = 2
    assert provider._interval_for(state, None) == 25.0


def test_a_new_track_at_its_start_is_reported_at_once() -> None:
    """A different title that matched near its beginning is a change, not a vote."""
    provider = _provider()
    state: Any = SimpleNamespace(
        relock_single=False,
        reported=("old title", "old artist"),
        recent=deque([("old title", "old artist")], maxlen=2),
        fast_path=False,
        fast_relock=True,
        fast_relock_offset=30.0,
    )

    result = Recognition(title="New", artist="Band", offset_seconds=8.0)

    assert provider._accept(state, result) is True


def test_a_new_track_mid_way_needs_the_usual_agreement() -> None:
    """A match deep inside a different track could be a false positive, so it waits."""
    provider = _provider()
    state: Any = SimpleNamespace(
        relock_single=False,
        reported=("old title", "old artist"),
        recent=deque([("old title", "old artist")], maxlen=2),
        fast_path=False,
        fast_relock=True,
        fast_relock_offset=30.0,
    )

    result = Recognition(title="New", artist="Band", offset_seconds=120.0)

    assert provider._accept(state, result) is False


def test_one_answer_restores_the_song_after_a_talk_break() -> None:
    """Coming back from an advert, the station is clearly playing a song."""
    provider = _provider()
    state: Any = SimpleNamespace(
        relock_single=True,
        recent=deque(maxlen=2),
        fast_path=False,
        fast_relock=True,
        fast_relock_offset=30.0,
    )
    result = Recognition(title="Zick Zack", artist="Rammstein")

    assert provider._accept(state, result) is True
    assert state.relock_single is False


async def test_a_line_in_is_labelled_with_its_device() -> None:
    """An input named "Line-in" is shown with the device it belongs to."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    source = SimpleNamespace(item_id="turntable", name="Line-in", owner_player_id=None)

    class _SourceProvider:
        async def get_audio_sources(self) -> list[SimpleNamespace]:
            """Return the one input the plugin exposes."""
            return [source]

    mass.get_provider = lambda _provider_id: _SourceProvider()
    mass.players = SimpleNamespace(
        get_audio_source_name=lambda _source, _pid: "Line-in (Turntable Pi)"
    )
    session_id = "vinyl-label"

    assert await provider.start_analysis(session_id, _streamdetails(), PCM) is True
    provider._state[session_id].interval = 0.02
    await provider.process_pcm_chunk(session_id, _tone(13.0))
    await _wait_for(lambda: bool(mass.shown))

    (_, metadata) = mass.shown[0]
    assert metadata.album == "Urwany film · Line-in (Turntable Pi)"
    await provider.cancel(session_id)


def test_nothing_playing_backs_off_until_the_audio_returns() -> None:
    """A cleared card stops the every-interval asking; a rise or a match resets it."""
    provider = _provider()
    state: Any = SimpleNamespace(
        reported=None,
        recent=deque(maxlen=1),
        fast_interval=12.0,
        settled_offset=45.0,
        interval=25.0,
        misses=3,
        talk_after_misses=2,
        track_offset=None,
        track_started_at=None,
        track_duration=None,
        quiet_interval=90.0,
        arm_percent=80.0,
        arm_offset=180.0,
        idle=True,
        idle_interval=300.0,
    )

    assert provider._interval_for(state, None) == pytest.approx(300.0)

    state.idle = False
    assert provider._interval_for(state, None) == pytest.approx(25.0)


def test_speech_mid_track_is_ignored() -> None:
    """A vocal inside a known track must not be treated as a station talking."""
    provider = _provider()
    state: Any = SimpleNamespace(
        track_offset=60.0,
        track_started_at=time.monotonic(),
        track_duration=240.0,
        arm_percent=80.0,
    )
    assert provider._likely_vocal(state) is True  # 25 % in

    state.track_offset = 200.0  # past the arm point
    state.track_started_at = time.monotonic()
    assert provider._likely_vocal(state) is False

    state.track_duration = None  # length unknown
    assert provider._likely_vocal(state) is False


def test_catalogue_variants_of_one_recording_are_one_track() -> None:
    """Punctuation and remaster tags must not split a recording in two."""
    family = ShazamNowPlayingProvider._track_family
    # The identity tuple is (title, artist).
    a = ("Have You Ever Seen the Rain?", "Creedence Clearwater Revival")
    b = ("Have You Ever Seen The Rain (2021 Remaster)", "CREEDENCE CLEARWATER REVIVAL")
    c = ("Move on Up (Extended Version)", "Curtis Mayfield")
    d = ("Move On Up", "Curtis Mayfield")

    assert family(a) == family(b)
    assert family(c) == family(d)
    assert family(a) != family(("Bad Moon Rising", "Creedence Clearwater Revival"))


def test_radio_and_a_record_use_different_gap_thresholds() -> None:
    """A station's dynamics are not a vinyl groove; the two thresholds differ."""
    provider = _provider()
    _set_config(provider, **{CONF_GAP_DROP: 10.0, CONF_RADIO_GAP_DROP: 15.0})

    assert provider._gap_drop_for(_streamdetails()) == pytest.approx(10.0)
    assert provider._gap_drop_for(_streamdetails(MediaType.RADIO)) == pytest.approx(15.0)


async def test_settings_start_with_the_speech_switch_and_are_grouped() -> None:
    """The speech switch comes first; the groups run general, live, radio, diagnostics."""
    provider = _provider(FakeMass())
    entries = await provider.get_config_entries()

    assert entries[0].key == CONF_SPEECH
    seen: list[str] = []
    for entry in entries:
        category = getattr(entry, "category", None) or "generic"
        if not seen or seen[-1] != category:
            seen.append(category)
    assert seen == ["general", "live", "announcements", "radio", "diagnostics"], seen
    labels = {
        getattr(entry, "category", None): getattr(entry, "category_label", None)
        for entry in entries
    }
    assert labels["live"] == "Turntable and live inputs"
    assert labels["announcements"] == "Announcements"
    assert labels["radio"] == "Radio"


async def test_a_station_with_its_own_titles_is_not_analysed() -> None:
    """A station that sends titles can never be shown, so do not analyse it at all."""
    prov = _provider(FakeMass())
    details = _streamdetails(MediaType.RADIO)
    details = details.__class__(
        **{**details.__dict__, "stream_metadata": StreamMetadata(title="ZAK")}
    )

    assert await prov.start_analysis("zak", details, PCM) is False
    assert "zak" not in prov._state


async def test_speech_detection_is_not_built_until_a_report_is_accepted() -> None:
    """A station refused by Music Assistant must never pay for the CLAP model."""
    prov = _provider(FakeMass())
    details = _streamdetails(MediaType.RADIO)
    assert await prov.start_analysis("castle", details, PCM) is True

    state = prov._state["castle"]
    assert state.speech is None

    cast("Any", prov)._has_memory_for_speech = lambda _session: True
    prov._enable_speech("castle", state)
    assert state.speech is not None


async def test_the_diagnostic_window_lands_under_the_storage_path(tmp_path: Any) -> None:
    """The dump goes under the server's storage, not a path of its own at the root of /data."""
    mass = FakeMass()
    mass.storage_path = str(tmp_path)
    prov = _provider(mass)
    prov._shazam = FakeShazam()
    _set_config(prov, dump_window=True)

    assert await prov.start_analysis("dump", _streamdetails(), PCM) is True
    state = prov._state["dump"]
    prov._dump_window("dump#abc123", state, b"\x01\x00" * 4000)

    written = list((tmp_path / "shazam_nowplaying" / "debug").glob("*.wav"))
    assert written, "no window was written under the storage path"
    await prov.cancel("dump")


# --- side-end announcements ------------------------------------------------


class FakeHass:
    """A Home Assistant plugin good enough for the event contract."""

    def __init__(self) -> None:
        """Build a connected client with a recording command sender."""
        self.available = True
        self.hass = SimpleNamespace(connected=True, send_command=AsyncMock())


def _event_mass(uri: str) -> tuple[FakeMass, Any, FakeHass]:
    """Build a fake server whose Home Assistant plugin can fire events."""
    mass, player = _announcement_mass(uri)
    hass = FakeHass()
    mass.get_provider = MagicMock(side_effect=lambda domain: hass if domain == "hass" else None)
    return mass, player, hass


def _announcement_mass(uri: str) -> tuple[FakeMass, Any]:
    """Build a fake server with one Office player using the line-in."""
    mass = FakeMass()
    player = SimpleNamespace(
        player_id="office",
        name="Office",
        type=PlayerType.PLAYER,
        active_source=uri,
    )
    mass.players.iter_players = MagicMock(return_value=[player])
    mass.players.get_player = MagicMock(return_value=player)
    mass.players.play_announcement = AsyncMock()
    mass.players.select_source = AsyncMock()
    return mass, player


async def test_side_end_announces_after_the_gap() -> None:
    """A gap that stays open long enough plays the reminder on the consuming player."""
    details = _streamdetails()
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_AFTER: 0.01,
        },
    )
    assert await prov.start_analysis("side", details, PCM)
    state = prov._state["side"]
    cast("Any", state).detector = SimpleNamespace(gap_started_at=1.0, in_gap=True)

    prov._on_segment_event("side", state, SegmentEvent(SegmentEventKind.GAP_START, at=1.0))
    await asyncio.sleep(0.05)

    mass.players.play_announcement.assert_awaited_once_with(
        "office", message="End of side", pre_announce=False
    )
    await prov.cancel("side")


async def test_music_coming_back_cancels_the_reminder() -> None:
    """A gap that ends before the timer fires is an ordinary track change."""
    details = _streamdetails()
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_AFTER: 0.05,
        },
    )
    assert await prov.start_analysis("side", details, PCM)
    state = prov._state["side"]
    cast("Any", state).detector = SimpleNamespace(gap_started_at=1.0, in_gap=True)

    prov._on_segment_event("side", state, SegmentEvent(SegmentEventKind.GAP_START, at=1.0))
    prov._on_segment_event("side", state, SegmentEvent(SegmentEventKind.LEVEL_RISE, at=2.0))
    await asyncio.sleep(0.08)

    assert not mass.players.play_announcement.called
    await prov.cancel("side")


async def test_radio_never_announces() -> None:
    """A station has no side to end, so it is left alone."""
    details = _streamdetails(MediaType.RADIO)
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(prov, **{CONF_ANNOUNCE: True})
    assert await prov.start_analysis("radio", details, PCM)
    state = prov._state["radio"]

    prov._on_segment_event("radio", state, SegmentEvent(SegmentEventKind.GAP_START, at=1.0))
    await asyncio.sleep(0.05)

    assert not mass.players.play_announcement.called
    await prov.cancel("radio")


def test_announcement_modes_build_the_right_command() -> None:
    """Each mode maps to one Music Assistant announcement call."""
    uri = _streamdetails().uri
    prov = _provider(_announcement_mass(uri)[0])

    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_CHIME,
            CONF_ANNOUNCE_CHIME_URL: "http://example.test/chime.mp3",
        },
    )
    assert prov._announcement_args() == {
        "url": "http://example.test/chime.mp3",
        "pre_announce": False,
    }

    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_CHIME_TEXT,
            CONF_ANNOUNCE_CHIME_URL: "http://example.test/chime.mp3",
        },
    )
    assert prov._announcement_args() == {
        "message": "End of side",
        "pre_announce": True,
        "pre_announce_url": "http://example.test/chime.mp3",
    }

    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_TTS: "hass/tts.google_translate_pl_pl",
        },
    )
    assert prov._announcement_args() == {
        "message": "End of side",
        "pre_announce": False,
        "tts_engine": "hass/tts.google_translate_pl_pl",
    }


def test_default_chime_url_is_pinned_to_a_commit() -> None:
    """The default chime must not follow a branch; a commit freezes its bytes."""
    assert "/main/" not in DEFAULT_ANNOUNCE_CHIME_URL
    commit = DEFAULT_ANNOUNCE_CHIME_URL.split("/music-assistant-shazam/", 1)[1].split("/", 1)[0]
    assert len(commit) == 40, "the default chime URL must pin a full commit"
    assert all(char in "0123456789abcdef" for char in commit)
    assert DEFAULT_ANNOUNCE_CHIME_URL.endswith("/shazam_nowplaying/chime.mp3")


def test_chime_only_without_a_url_does_not_announce() -> None:
    """Chime only needs an HTTP clip; MA's built-in chime is local to the server."""
    uri = _streamdetails().uri
    prov = _provider(_announcement_mass(uri)[0])
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_CHIME,
            CONF_ANNOUNCE_CHIME_URL: "",
        },
    )

    assert prov._announcement_args() is None


async def test_the_input_is_reselected_after_the_clip() -> None:
    """A clip on a fallback player must hand the line-in back, not leave it idle."""
    details = _streamdetails()
    mass, player = _announcement_mass(details.uri)

    async def stop_the_input(*_args: Any, **_kwargs: Any) -> None:
        player.active_source = "office"

    mass.players.play_announcement = AsyncMock(side_effect=stop_the_input)
    prov = _provider(mass)
    _set_config(
        prov,
        **{CONF_ANNOUNCE: True, CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT},
    )

    assert await prov._announce_side_end(details.uri, "test") is True
    mass.players.select_source.assert_awaited_once_with("office", details.uri)


def test_announcement_prefers_the_device_over_its_group() -> None:
    """Office is the player to speak on even when a group is also playing the input."""
    uri = _streamdetails().uri
    mass = FakeMass()
    group = SimpleNamespace(
        player_id="group",
        name="All Players",
        type=PlayerType.GROUP,
        active_source=uri,
    )
    device = SimpleNamespace(
        player_id="office",
        name="Office",
        type=PlayerType.PLAYER,
        active_source=uri,
    )
    mass.players.iter_players = MagicMock(return_value=[group, device])
    prov = _provider(mass)

    assert prov._announcement_player(uri) is device


async def test_no_player_using_the_input_means_no_announcement() -> None:
    """Nothing is playing the input, so there is nowhere to speak."""
    details = _streamdetails()
    mass = FakeMass()
    mass.players.iter_players = MagicMock(return_value=[])
    prov = _provider(mass)
    _set_config(
        prov,
        **{CONF_ANNOUNCE: True, CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT},
    )

    assert await prov._announce_side_end(details.uri, "test") is False
    assert not mass.players.play_announcement.called


async def test_repeat_stops_after_the_maximum() -> None:
    """The repeat loop plays the reminder again and then stops at the cap."""
    details = _streamdetails()
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_REPEAT: True,
            CONF_ANNOUNCE_REPEAT_INTERVAL: 0.01,
            CONF_ANNOUNCE_REPEAT_MAX: 2,
        },
    )

    assert await prov._announce_side_end(details.uri, "test") is True
    await asyncio.sleep(0.1)

    assert mass.players.play_announcement.await_count == 3
    prov._cancel_repeats(details.uri)


async def test_music_returns_stops_the_repeat() -> None:
    """A recognised track cancels a pending repeat."""
    details = _streamdetails()
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_REPEAT: True,
            CONF_ANNOUNCE_REPEAT_INTERVAL: 0.1,
            CONF_ANNOUNCE_REPEAT_MAX: 5,
        },
    )

    assert await prov._announce_side_end(details.uri, "test") is True
    prov._mark_music(details.uri)
    await asyncio.sleep(0.05)

    assert mass.players.play_announcement.await_count == 1


async def test_leaving_the_input_stops_the_repeat() -> None:
    """A player that switched to another source is not spoken to again."""
    details = _streamdetails()
    mass, player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_REPEAT: True,
            CONF_ANNOUNCE_REPEAT_INTERVAL: 0.01,
            CONF_ANNOUNCE_REPEAT_MAX: 5,
        },
    )

    assert await prov._announce_side_end(details.uri, "test") is True
    player.active_source = "another-source"
    await asyncio.sleep(0.05)

    assert mass.players.play_announcement.await_count == 1


async def test_a_deep_gap_announces_without_waiting_for_the_timer() -> None:
    """GAP_LONG is already a side end, so the reminder does not wait 30 s."""
    details = _streamdetails()
    mass, _player = _announcement_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_AFTER: 30,
        },
    )
    assert await prov.start_analysis("side", details, PCM)
    state = prov._state["side"]

    prov._on_segment_event(
        "side",
        state,
        SegmentEvent(SegmentEventKind.GAP_LONG, at=1.0, duration=8.0, depth=18.0),
    )
    await asyncio.sleep(0.02)

    mass.players.play_announcement.assert_awaited_once_with(
        "office", message="End of side", pre_announce=False
    )
    await prov.cancel("side")


async def test_repeat_follows_the_input_to_another_player() -> None:
    """If the input moves to another player, the repeat speaks there instead."""
    details = _streamdetails()
    mass, first = _announcement_mass(details.uri)
    second = SimpleNamespace(
        player_id="office2",
        name="Office 2",
        type=PlayerType.PLAYER,
        active_source=details.uri,
    )
    mass.players.iter_players = MagicMock(return_value=[first, second])
    mass.players.get_player = MagicMock(
        side_effect=lambda player_id: {"office": first, "office2": second}[player_id]
    )
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_REPEAT: True,
            CONF_ANNOUNCE_REPEAT_INTERVAL: 0.01,
            CONF_ANNOUNCE_REPEAT_MAX: 1,
        },
    )

    assert await prov._announce_side_end(details.uri, "test") is True
    first.active_source = None
    await asyncio.sleep(0.1)

    assert mass.players.play_announcement.await_count == 2
    assert mass.players.play_announcement.await_args_list[1].args[0] == "office2"


async def test_side_end_event_payload() -> None:
    """The event carries the agreed contract, without the player."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_OFF,
            CONF_ANNOUNCE_EVENT: True,
        },
    )
    state: Any = SimpleNamespace(
        radio=False,
        label="Line-in (Turntable Pi)",
        streamdetails=details,
    )

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True

    hass.hass.send_command.assert_awaited_once()
    _call_args, call_kwargs = hass.hass.send_command.await_args
    assert call_kwargs["event_type"] == ANNOUNCE_EVENT_TYPE
    payload = call_kwargs["event_data"]
    assert payload["source_uri"] == details.uri
    assert payload["label"] == "Line-in (Turntable Pi)"
    assert payload["repeat_index"] == 0
    assert payload["reason"] == ANNOUNCE_REASON_GAP
    assert payload["triggered_at"].endswith("Z")
    assert isinstance(payload["side_id"], str)
    assert payload["side_id"]
    assert "player_id" not in payload
    assert not mass.players.play_announcement.called
    assert not mass.players.select_source.called


async def test_side_end_event_fires_before_the_audio_clip() -> None:
    """The event reaches HA even when the announcement itself is slow or fails."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_TEXT,
            CONF_ANNOUNCE_EVENT: True,
        },
    )
    state: Any = SimpleNamespace(radio=False, label="Office", streamdetails=details)
    order: list[str] = []
    hass.hass.send_command = AsyncMock(side_effect=lambda *_a, **_k: order.append("event"))
    mass.players.play_announcement = AsyncMock(side_effect=lambda *_a, **_k: order.append("audio"))

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True
    assert order == ["event", "audio"]


async def test_side_end_event_repeats_share_the_side_id_and_increment_the_index() -> None:
    """The first event is 0; every repeat adds one and keeps the same side."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_OFF,
            CONF_ANNOUNCE_EVENT: True,
            CONF_ANNOUNCE_REPEAT: True,
            CONF_ANNOUNCE_REPEAT_INTERVAL: 0.01,
            CONF_ANNOUNCE_REPEAT_MAX: 2,
        },
    )
    state: Any = SimpleNamespace(radio=False, label="Line-in (Turntable Pi)", streamdetails=details)

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True
    await asyncio.sleep(0.1)

    payloads = [call.kwargs["event_data"] for call in hass.hass.send_command.await_args_list]
    assert [payload["repeat_index"] for payload in payloads] == [0, 1, 2]
    assert len({payload["side_id"] for payload in payloads}) == 1
    assert [payload["reason"] for payload in payloads] == [
        ANNOUNCE_REASON_GAP,
        ANNOUNCE_REASON_REPEAT,
        ANNOUNCE_REASON_REPEAT,
    ]
    assert not mass.players.play_announcement.called
    assert not mass.players.select_source.called
    prov._cancel_repeats(details.uri)


async def test_side_end_event_starts_a_new_side_after_music() -> None:
    """Music between events closes the episode, so the next event has a new side id."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_OFF,
            CONF_ANNOUNCE_EVENT: True,
        },
    )
    state: Any = SimpleNamespace(radio=False, label="Line-in (Turntable Pi)", streamdetails=details)

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True
    first = hass.hass.send_command.await_args.kwargs["event_data"]
    prov._mark_music(details.uri)
    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True
    second = hass.hass.send_command.await_args.kwargs["event_data"]

    assert first["side_id"] != second["side_id"]
    assert second["repeat_index"] == 0


async def test_side_end_event_logs_and_stops_when_hass_is_unavailable() -> None:
    """An event that cannot fire is logged, with no implicit audio fallback."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    hass.available = False
    hass.hass.connected = False
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_OFF,
            CONF_ANNOUNCE_EVENT: True,
        },
    )
    state: Any = SimpleNamespace(radio=False, label="Line-in (Turntable Pi)", streamdetails=details)

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is False
    assert not hass.hass.send_command.called
    assert not mass.players.play_announcement.called
    assert details.uri not in prov._episodes


async def test_side_end_event_label_is_independent_of_the_card_setting() -> None:
    """The event still names the input when Show the source name is off."""
    details = _streamdetails()
    mass, _player, hass = _event_mass(details.uri)
    prov = _provider(mass)
    _set_config(
        prov,
        **{
            CONF_ANNOUNCE: True,
            CONF_ANNOUNCE_MODE: ANNOUNCE_MODE_OFF,
            CONF_ANNOUNCE_EVENT: True,
        },
    )
    state: Any = SimpleNamespace(radio=False, label=None, streamdetails=details)
    cast("Any", prov)._source_name = AsyncMock(return_value="Line-in (Turntable Pi)")

    assert await prov._handle_side_end(details.uri, state, ANNOUNCE_REASON_GAP) is True
    payload = hass.hass.send_command.await_args.kwargs["event_data"]

    assert payload["label"] == "Line-in (Turntable Pi)"


def test_event_switch_is_read_only_without_hass_and_the_alert_explains_it() -> None:
    """The option is always shown; without HA it is disabled and alerted."""
    prov = _provider(FakeMass())
    entries = asyncio.run(prov.get_config_entries())
    by_key = {entry.key: entry for entry in entries}

    assert by_key[CONF_ANNOUNCE_EVENT].read_only is True
    assert by_key["announce_ha_event_unavailable"].hidden is False
    assert "speech_resource_warning" in by_key
    assert by_key["speech_resource_warning"].hidden is False


async def test_event_switch_is_enabled_when_hass_is_ready() -> None:
    """A connected HA plugin makes the event switch editable and hides the alert."""
    mass, _player, _hass = _event_mass(_streamdetails().uri)
    prov = _provider(mass)
    entries = await prov.get_config_entries()
    by_key = {entry.key: entry for entry in entries}

    assert by_key[CONF_ANNOUNCE_EVENT].read_only is False
    assert by_key["announce_ha_event_unavailable"].hidden is False
