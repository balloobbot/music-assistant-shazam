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
import struct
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
    ProviderStage,
    ProviderType,
    StreamType,
)
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.provider import ProviderManifest
from music_assistant_models.streamdetails import StreamDetails, StreamMetadata

from shazam_nowplaying.provider import ShazamNowPlayingProvider
from shazam_nowplaying.recognizer import Recognition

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
        self.get_provider: Any = MagicMock(return_value=None)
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

    async def recognize(self, data: bytes) -> Any:
        """Count the request and answer."""
        self.calls += 1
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
    """With room to spare the gate is created as usual."""
    mass = FakeMass()
    provider = _provider(mass)
    provider._shazam = FakeShazam()
    monkeypatch.setattr("shazam_nowplaying.provider.available_memory_mb", lambda: 8000)
    session_id = "plenty"

    assert await provider.start_analysis(session_id, _streamdetails(MediaType.RADIO), PCM) is True
    assert provider._state[session_id].speech is not None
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
