"""
Identify what plays on a Music Assistant live source and report it as now-playing.

The provider is a recogniser, not an analyser: it copies the PCM of a live
source into a small ring buffer, asks Shazam about the newest window every so
often, and reports the answer with ``report_stream_metadata``. Nothing is
stored, and no track is added to the library.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType, MediaType
from music_assistant_models.streamdetails import StreamMetadata

from music_assistant.models.audio_analysis_provider import AudioAnalysisProvider

from .constants import (
    CONF_CONSENSUS,
    CONF_INTERVAL,
    CONF_RADIO,
    CONF_SHOW_POSITION,
    CONF_SILENCE,
    CONF_SOURCE_LABEL,
    CONF_WINDOW,
    DEFAULT_CONSENSUS,
    DEFAULT_INTERVAL,
    DEFAULT_RADIO,
    DEFAULT_SHOW_POSITION,
    DEFAULT_SILENCE_DBFS,
    DEFAULT_SOURCE_LABEL,
    DEFAULT_WINDOW,
    MAX_CONSENSUS,
    MAX_INTERVAL,
    MAX_SILENCE_DBFS,
    MAX_WINDOW,
    MIN_CONSENSUS,
    MIN_INTERVAL,
    MIN_SILENCE_DBFS,
    MIN_WINDOW,
    REQUEST_TIMEOUT,
    RING_SLACK_SECONDS,
    SUPPORTED_BIT_DEPTHS,
)
from .recognizer import PcmRing, Recognition, downconvert_to_s16, identify, pcm_rms_dbfs

if TYPE_CHECKING:
    from music_assistant_models.media_items import AudioFormat
    from music_assistant_models.streamdetails import StreamDetails

    from music_assistant.models.audio_analysis import AudioAnalysisData


@dataclass(slots=True)
class _SessionState:
    """What one live source session needs to recognise its audio."""

    ring: PcmRing
    sample_rate: int
    channels: int
    sample_width: int
    float_samples: bool
    window: float
    interval: float
    label: str | None
    silence_dbfs: float
    show_position: bool
    recent: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=1))
    reported: tuple[str, str] | None = None
    task: asyncio.Task[None] | None = None
    stopped: bool = False


class ShazamNowPlayingProvider(AudioAnalysisProvider):
    """Recognise the audio of a live source with Shazam and report it as now-playing."""

    # Live sources (turntables, tape decks, line-ins) and radio stations, which
    # often send no metadata of their own.
    media_types = frozenset({MediaType.AUDIO_SOURCE, MediaType.RADIO})

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the provider."""
        super().__init__(*args, **kwargs)
        self._shazam: Any = None
        self._state: dict[str, _SessionState] = {}

    async def handle_async_init(self) -> None:
        """Create the Shazam client once for every session to share."""
        # Imported here so the provider module stays importable without the
        # requirement installed, which keeps the tests free of the network stack.
        from shazamio import Shazam  # noqa: PLC0415

        self._shazam = Shazam(segment_duration_seconds=MAX_WINDOW)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this provider instance."""
        return (
            ConfigEntry(
                key=CONF_INTERVAL,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_INTERVAL,
                range=(MIN_INTERVAL, MAX_INTERVAL),
                required=False,
            ),
            ConfigEntry(
                key=CONF_WINDOW,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_WINDOW,
                range=(MIN_WINDOW, MAX_WINDOW),
                required=False,
            ),
            ConfigEntry(
                key=CONF_SILENCE,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_SILENCE_DBFS,
                range=(MIN_SILENCE_DBFS, MAX_SILENCE_DBFS),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_CONSENSUS,
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_CONSENSUS,
                range=(MIN_CONSENSUS, MAX_CONSENSUS),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_SOURCE_LABEL,
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_SOURCE_LABEL,
                required=False,
            ),
            ConfigEntry(
                key=CONF_RADIO,
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_RADIO,
                required=False,
            ),
            ConfigEntry(
                key=CONF_SHOW_POSITION,
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_SHOW_POSITION,
                required=False,
                advanced=True,
            ),
        )

    async def _start_analysis(
        self,
        session_id: str,
        streamdetails: StreamDetails,
        audio_format: AudioFormat,
    ) -> bool:
        """Accept a live source whose audio Shazam can take, and start recognising it."""
        if streamdetails.media_type == MediaType.RADIO:
            if not self.get_config_value(CONF_RADIO, DEFAULT_RADIO):
                return False
        elif streamdetails.media_type != MediaType.AUDIO_SOURCE:
            return False
        if audio_format.bit_depth not in SUPPORTED_BIT_DEPTHS:
            self.logger.debug(
                "Not recognising %s: %s-bit PCM is not supported (16, 24 or 32 only)",
                session_id,
                audio_format.bit_depth,
            )
            return False
        if audio_format.channels > 2:
            self.logger.debug(
                "Not recognising %s: %d channels, Shazam takes mono or stereo",
                session_id,
                audio_format.channels,
            )
            return False

        window = float(
            min(
                self.get_config_value(CONF_WINDOW, DEFAULT_WINDOW) or DEFAULT_WINDOW,
                MAX_WINDOW,
            )
        )
        sample_width = max(1, audio_format.bit_depth // 8)
        content_type = str(audio_format.content_type)
        is_float = "F32" in content_type or "FLOAT" in content_type
        consensus = int(self.get_config_value(CONF_CONSENSUS, DEFAULT_CONSENSUS) or 1)
        interval = float(self.get_config_value(CONF_INTERVAL, DEFAULT_INTERVAL) or DEFAULT_INTERVAL)
        state = _SessionState(
            ring=PcmRing.for_format(
                audio_format.sample_rate,
                audio_format.channels,
                window + RING_SLACK_SECONDS,
                sample_width,
            ),
            sample_rate=int(audio_format.sample_rate),
            channels=int(audio_format.channels),
            sample_width=sample_width,
            float_samples=is_float,
            window=window,
            interval=interval,
            label=await self._source_label(streamdetails),
            silence_dbfs=float(
                self.get_config_value(CONF_SILENCE, DEFAULT_SILENCE_DBFS) or DEFAULT_SILENCE_DBFS
            ),
            show_position=bool(self.get_config_value(CONF_SHOW_POSITION, DEFAULT_SHOW_POSITION)),
            recent=deque(maxlen=max(1, consensus)),
        )
        self._state[session_id] = state
        state.task = self.mass.create_task(self._recognise(session_id, state))
        self.logger.info(
            "Recognising %s every %.0fs (window %.0fs, %d Hz, %d ch)",
            session_id,
            state.interval,
            state.window,
            state.sample_rate,
            state.channels,
        )
        return True

    async def _source_label(self, streamdetails: StreamDetails) -> str | None:
        """
        Return the name of the source or station, as the player shows it.

        The player card has room for a title, an artist and an album only, so the
        name of the input has to ride along with one of them.
        """
        if not self.get_config_value(CONF_SOURCE_LABEL, DEFAULT_SOURCE_LABEL):
            return None
        try:
            if streamdetails.media_type == MediaType.RADIO:
                item = await self.mass.music.get_library_item_by_prov_id(
                    MediaType.RADIO, streamdetails.item_id, streamdetails.provider
                )
                return item.name if item is not None else None
            provider = self.mass.get_provider(streamdetails.provider)
            if provider is None or not hasattr(provider, "get_audio_sources"):
                return None
            for source in await provider.get_audio_sources():
                if source.item_id != streamdetails.item_id:
                    continue
                # a plugin names the input ("Line-in"); the device it belongs to is
                # what tells two inputs apart, and it is what Music Assistant shows
                # Music Assistant appends the device a source belongs to when the
                # source is shown away from its own player, which is exactly the
                # case for a card that plays it in another room
                return self.mass.players.get_audio_source_name(source, None)
        except Exception as err:  # noqa: BLE001 - the label is cosmetic, never fatal
            self.logger.debug("No source label for %s: %s", streamdetails.uri, err)
        return None

    async def process_pcm_chunk(self, session_id: str, pcm_chunk: bytes) -> None:
        """Copy the audio into the session ring; never wait for the network here."""
        state = self._state.get(session_id)
        if state is not None and not state.stopped:
            state.ring.write(pcm_chunk)

    async def _finalize(self, session_id: str) -> AudioAnalysisData | None:
        """Return nothing: a live source is never stored as an analysis result."""
        return None

    async def cancel(self, session_id: str) -> None:
        """Stop recognising a session and drop its audio."""
        state = self._state.pop(session_id, None)
        if state is not None and state.task is not None:
            state.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await state.task
        await super().cancel(session_id)

    async def unload(self, is_removed: bool = False) -> None:
        """Stop every session and close the Shazam client."""
        for session_id in list(self._state):
            await self.cancel(session_id)
        if self._shazam is not None:
            await self._shazam.close()
            self._shazam = None
        await super().unload(is_removed)

    async def _recognise(self, session_id: str, state: _SessionState) -> None:
        """Ask Shazam about the newest audio until the session ends."""
        while not state.stopped:
            await asyncio.sleep(state.interval)
            if state.stopped or session_id not in self._state:
                return
            if state.ring.seconds < state.window:
                continue
            sample = self._sample_for_shazam(state)
            if sample is None:
                state.stopped = True
                return
            level = pcm_rms_dbfs(sample)
            if level < state.silence_dbfs:
                self.logger.debug("Skipping %s: %.1f dBFS is below the gate", session_id, level)
                continue
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    result = await identify(self._shazam, sample, state.sample_rate, state.channels)
            except TimeoutError:
                self.logger.debug("Shazam did not answer within %.0fs", REQUEST_TIMEOUT)
                continue
            except Exception as err:  # noqa: BLE001 - the network fails in many ways
                self.logger.warning("Shazam request failed: %s", err)
                continue
            if result is None:
                self.logger.debug(
                    "No Shazam match in the last %.0fs of %s", state.window, session_id
                )
                continue
            if not self._confirmed(state, result):
                continue
            self._report(session_id, state, result)

    def _sample_for_shazam(self, state: _SessionState) -> bytes | None:
        """Return the newest window as 16-bit PCM, or None when it cannot be converted."""
        sample = state.ring.read_last(state.window)
        if state.sample_width == 2 and not state.float_samples:
            return sample
        try:
            return downconvert_to_s16(sample, state.sample_width, float_samples=state.float_samples)
        except ValueError as err:
            self.logger.warning("Cannot use the source audio: %s", err)
            return None

    @staticmethod
    def _confirmed(state: _SessionState, result: Recognition) -> bool:
        """Return whether the last answers agree on one track."""
        state.recent.append(result.identity)
        return len(state.recent) == state.recent.maxlen and len(set(state.recent)) == 1

    def _report(self, session_id: str, state: _SessionState, result: Recognition) -> None:
        """Report the recognised track, and stop when the stream refuses the report."""
        same_track = state.reported == result.identity
        if same_track and not state.show_position:
            return
        elapsed: int | None = None
        updated: float | None = None
        if state.show_position and result.offset_seconds is not None:
            # Shazam reports where the window starts in the reference track, and
            # the window ends in what is playing now.
            elapsed = int(result.offset_seconds + state.window)
            updated = time.time()
        album = result.album
        if state.label:
            album = f"{album} · {state.label}" if album else state.label
        metadata = StreamMetadata(
            title=result.title,
            artist=result.artist,
            album=album,
            image_url=result.artwork_url,
            uri=result.shazam_url,
            elapsed_time=elapsed,
            elapsed_time_last_updated=updated,
        )
        if not self.report_stream_metadata(session_id, metadata):
            state.stopped = True
            self.logger.info(
                "Stopped recognising %s: the stream reports its own metadata", session_id
            )
            return
        if not same_track:
            self.logger.info("Recognised: %s - %s", result.artist, result.title)
        state.reported = result.identity
