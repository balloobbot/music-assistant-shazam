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
import math
import pathlib
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType, MediaType, PlayerType
from music_assistant_models.streamdetails import StreamMetadata

from music_assistant.constants import CONF_LOG_LEVEL, CONF_VALUE_GLOBAL, VERBOSE_LOG_LEVEL
from music_assistant.helpers.plugin_engines import create_tts_engine_config_entries
from music_assistant.models.audio_analysis_provider import AudioAnalysisProvider

from .constants import (
    ANNOUNCE_EVENT_TYPE,
    ANNOUNCE_MODE_CHIME,
    ANNOUNCE_MODE_CHIME_TEXT,
    ANNOUNCE_MODE_OFF,
    ANNOUNCE_MODE_TEXT,
    ANNOUNCE_REASON_FALLBACK,
    ANNOUNCE_REASON_GAP,
    ANNOUNCE_REASON_GAP_LONG,
    ANNOUNCE_REASON_REPEAT,
    CONF_ANNOUNCE,
    CONF_ANNOUNCE_AFTER,
    CONF_ANNOUNCE_CHIME_URL,
    CONF_ANNOUNCE_EVENT,
    CONF_ANNOUNCE_MODE,
    CONF_ANNOUNCE_REPEAT,
    CONF_ANNOUNCE_REPEAT_INTERVAL,
    CONF_ANNOUNCE_REPEAT_MAX,
    CONF_ANNOUNCE_TEXT,
    CONF_ANNOUNCE_TTS,
    CONF_ARM_OFFSET,
    CONF_ARM_PERCENT,
    CONF_CONSENSUS,
    CONF_DEEP_GAP,
    CONF_DUMP,
    CONF_END_MARGIN,
    CONF_FAST_INTERVAL,
    CONF_FAST_RELOCK,
    CONF_FAST_RELOCK_OFFSET,
    CONF_GAP_DROP,
    CONF_GAP_RESET,
    CONF_IDLE_INTERVAL,
    CONF_INTERVAL,
    CONF_LIVE_FALLBACK,
    CONF_QUIET_INTERVAL,
    CONF_RADIO,
    CONF_RADIO_GAP_DROP,
    CONF_SETTLED_OFFSET,
    CONF_SHOW_POSITION,
    CONF_SILENCE,
    CONF_SOURCE_LABEL,
    CONF_SPEECH,
    CONF_SPEECH_ENTER,
    CONF_TALK_FALLBACK,
    CONF_TALK_MISSES,
    CONF_WINDOW,
    DEFAULT_ANNOUNCE,
    DEFAULT_ANNOUNCE_AFTER,
    DEFAULT_ANNOUNCE_CHIME_URL,
    DEFAULT_ANNOUNCE_EVENT,
    DEFAULT_ANNOUNCE_MODE,
    DEFAULT_ANNOUNCE_REPEAT,
    DEFAULT_ANNOUNCE_REPEAT_INTERVAL,
    DEFAULT_ANNOUNCE_REPEAT_MAX,
    DEFAULT_ANNOUNCE_TEXT,
    DEFAULT_ARM_OFFSET,
    DEFAULT_ARM_PERCENT,
    DEFAULT_CONSENSUS,
    DEFAULT_DEEP_GAP,
    DEFAULT_DUMP,
    DEFAULT_END_MARGIN,
    DEFAULT_FAST_INTERVAL,
    DEFAULT_FAST_RELOCK,
    DEFAULT_FAST_RELOCK_OFFSET,
    DEFAULT_GAP_DROP_DB,
    DEFAULT_GAP_RESET_SECONDS,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_INTERVAL,
    DEFAULT_LIVE_FALLBACK,
    DEFAULT_QUIET_INTERVAL,
    DEFAULT_RADIO,
    DEFAULT_RADIO_GAP_DROP,
    DEFAULT_SETTLED_OFFSET,
    DEFAULT_SHOW_POSITION,
    DEFAULT_SILENCE_DBFS,
    DEFAULT_SOURCE_LABEL,
    DEFAULT_SPEECH,
    DEFAULT_SPEECH_ENTER,
    DEFAULT_TALK_FALLBACK,
    DEFAULT_TALK_MISSES,
    DEFAULT_WINDOW,
    LIVE_MISSES,
    MAX_ANNOUNCE_AFTER,
    MAX_ANNOUNCE_REPEAT_INTERVAL,
    MAX_ANNOUNCE_REPEAT_MAX,
    MAX_ARM_OFFSET,
    MAX_ARM_PERCENT,
    MAX_CONSENSUS,
    MAX_DEEP_GAP,
    MAX_END_MARGIN,
    MAX_FAST_INTERVAL,
    MAX_FAST_RELOCK_OFFSET,
    MAX_GAP_DROP_DB,
    MAX_GAP_RESET_SECONDS,
    MAX_IDLE_INTERVAL,
    MAX_INTERVAL,
    MAX_QUIET_INTERVAL,
    MAX_SETTLED_OFFSET,
    MAX_SILENCE_DBFS,
    MAX_SPEECH_ENTER,
    MAX_TALK_MISSES,
    MAX_WINDOW,
    MIN_ANNOUNCE_AFTER,
    MIN_ANNOUNCE_REPEAT_INTERVAL,
    MIN_ANNOUNCE_REPEAT_MAX,
    MIN_ARM_OFFSET,
    MIN_ARM_PERCENT,
    MIN_CONSENSUS,
    MIN_DEEP_GAP,
    MIN_END_MARGIN,
    MIN_FAST_INTERVAL,
    MIN_FAST_RELOCK_OFFSET,
    MIN_GAP_DROP_DB,
    MIN_GAP_RESET_SECONDS,
    MIN_IDLE_INTERVAL,
    MIN_INTERVAL,
    MIN_QUIET_INTERVAL,
    MIN_SETTLED_OFFSET,
    MIN_SILENCE_DBFS,
    MIN_SPEECH_ENTER,
    MIN_TALK_MISSES,
    MIN_WINDOW,
    REQUEST_TIMEOUT,
    RING_SLACK_SECONDS,
    SPEECH_ALL,
    SPEECH_OFF,
    SUPPORTED_BIT_DEPTHS,
)
from .recognizer import (
    PcmRing,
    Recognition,
    downconvert_to_s16,
    identify,
    pcm_rms_dbfs,
    to_wav_bytes,
)
from .segmenter import GapDetector, SegmentEvent, SegmentEventKind
from .speech import (
    REQUIRED_MEMORY_MB,
    ClapClassifier,
    SpeechGate,
    SpeechTracker,
    available_memory_mb,
    enter_seconds_for,
)

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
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
    streamdetails: StreamDetails
    detector: GapDetector
    fast_relock: bool
    fast_relock_offset: float
    recent: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=1))
    reported: tuple[str, str] | None = None
    task: asyncio.Task[None] | None = None
    # Bumped when a gap starts, so an answer about pre-gap audio is never shown.
    generation: int = 0
    # Audio position where the last gap ended, and whether to accept one answer.
    gap_at: float | None = None
    fast_path: bool = False
    # Radio only: a station that matches nothing is in an advert or a talk break.
    fast_interval: float = 6.0
    settled_offset: float = 45.0
    # Cadence once a track is identified and still far from its end.
    quiet_interval: float = 90.0
    arm_percent: float = 80.0
    # Used when the library does not know the track: arm this many seconds in.
    arm_offset: float = 180.0
    deep_gap_db: float = 15.0
    end_margin: float = 15.0
    # Nothing is playing: wait this long before asking again, until a rise wakes us.
    idle_interval: float = 300.0
    idle: bool = False
    # Where the match sat in the track, and when that was measured, so the
    # position can be extrapolated between requests.
    track_key: tuple[str, str] | None = None
    track_offset: float | None = None
    track_started_at: float | None = None
    track_duration: float | None = None
    radio: bool = False
    talk_fallback: bool = False
    talk_after_misses: int = 2
    live_fallback: bool = True
    levels: deque[float] = field(default_factory=lambda: deque(maxlen=10))
    last_flat_warning: float = 0.0
    last_level: float | None = None
    last_peak: float = -120.0
    last_dc: float = -120.0
    last_clip: float = 0.0
    dumped: bool = False
    misses: int = 0
    relock_single: bool = False
    # Speech detection: the gate buffers audio, the task classifies one window
    # at a time, and the timings feed the slow-host guard.
    speech: SpeechGate | None = None
    speech_task: asyncio.Task[None] | None = None
    speech_frozen: bool = False
    speech_disabled: bool = False
    speech_timings: deque[float] = field(default_factory=lambda: deque(maxlen=5))
    request: asyncio.Task[Recognition | None] | None = None
    stopped: bool = False
    # Set when a gap ends or the deadline moves, to wake the recognition loop.
    wake: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class _SideEpisode:
    """One side-end episode, shared by its first event and every repeat."""

    side_id: str
    label: str
    repeat_index: int = 0
    last_event_at: float = 0.0
    player_id: str | None = None


class ShazamNowPlayingProvider(AudioAnalysisProvider):
    """Recognise the audio of a live source with Shazam and report it as now-playing."""

    # Live sources (turntables, tape decks, line-ins) and radio stations, which
    # often send no metadata of their own.
    media_types = frozenset({MediaType.AUDIO_SOURCE, MediaType.RADIO})

    # A cast receiver publishes an audio source like the turntable does, so the
    # provider domain is what tells them apart.
    CAST_PROVIDERS = frozenset({"airplay_receiver", "ariacast_receiver"})
    # A window slower than this on average means the host cannot keep up.
    SLOW_INFERENCE_SECONDS = 2.0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the provider."""
        super().__init__(*args, **kwargs)
        self._shazam: Any = None
        self._classifier: ClapClassifier | None = None
        self._state: dict[str, _SessionState] = {}
        self._duration_cache: dict[tuple[str, str], list[float]] = {}
        # Announcements are keyed by the source URI, not by the session: the
        # clip stops the source, which ends the session and starts a new one.
        self._announce_tasks: dict[str, asyncio.Task[None]] = {}
        self._repeat_tasks: dict[str, asyncio.Task[None]] = {}
        self._music_at: dict[str, float] = {}
        self._episodes: dict[str, _SideEpisode] = {}

    async def handle_async_init(self) -> None:
        """Create the Shazam client once for every session to share."""
        # Imported here so the provider module stays importable without the
        # requirement installed, which keeps the tests free of the network stack.
        from shazamio import Shazam  # noqa: PLC0415

        self._shazam = Shazam(segment_duration_seconds=MAX_WINDOW)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this provider instance."""
        # The picker follows the TTS engine Music Assistant already uses unless
        # the user chooses one; it also carries the alert when none is loaded.
        tts_entries = await create_tts_engine_config_entries(
            self.mass,
            CONF_ANNOUNCE_TTS,
            depends_on=CONF_ANNOUNCE,
            category="announcements",
        )
        for entry in tts_entries:
            entry.category_label = "Announcements"
        hass_prov = self.mass.get_provider("hass")
        hass_client = getattr(hass_prov, "hass", None)
        hass_ready = bool(
            hass_prov
            and getattr(hass_prov, "available", False)
            and hass_client
            and getattr(hass_client, "connected", False)
        )
        # Normal: what changes the behaviour a listener notices.
        # Advanced: numbers that only need touching when a source misbehaves.
        return (
            ConfigEntry(
                key=CONF_SPEECH,
                category="general",
                category_label="General",
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_SPEECH,
                options=[
                    ConfigValueOption(SPEECH_OFF, title="Off"),
                    ConfigValueOption("radio_casts", title="Radio and casts"),
                    ConfigValueOption(SPEECH_ALL, title="Every live input"),
                ],
                required=False,
            ),
            ConfigEntry(
                key="speech_resource_warning",
                category="general",
                category_label="General",
                type=ConfigEntryType.ALERT,
                required=False,
            ),
            ConfigEntry(
                key=CONF_SOURCE_LABEL,
                category="general",
                category_label="General",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_SOURCE_LABEL,
                required=False,
            ),
            ConfigEntry(
                key=CONF_SHOW_POSITION,
                category="general",
                category_label="General",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_SHOW_POSITION,
                required=False,
            ),
            ConfigEntry(
                key=CONF_INTERVAL,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_INTERVAL,
                range=(MIN_INTERVAL, MAX_INTERVAL),
                required=False,
            ),
            ConfigEntry(
                key=CONF_FAST_INTERVAL,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_FAST_INTERVAL,
                range=(MIN_FAST_INTERVAL, MAX_FAST_INTERVAL),
                required=False,
            ),
            ConfigEntry(
                key=CONF_CONSENSUS,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_CONSENSUS,
                range=(MIN_CONSENSUS, MAX_CONSENSUS),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_WINDOW,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_WINDOW,
                range=(MIN_WINDOW, MAX_WINDOW),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_SILENCE,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_SILENCE_DBFS,
                range=(MIN_SILENCE_DBFS, MAX_SILENCE_DBFS),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_SETTLED_OFFSET,
                category="general",
                category_label="General",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_SETTLED_OFFSET,
                range=(MIN_SETTLED_OFFSET, MAX_SETTLED_OFFSET),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_GAP_DROP,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_GAP_DROP_DB,
                range=(MIN_GAP_DROP_DB, MAX_GAP_DROP_DB),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_DEEP_GAP,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_DEEP_GAP,
                range=(MIN_DEEP_GAP, MAX_DEEP_GAP),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_GAP_RESET,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_GAP_RESET_SECONDS,
                range=(MIN_GAP_RESET_SECONDS, MAX_GAP_RESET_SECONDS),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_FAST_RELOCK,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_FAST_RELOCK,
                required=False,
            ),
            ConfigEntry(
                key=CONF_FAST_RELOCK_OFFSET,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_FAST_RELOCK_OFFSET,
                range=(MIN_FAST_RELOCK_OFFSET, MAX_FAST_RELOCK_OFFSET),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_QUIET_INTERVAL,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_QUIET_INTERVAL,
                range=(MIN_QUIET_INTERVAL, MAX_QUIET_INTERVAL),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_ARM_PERCENT,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_ARM_PERCENT,
                range=(MIN_ARM_PERCENT, MAX_ARM_PERCENT),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_ARM_OFFSET,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_ARM_OFFSET,
                range=(MIN_ARM_OFFSET, MAX_ARM_OFFSET),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_END_MARGIN,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_END_MARGIN,
                range=(MIN_END_MARGIN, MAX_END_MARGIN),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_IDLE_INTERVAL,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_IDLE_INTERVAL,
                range=(MIN_IDLE_INTERVAL, MAX_IDLE_INTERVAL),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_LIVE_FALLBACK,
                category="live",
                category_label="Turntable and live inputs",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_LIVE_FALLBACK,
                required=False,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_ANNOUNCE,
                required=False,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_MODE,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_ANNOUNCE_MODE,
                options=[
                    ConfigValueOption(ANNOUNCE_MODE_OFF, title="Off (events only)"),
                    ConfigValueOption(ANNOUNCE_MODE_CHIME, title="Chime only"),
                    ConfigValueOption(ANNOUNCE_MODE_CHIME_TEXT, title="Chime and announcement"),
                    ConfigValueOption(ANNOUNCE_MODE_TEXT, title="Announcement only"),
                ],
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_TEXT,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_ANNOUNCE_TEXT,
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            *tts_entries,
            ConfigEntry(
                key=CONF_ANNOUNCE_AFTER,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_ANNOUNCE_AFTER,
                range=(MIN_ANNOUNCE_AFTER, MAX_ANNOUNCE_AFTER),
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_CHIME_URL,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.STRING,
                default_value=DEFAULT_ANNOUNCE_CHIME_URL,
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_EVENT,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_ANNOUNCE_EVENT,
                required=False,
                depends_on=CONF_ANNOUNCE,
                read_only=not hass_ready,
            ),
            ConfigEntry(
                key="announce_ha_event_unavailable",
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.ALERT,
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_REPEAT,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_ANNOUNCE_REPEAT,
                required=False,
                depends_on=CONF_ANNOUNCE,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_REPEAT_INTERVAL,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_ANNOUNCE_REPEAT_INTERVAL,
                range=(MIN_ANNOUNCE_REPEAT_INTERVAL, MAX_ANNOUNCE_REPEAT_INTERVAL),
                required=False,
                depends_on=CONF_ANNOUNCE_REPEAT,
            ),
            ConfigEntry(
                key=CONF_ANNOUNCE_REPEAT_MAX,
                category="announcements",
                category_label="Announcements",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_ANNOUNCE_REPEAT_MAX,
                range=(MIN_ANNOUNCE_REPEAT_MAX, MAX_ANNOUNCE_REPEAT_MAX),
                required=False,
                depends_on=CONF_ANNOUNCE_REPEAT,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_RADIO,
                category="radio",
                category_label="Radio",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_RADIO,
                required=False,
            ),
            ConfigEntry(
                key=CONF_RADIO_GAP_DROP,
                category="radio",
                category_label="Radio",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_RADIO_GAP_DROP,
                range=(MIN_GAP_DROP_DB, MAX_GAP_DROP_DB),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_TALK_FALLBACK,
                category="radio",
                category_label="Radio",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_TALK_FALLBACK,
                required=False,
            ),
            ConfigEntry(
                key=CONF_TALK_MISSES,
                category="radio",
                category_label="Radio",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_TALK_MISSES,
                range=(MIN_TALK_MISSES, MAX_TALK_MISSES),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_SPEECH_ENTER,
                category="radio",
                category_label="Radio",
                type=ConfigEntryType.INTEGER,
                default_value=DEFAULT_SPEECH_ENTER,
                range=(MIN_SPEECH_ENTER, MAX_SPEECH_ENTER),
                required=False,
                advanced=True,
            ),
            ConfigEntry(
                key=CONF_DUMP,
                category="diagnostics",
                category_label="Diagnostics",
                type=ConfigEntryType.BOOLEAN,
                default_value=DEFAULT_DUMP,
                required=False,
                advanced=True,
            ),
        )

    async def get_diagnostics(self) -> dict[str, Any]:
        """
        Return the input health of every running session.

        The peak and the share of samples at full scale are what tell a clipped
        capture from a quiet one: a peak of 0 dBFS with a non-zero share means the
        source is being driven too hard, however good the music sounds.
        """
        return {
            "speech_model_loaded": bool(self._classifier and self._classifier.loaded),
            "sessions": {
                session_id: {
                    "source": str(state.streamdetails.provider),
                    "label": state.label,
                    "level_dbfs": None if state.last_level is None else round(state.last_level, 1),
                    "peak_dbfs": round(state.last_peak, 1),
                    "dc_dbfs": round(state.last_dc, 1),
                    "clipped_share": round(state.last_clip, 4),
                    "misses_in_a_row": state.misses,
                    "showing_source_name": state.reported is None,
                    "speech_frozen": state.speech_frozen,
                    "speech_disabled": state.speech_disabled,
                }
                for session_id, state in self._state.items()
            },
        }

    async def update_config(self, config: ProviderConfig, changed_keys: set[str]) -> None:
        """
        Apply new settings to the sessions that are already running.

        The base class reloads the provider whenever a value changes. That ends
        every analysis session, and Music Assistant does not attach a source that
        is already playing to the reloaded instance — recognition then stops
        until the source is restarted. Everything here is read per session, so
        the values are applied in place instead.
        """
        self.config = config
        if f"values/{CONF_LOG_LEVEL}" in changed_keys or "name" in changed_keys:
            self._set_log_level_from_config(config)
        radio_enabled = bool(self.get_config_value(CONF_RADIO, DEFAULT_RADIO))
        for session_id, state in list(self._state.items()):
            if state.radio and not radio_enabled:
                await self.cancel(session_id)
                continue
            await self._apply_config(state)
        if (
            not bool(self.get_config_value(CONF_ANNOUNCE, DEFAULT_ANNOUNCE))
            or not self._has_output()
        ):
            for uri in list(self._announce_tasks):
                self._cancel_pending_announcement(uri)
            for uri in list(self._repeat_tasks):
                self._cancel_repeats(uri)
        elif not self._announcement_repeat():
            for uri in list(self._repeat_tasks):
                self._cancel_repeats(uri)
        self.logger.info("Applied the new settings to %d running session(s)", len(self._state))

    async def _apply_config(self, state: _SessionState) -> None:
        """Re-read every setting for one running session."""
        consensus = int(self.get_config_value(CONF_CONSENSUS, DEFAULT_CONSENSUS) or 1)
        interval = float(self.get_config_value(CONF_INTERVAL, DEFAULT_INTERVAL) or DEFAULT_INTERVAL)
        state.interval = interval
        state.fast_interval = min(
            float(self.get_config_value(CONF_FAST_INTERVAL, DEFAULT_FAST_INTERVAL)),
            interval,
        )
        state.settled_offset = float(
            self.get_config_value(CONF_SETTLED_OFFSET, DEFAULT_SETTLED_OFFSET)
        )
        state.quiet_interval = float(
            self.get_config_value(CONF_QUIET_INTERVAL, DEFAULT_QUIET_INTERVAL)
        )
        state.arm_percent = float(self.get_config_value(CONF_ARM_PERCENT, DEFAULT_ARM_PERCENT))
        state.arm_offset = float(self.get_config_value(CONF_ARM_OFFSET, DEFAULT_ARM_OFFSET))
        state.deep_gap_db = float(self.get_config_value(CONF_DEEP_GAP, DEFAULT_DEEP_GAP))
        state.end_margin = float(self.get_config_value(CONF_END_MARGIN, DEFAULT_END_MARGIN))
        state.idle_interval = float(
            self.get_config_value(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL)
        )
        state.silence_dbfs = float(
            self.get_config_value(CONF_SILENCE, DEFAULT_SILENCE_DBFS) or DEFAULT_SILENCE_DBFS
        )
        state.show_position = bool(self.get_config_value(CONF_SHOW_POSITION, DEFAULT_SHOW_POSITION))
        state.fast_relock = bool(self.get_config_value(CONF_FAST_RELOCK, DEFAULT_FAST_RELOCK))
        state.fast_relock_offset = float(
            self.get_config_value(CONF_FAST_RELOCK_OFFSET, DEFAULT_FAST_RELOCK_OFFSET)
        )
        state.talk_fallback = bool(self.get_config_value(CONF_TALK_FALLBACK, DEFAULT_TALK_FALLBACK))
        state.talk_after_misses = int(
            self.get_config_value(CONF_TALK_MISSES, DEFAULT_TALK_MISSES) or DEFAULT_TALK_MISSES
        )
        state.detector = GapDetector(
            state.sample_rate,
            state.channels,
            state.sample_width,
            float_samples=state.float_samples,
            drop_db=self._gap_drop_for(state),
            long_gap_seconds=float(
                self.get_config_value(CONF_GAP_RESET, DEFAULT_GAP_RESET_SECONDS)
            ),
        )
        window = float(
            min(
                self.get_config_value(CONF_WINDOW, DEFAULT_WINDOW) or DEFAULT_WINDOW,
                MAX_WINDOW,
            )
        )
        if window != state.window:
            state.window = window
            state.ring = PcmRing.for_format(
                state.sample_rate,
                state.channels,
                window + RING_SLACK_SECONDS,
                state.sample_width,
            )
        state.recent = deque(state.recent, maxlen=max(1, consensus))
        wanted = self._speech_wanted(state.streamdetails) and self._has_memory_for_speech(
            "settings"
        )
        if wanted and state.speech is None and not state.speech_disabled:
            state.speech = self._make_gate(state)
            state.speech_timings.clear()
        elif not wanted:
            state.speech = None
            state.speech_frozen = False
        state.label = await self._source_label(state.streamdetails)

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
            if getattr(streamdetails, "stream_metadata", None) is not None:
                # Music Assistant keeps a station's own titles and discards what an
                # analysis provider reports (see _has_own_metadata), so analysing it
                # would spend Shazam requests and CPU on an answer nobody can see.
                self.logger.info(
                    "Not recognising %s: the station sends its own titles, which Music "
                    "Assistant prefers over anything recognised here",
                    session_id,
                )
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
        content_type = str(audio_format.content_type).lower()
        # ContentType formats itself as its lowercase value ("f32le"), so an
        # upper-case test never matched and a float source was downconverted as
        # if it were 32-bit int: every float read as its exponent bits, pinning
        # the level near -6 dBFS with a large DC offset.
        is_float = "f32" in content_type or "float" in content_type
        consensus = int(self.get_config_value(CONF_CONSENSUS, DEFAULT_CONSENSUS) or 1)
        interval = float(self.get_config_value(CONF_INTERVAL, DEFAULT_INTERVAL) or DEFAULT_INTERVAL)
        gap_drop = self._gap_drop_for(streamdetails)
        reset_gap = float(self.get_config_value(CONF_GAP_RESET, DEFAULT_GAP_RESET_SECONDS))
        deep_gap = float(self.get_config_value(CONF_DEEP_GAP, DEFAULT_DEEP_GAP))
        end_margin = float(self.get_config_value(CONF_END_MARGIN, DEFAULT_END_MARGIN))
        fast_interval = min(
            float(self.get_config_value(CONF_FAST_INTERVAL, DEFAULT_FAST_INTERVAL)),
            interval,
        )
        settled_offset = float(self.get_config_value(CONF_SETTLED_OFFSET, DEFAULT_SETTLED_OFFSET))
        fast_offset = float(
            self.get_config_value(CONF_FAST_RELOCK_OFFSET, DEFAULT_FAST_RELOCK_OFFSET)
        )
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
            streamdetails=streamdetails,
            detector=GapDetector(
                int(audio_format.sample_rate),
                int(audio_format.channels),
                sample_width,
                float_samples=is_float,
                drop_db=gap_drop,
                long_gap_seconds=reset_gap,
                deep_gap_db=deep_gap,
            ),
            fast_relock=bool(self.get_config_value(CONF_FAST_RELOCK, DEFAULT_FAST_RELOCK)),
            fast_relock_offset=fast_offset,
            fast_interval=fast_interval,
            settled_offset=settled_offset,
            quiet_interval=float(
                self.get_config_value(CONF_QUIET_INTERVAL, DEFAULT_QUIET_INTERVAL)
            ),
            arm_percent=float(self.get_config_value(CONF_ARM_PERCENT, DEFAULT_ARM_PERCENT)),
            arm_offset=float(self.get_config_value(CONF_ARM_OFFSET, DEFAULT_ARM_OFFSET)),
            deep_gap_db=deep_gap,
            end_margin=end_margin,
            idle_interval=float(self.get_config_value(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL)),
            radio=streamdetails.media_type == MediaType.RADIO,
            talk_fallback=bool(self.get_config_value(CONF_TALK_FALLBACK, DEFAULT_TALK_FALLBACK)),
            live_fallback=bool(self.get_config_value(CONF_LIVE_FALLBACK, DEFAULT_LIVE_FALLBACK)),
            talk_after_misses=int(
                self.get_config_value(CONF_TALK_MISSES, DEFAULT_TALK_MISSES) or DEFAULT_TALK_MISSES
            ),
            recent=deque(maxlen=max(1, consensus)),
        )
        # Speech detection is built lazily, on the first report Music Assistant
        # accepts: a station that turns out to have its own titles is refused at
        # that point, and loading a gigabyte of CLAP first would be wasted.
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
        self.logger.log(
            VERBOSE_LOG_LEVEL,
            "Gaps: %.0f dB below the programme, %.0fs to fall back; "
            "fast re-lock %s within %.0fs of a track start",
            gap_drop,
            reset_gap,
            "on" if state.fast_relock else "off",
            fast_offset,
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
        return await self._source_name(streamdetails)

    async def _source_name(self, streamdetails: StreamDetails) -> str | None:
        """Return the name of the source or station, regardless of the card setting."""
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
        """
        Copy the audio into the session ring and measure it for gaps.

        Music Assistant drops audio rather than waiting for a provider, so
        nothing here may take long: a level estimate per 250 ms of audio, and a
        report only when the gap says the reported track is over.
        """
        state = self._state.get(session_id)
        if state is None or state.stopped:
            return
        state.ring.write(pcm_chunk)
        for event in state.detector.feed(pcm_chunk):
            self._on_segment_event(session_id, state, event)
        if state.speech is not None and not state.speech_disabled:
            state.speech.feed(pcm_chunk)
            if state.speech.ready and state.speech_task is None:
                state.speech_task = self.mass.create_task(self._classify_speech(session_id, state))

    def _on_segment_event(self, session_id: str, state: _SessionState, event: SegmentEvent) -> None:
        """React to a gap in the input without touching the network."""
        if event.kind is SegmentEventKind.LEVEL_RISE:
            # Nothing is in flight to cancel: just wake the loop so the new audio
            # is looked at instead of waiting out the quiet interval.
            self.logger.debug("Level rose on %s", session_id)
            self._mark_music(state.streamdetails.uri)
            state.idle = False
            state.wake.set()
            return
        if event.kind is SegmentEventKind.GAP_START:
            # Whatever is in flight is about the audio before the gap.
            state.generation += 1
            self._cancel_request(state)
            self.logger.debug("Gap started on %s", session_id)
            self._schedule_announcement(session_id, state)
            return
        if event.kind is SegmentEventKind.GAP_LONG:
            # The track is over even if the stylus never comes back down.
            self._fall_back_to_source(session_id, state, f"the gap lasted {event.duration:.1f}s")
            self._announce_now(state, ANNOUNCE_REASON_GAP_LONG)
            return
        self._mark_music(state.streamdetails.uri)
        state.gap_at = event.at
        self.logger.debug("Gap of %.1fs ended on %s", event.duration, session_id)
        state.fast_path = True
        state.wake.set()

    def _fall_back_to_source(self, session_id: str, state: _SessionState, reason: str) -> None:
        """
        Show the source itself again, because the last recognised track is over.

        Music Assistant shows what this provider reports until it is replaced,
        so the fallback is a report of the source name rather than a withdrawal.
        """
        if state.reported is None or not state.label:
            return
        if not self.report_stream_metadata(session_id, StreamMetadata(title=state.label)):
            state.stopped = True
            self.logger.info(
                "Stopped recognising %s: the stream reports its own metadata", session_id
            )
            return
        state.reported = None
        state.recent.clear()
        self.logger.info("Back to %s: %s", state.label, reason)

    # --- side-end announcements -------------------------------------------

    def _side_end_enabled(self, state: _SessionState) -> bool:
        """Return whether this session may detect the end of a side."""
        return not state.radio and bool(self.get_config_value(CONF_ANNOUNCE, DEFAULT_ANNOUNCE))

    def _audio_mode(self) -> str:
        """Return the configured audio mode."""
        mode = str(
            self.get_config_value(CONF_ANNOUNCE_MODE, DEFAULT_ANNOUNCE_MODE)
            or DEFAULT_ANNOUNCE_MODE
        )
        if mode not in (
            ANNOUNCE_MODE_OFF,
            ANNOUNCE_MODE_CHIME,
            ANNOUNCE_MODE_CHIME_TEXT,
            ANNOUNCE_MODE_TEXT,
        ):
            return DEFAULT_ANNOUNCE_MODE
        return mode

    def _audio_enabled(self) -> bool:
        """Return whether a side end may play audio."""
        return bool(self.get_config_value(CONF_ANNOUNCE, DEFAULT_ANNOUNCE)) and (
            self._audio_mode() != ANNOUNCE_MODE_OFF
        )

    def _hass_provider(self) -> Any | None:
        """Return the Home Assistant plugin, if it is loaded."""
        return self.mass.get_provider("hass")

    def _hass_ready(self) -> bool:
        """Return whether the Home Assistant plugin is available and connected."""
        hass = self._hass_provider()
        client = getattr(hass, "hass", None)
        return bool(
            hass
            and getattr(hass, "available", False)
            and client
            and getattr(client, "connected", False)
        )

    def _event_enabled(self) -> bool:
        """Return whether a side end may fire a Home Assistant event."""
        return bool(self.get_config_value(CONF_ANNOUNCE_EVENT, DEFAULT_ANNOUNCE_EVENT)) and (
            self._hass_ready()
        )

    def _has_output(self) -> bool:
        """Return whether a side end has anything to do at all."""
        return self._audio_mode() != ANNOUNCE_MODE_OFF or bool(
            self.get_config_value(CONF_ANNOUNCE_EVENT, DEFAULT_ANNOUNCE_EVENT)
        )

    def _announcement_text(self) -> str:
        """Return the text to speak, falling back to the default when empty."""
        text = str(
            self.get_config_value(CONF_ANNOUNCE_TEXT, DEFAULT_ANNOUNCE_TEXT)
            or DEFAULT_ANNOUNCE_TEXT
        ).strip()
        return text or DEFAULT_ANNOUNCE_TEXT

    def _announcement_chime_url(self) -> str:
        """Return the HTTP chime address, or an empty string when unset."""
        return str(
            self.get_config_value(CONF_ANNOUNCE_CHIME_URL, DEFAULT_ANNOUNCE_CHIME_URL) or ""
        ).strip()

    def _announcement_tts_engine(self) -> str | None:
        """Return the selected TTS engine, or None to follow the server default."""
        value = str(
            self.get_config_value(CONF_ANNOUNCE_TTS, CONF_VALUE_GLOBAL) or CONF_VALUE_GLOBAL
        )
        return None if value == CONF_VALUE_GLOBAL else value

    def _announcement_delay(self) -> float:
        """Return how long a gap must stay open before the reminder."""
        return float(
            self.get_config_value(CONF_ANNOUNCE_AFTER, DEFAULT_ANNOUNCE_AFTER)
            or DEFAULT_ANNOUNCE_AFTER
        )

    def _announcement_repeat(self) -> bool:
        """Return whether the reminder repeats while nothing is playing."""
        return bool(self.get_config_value(CONF_ANNOUNCE_REPEAT, DEFAULT_ANNOUNCE_REPEAT))

    def _announcement_repeat_interval(self) -> float:
        """Return the seconds between two reminders."""
        return float(
            self.get_config_value(CONF_ANNOUNCE_REPEAT_INTERVAL, DEFAULT_ANNOUNCE_REPEAT_INTERVAL)
            or DEFAULT_ANNOUNCE_REPEAT_INTERVAL
        )

    def _announcement_repeat_max(self) -> int:
        """Return the maximum number of repeats, 0 meaning until music returns."""
        return int(
            self.get_config_value(CONF_ANNOUNCE_REPEAT_MAX, DEFAULT_ANNOUNCE_REPEAT_MAX) or 0
        )

    def _schedule_announcement(self, session_id: str, state: _SessionState) -> None:
        """Wait out the gap, then signal the side end if the input never came back."""
        if not self._side_end_enabled(state) or not self._has_output():
            return
        uri = state.streamdetails.uri
        if uri in self._announce_tasks:
            return
        gap_start = state.detector.gap_started_at
        if gap_start is None:
            return
        started = time.time()
        self._announce_tasks[uri] = self.mass.create_task(
            self._wait_for_side_end(session_id, state, gap_start, started)
        )

    async def _wait_for_side_end(
        self,
        session_id: str,
        state: _SessionState,
        gap_start: float,
        started: float,
    ) -> None:
        """Signal the side end once a gap has stayed open for the configured time."""
        uri = state.streamdetails.uri
        delay = self._announcement_delay()
        try:
            await asyncio.sleep(delay)
            if state.stopped or session_id not in self._state:
                return
            if not state.detector.in_gap or state.detector.gap_started_at != gap_start:
                return
            if self._music_at.get(uri, 0.0) > started:
                # music came back while the timer was running
                return
            await self._handle_side_end(uri, state, ANNOUNCE_REASON_GAP)
        finally:
            self._announce_tasks.pop(uri, None)

    def _announce_now(self, state: _SessionState, reason: str) -> None:
        """Signal the side end immediately, without waiting out the gap timer."""
        if not self._side_end_enabled(state) or not self._has_output():
            return
        uri = state.streamdetails.uri
        self._cancel_pending_announcement(uri)
        self.mass.create_task(self._handle_side_end(uri, state, reason))

    async def _handle_side_end(
        self,
        uri: str,
        state: _SessionState | None,
        reason: str,
        *,
        repeat: bool = False,
    ) -> bool:
        """Fire the event, play the audio and keep the episode state for this side end."""
        if not self._has_output():
            return False
        if state is not None and not self._side_end_enabled(state):
            return False
        episode = self._episodes.get(uri)
        music_at = self._music_at.get(uri, 0.0)
        now = time.time()
        if episode is None or music_at > episode.last_event_at:
            label = None
            if state is not None:
                label = state.label or await self._source_name(state.streamdetails)
            episode = _SideEpisode(
                side_id=str(uuid4()),
                label=label or uri,
                last_event_at=now,
            )
            self._episodes[uri] = episode
        elif repeat:
            episode.repeat_index += 1
        else:
            # a second detector for the same side end; the first one already fired
            return False
        fired_event = False
        played_audio = False
        if self._event_enabled():
            fired_event = await self._fire_ha_event(self._event_payload(uri, episode, reason))
        if self._audio_enabled():
            played_audio = await self._play_audio_announcement(uri, reason)
        if not fired_event and not played_audio:
            # nothing could be delivered: do not keep repeating a reminder that cannot play
            self._episodes.pop(uri, None)
            return False
        episode.last_event_at = time.time()
        if not repeat:
            self._start_repeats(uri, episode.player_id)
        return True

    async def _announce_side_end(
        self,
        uri: str,
        reason: str,
        *,
        force: bool = False,
        start_repeat: bool = True,
    ) -> bool:
        """Compatibility wrapper for the audio-only announcement path."""
        return await self._handle_side_end(uri, None, reason, repeat=not start_repeat)

    def _event_payload(
        self,
        uri: str,
        episode: _SideEpisode,
        reason: str,
    ) -> dict[str, Any]:
        """Return the Home Assistant event data for one side end."""
        triggered_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return {
            "source_uri": uri,
            "label": episode.label,
            "triggered_at": triggered_at,
            "repeat_index": episode.repeat_index,
            "side_id": episode.side_id,
            "reason": reason,
        }

    async def _fire_ha_event(self, payload: dict[str, Any]) -> bool:
        """Fire the side-end event on the Home Assistant event bus."""
        hass = self._hass_provider()
        client = getattr(hass, "hass", None)
        if (
            hass is None
            or not getattr(hass, "available", False)
            or client is None
            or not getattr(client, "connected", False)
        ):
            self.logger.warning(
                "Not firing %s: the Home Assistant plugin is unavailable or not connected",
                ANNOUNCE_EVENT_TYPE,
            )
            return False
        try:
            await client.send_command(
                "fire_event",
                event_type=ANNOUNCE_EVENT_TYPE,
                event_data=payload,
            )
        except Exception as err:  # noqa: BLE001 - an event must never kill recognition
            self.logger.warning("Could not fire %s on Home Assistant: %s", ANNOUNCE_EVENT_TYPE, err)
            return False
        self.logger.info(
            "Fired %s for %s (repeat %d, %s)",
            ANNOUNCE_EVENT_TYPE,
            payload["source_uri"],
            payload["repeat_index"],
            payload["reason"],
        )
        return True

    async def _play_audio_announcement(self, uri: str, reason: str) -> bool:
        """Play the side-end audio reminder on the player using this input."""
        if not self._audio_enabled():
            return False
        player = self._announcement_player(uri)
        if player is None:
            self.logger.debug("Not announcing %s: no player is using this input", uri)
            return False
        args = self._announcement_args()
        if args is None:
            return False
        self.logger.info("Announcing the end of the side on %s (%s)", player.name, reason)
        try:
            await self.mass.players.play_announcement(player.player_id, **args)
        except Exception as err:  # noqa: BLE001 - a reminder must never kill recognition
            self.logger.warning("Could not announce on %s: %s", player.name, err)
            return False
        await self._restore_source(player.player_id, uri)
        return True

    def _cancel_pending_announcement(self, uri: str) -> None:
        """Drop the timer that is waiting for a gap to become a side end."""
        task = self._announce_tasks.pop(uri, None)
        if task is not None and not task.done():
            task.cancel()

    def _cancel_repeats(self, uri: str) -> None:
        """Stop repeating the reminder for a source."""
        self._episodes.pop(uri, None)
        task = self._repeat_tasks.pop(uri, None)
        if task is not None and not task.done():
            task.cancel()

    def _mark_music(self, uri: str) -> None:
        """Record that music is playing again, closing any side-end episode."""
        self._music_at[uri] = time.time()
        self._cancel_pending_announcement(uri)
        self._cancel_repeats(uri)

    def _announcement_player(self, uri: str) -> Any | None:
        """Return the player that is playing this input, preferring a device over a group."""
        players = [
            player
            for player in self.mass.players.iter_players(False, False)
            if player.active_source == uri
        ]
        if not players:
            return None
        for player in players:
            if player.type != PlayerType.GROUP:
                return player
        return players[0]

    def _announcement_args(self) -> dict[str, Any] | None:
        """Return the arguments for Music Assistant's announcement command."""
        mode = self._audio_mode()
        if mode == ANNOUNCE_MODE_OFF:
            return None
        chime = self._announcement_chime_url()
        if mode == ANNOUNCE_MODE_CHIME:
            if not chime:
                self.logger.warning(
                    "Not announcing: chime only needs an HTTP chime URL in the settings"
                )
                return None
            return {"url": chime, "pre_announce": False}
        text = self._announcement_text()
        if not text:
            return None
        args: dict[str, Any] = {
            "message": text,
            "pre_announce": mode == ANNOUNCE_MODE_CHIME_TEXT,
        }
        if mode == ANNOUNCE_MODE_CHIME_TEXT and chime:
            args["pre_announce_url"] = chime
        if (engine := self._announcement_tts_engine()) is not None:
            args["tts_engine"] = engine
        return args

    async def _restore_source(self, player_id: str, uri: str) -> None:
        """Keep the input selected after the clip, so the next side still plays."""
        player = self.mass.players.get_player(player_id)
        if player is None or player.active_source == uri:
            return
        if player.active_source not in (None, player_id):
            # the user chose another source while the clip played; do not steal it
            return
        try:
            await self.mass.players.select_source(player_id, uri)
            self.logger.info("Re-selected %s on %s after the announcement", uri, player.name)
        except Exception as err:  # noqa: BLE001 - the reminder is best effort
            self.logger.warning("Could not re-select %s on %s: %s", uri, player.name, err)

    def _start_repeats(self, uri: str, player_id: str | None) -> None:
        """Repeat the reminder while the input stays quiet and selected."""
        if not self._announcement_repeat() or not self._has_output():
            return
        if uri in self._repeat_tasks:
            return
        self._repeat_tasks[uri] = self.mass.create_task(self._repeat_loop(uri, player_id))

    async def _repeat_loop(self, uri: str, player_id: str | None) -> None:  # noqa: C901, PLR0912
        """Repeat the reminder until music returns or the input is left."""
        interval = self._announcement_repeat_interval()
        maximum = self._announcement_repeat_max()
        try:
            while True:
                await asyncio.sleep(interval)
                episode = self._episodes.get(uri)
                if episode is None:
                    return
                if self._music_at.get(uri, 0.0) > episode.last_event_at:
                    self._episodes.pop(uri, None)
                    return
                if maximum and episode.repeat_index >= maximum:
                    self.logger.debug(
                        "Stopped repeating the reminder for %s after %d", uri, maximum
                    )
                    return
                if not self._has_output():
                    return
                if self._audio_enabled():
                    player = self._announcement_player(uri)
                    if player is None:
                        fallback = self.mass.players.get_player(player_id) if player_id else None
                        if fallback is None:
                            # no player to speak on; the event can still fire
                            pass
                        elif fallback.active_source not in (None, fallback.player_id):
                            self.logger.debug("The player left %s; stopping the reminder", uri)
                            return
                        else:
                            try:
                                await self.mass.players.select_source(fallback.player_id, uri)
                            except Exception as err:  # noqa: BLE001 - best effort
                                self.logger.warning(
                                    "Could not re-select %s for the reminder: %s", uri, err
                                )
                            await asyncio.sleep(1)
                            player = self._announcement_player(uri)
                    if player is not None:
                        episode.player_id = player.player_id
                        player_id = player.player_id
                elif player_id is not None:
                    # event-only: a player that chose another source means the user left
                    player = self.mass.players.get_player(player_id)
                    if player is not None and player.active_source not in (None, player_id):
                        self.logger.debug("The player left %s; stopping the reminder", uri)
                        return
                await self._handle_side_end(uri, None, ANNOUNCE_REASON_REPEAT, repeat=True)
        finally:
            self._repeat_tasks.pop(uri, None)

    @staticmethod
    def _cancel_request(state: _SessionState) -> None:
        """Stop a Shazam request whose audio no longer matches what plays."""
        if state.request is not None and not state.request.done():
            state.request.cancel()

    async def _finalize(self, session_id: str) -> AudioAnalysisData | None:
        """Return nothing: a live source is never stored as an analysis result."""
        return None

    async def cancel(self, session_id: str) -> None:
        """Stop recognising a session and drop its audio."""
        state = self._state.pop(session_id, None)
        if state is not None:
            state.stopped = True
            self._cancel_pending_announcement(state.streamdetails.uri)
            self._cancel_request(state)
            if state.speech_task is not None:
                state.speech_task.cancel()
                state.speech_task = None
            if state.task is not None:
                state.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await state.task
        await super().cancel(session_id)

    async def unload(self, is_removed: bool = False) -> None:
        """Stop every session and close the Shazam client."""
        for uri in list(self._announce_tasks):
            self._cancel_pending_announcement(uri)
        for uri in list(self._repeat_tasks):
            self._cancel_repeats(uri)
        self._music_at.clear()
        for session_id in list(self._state):
            await self.cancel(session_id)
        if self._shazam is not None:
            await self._shazam.close()
            self._shazam = None
        self._classifier = None
        await super().unload(is_removed)

    async def _recognise(self, session_id: str, state: _SessionState) -> None:
        """
        Ask Shazam about the newest audio until the session ends.

        A fixed interval is only the fallback now: the loop also wakes when a
        gap ends, waits until a full window of post-gap audio exists, and then
        asks once. That is what turns a new record from "up to 50 seconds of the
        previous title" into roughly the length of one window.
        """
        next_due = time.monotonic() + state.interval
        while not state.stopped:
            await self._sleep_until(state, next_due)
            state.wake.clear()
            if state.stopped or session_id not in self._state:
                return
            wait = self._wait_before_asking(state)
            if wait is not None:
                next_due = time.monotonic() + wait
                continue
            if state.ring.seconds < state.window:
                next_due = time.monotonic() + 1.0
                continue
            # Converting and measuring a window in Python takes most of a second on a small
            # ARM host. On the event loop that stalls every stream the server plays.
            prepared = await asyncio.to_thread(
                self._prepare_window, state, state.ring.read_last(state.window)
            )
            # The session may have ended while the thread ran
            if prepared is None or state.stopped or session_id not in self._state:
                state.stopped = True
                return
            sample, level, (peak_dbfs, dc_dbfs, clipped) = prepared
            if level < state.silence_dbfs:
                self.logger.debug("Skipping %s: %.1f dBFS is below the gate", session_id, level)
                next_due = time.monotonic() + state.interval
                continue
            self._maybe_dump(session_id, state, sample)
            state.last_level = level
            state.last_peak = peak_dbfs
            state.last_dc = dc_dbfs
            state.last_clip = clipped
            self._note_level(state, level, peak_dbfs, clipped)
            self.logger.log(
                VERBOSE_LOG_LEVEL,
                "Asking Shazam about the last %.0fs of %s "
                "(%.1f dBFS, peak %.1f, dc %.1f, %.2f%% clipped)",
                state.window,
                session_id,
                level,
                peak_dbfs,
                dc_dbfs,
                clipped * 100.0,
            )
            asked, result = await self._ask(state, sample)
            if not asked:
                next_due = time.monotonic() + state.interval
                continue
            if result is None:
                state.fast_path = False
                state.misses += 1
                self.logger.debug(
                    "No Shazam match in the last %.0fs of %s", state.window, session_id
                )
                self._fall_back_on_misses(session_id, state)
            else:
                state.misses = 0
                if self._accept(state, result):
                    self._report(session_id, state, result)
                    await self._note_track(state, result)
            next_due = time.monotonic() + self._interval_for(state, result)

    @staticmethod
    async def _sleep_until(state: _SessionState, next_due: float) -> None:
        """Wait for the deadline or for a gap to wake the loop, whichever is first."""
        timeout = max(0.0, next_due - time.monotonic())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(state.wake.wait(), timeout)

    @staticmethod
    def _wait_before_asking(state: _SessionState) -> float | None:
        """
        Return how long to wait before asking, when a gap just ended.

        Shazam needs a full window, and it must contain only post-gap audio,
        otherwise the answer is still the track that ended.
        """
        if state.speech_frozen:
            # An advert or a talk break: nothing to identify, and asking would
            # only spend a request Shazam throttles.
            return 1.0
        if state.gap_at is None:
            return None
        missing = state.window - (state.detector.seconds - state.gap_at)
        if missing > 0:
            return missing + 0.5
        state.gap_at = None
        return None

    async def _ask(self, state: _SessionState, sample: bytes) -> tuple[bool, Recognition | None]:
        """
        Ask Shazam about one window.

        Returns whether the answer is usable at all, and the answer itself: a
        gap that starts mid-request cancels it, and what it would have said is
        about the audio before the gap.
        """
        generation = state.generation
        started = time.monotonic()
        state.request = asyncio.create_task(
            identify(self._shazam, sample, state.sample_rate, state.channels)
        )
        try:
            result = await asyncio.wait_for(state.request, REQUEST_TIMEOUT)
        except TimeoutError:
            self.logger.debug("Shazam did not answer within %.0fs", REQUEST_TIMEOUT)
            return False, None
        except asyncio.CancelledError:
            if state.stopped:
                raise
            return False, None
        except Exception as err:  # noqa: BLE001 - the network fails in many ways
            self.logger.warning("Shazam request failed: %s", err)
            return False, None
        finally:
            state.request = None
        self.logger.log(
            VERBOSE_LOG_LEVEL,
            "Shazam answered %s in %.2fs",
            "nothing" if result is None else f"{result.artist} - {result.title}",
            time.monotonic() - started,
        )
        return state.generation == generation, result

    def _interval_for(  # noqa: PLR0911 - a priority ladder, one return per rule
        self, state: _SessionState, result: Recognition | None
    ) -> float:
        """
        Return how long to wait before asking again.

        An unsettled answer — the first answer of a track, a miss waiting to be
        confirmed, or a match near the start of a track — is checked again
        quickly. Once the same track has agreed twice and the match sits past the
        intro, the normal interval is enough: a song in the middle is not about
        to change.
        """
        quick = min(state.fast_interval, state.interval)
        if result is None and state.idle:
            # The card shows the source name and nothing is playing: stop asking
            # until the level rises again.
            return state.idle_interval
        if result is None:
            # One more quick answer decides whether this is an advert or a gap
            # in Shazam's knowledge; after that, wait out the normal interval.
            if state.misses < state.talk_after_misses:
                return quick
            return state.interval
        if state.reported is None or self._track_family(result.identity) != self._track_family(
            state.reported
        ):
            return quick
        if len(state.recent) < (state.recent.maxlen or 1):
            return quick
        offset = result.offset_seconds
        if offset is None or offset < state.settled_offset:
            return quick
        # With the track length known, the middle of a track needs only an
        # occasional confirmation; from the arm point on, ask quickly so a gap,
        # a DJ break or the next song is caught straight away.
        position = self._track_position(state)
        chosen = self._track_delay(state, position)
        self.logger.debug(
            "Cadence: offset %.0fs, position %.0fs of %.0fs (arm at %.0fs) -> next in %.0fs",
            offset,
            position if position is not None else -1.0,
            state.track_duration or 0.0,
            (state.track_duration or 0.0) * state.arm_percent / 100.0,
            chosen,
        )
        return chosen

    def _track_delay(self, state: _SessionState, position: float | None) -> float:
        """
        Return how long to wait while a track is identified.

        The quiet interval is a ceiling, never a schedule: the wait is clamped to
        the arm point and to the moment the track must have ended, because a 90 s
        sleep scheduled 7 s before the last fifth left a new song unnamed for a
        minute and a half.
        """
        quick = min(state.fast_interval, state.interval)
        quiet = max(state.interval, state.quiet_interval)
        if position is None:
            return state.interval
        if state.track_duration:
            arm_at = state.track_duration * state.arm_percent / 100.0
            if position >= arm_at:
                return quick
            ends_at = state.track_duration - state.end_margin
            return max(1.0, min(quiet, arm_at - position, ends_at - position))
        if state.arm_offset > 0:
            # Library does not know this record: arm after a fixed offset, which
            # most album tracks are well past.
            if position >= state.arm_offset:
                return quick
            return max(1.0, min(quiet, state.arm_offset - position))
        return state.interval

    @staticmethod
    def _track_position(state: _SessionState) -> float | None:
        """Return the estimated position in the recognised track, in seconds."""
        if state.track_offset is None or state.track_started_at is None:
            return None
        return state.track_offset + (time.monotonic() - state.track_started_at)

    @staticmethod
    def _track_family(identity: tuple[str, str]) -> tuple[str, str]:
        """
        Return the key that groups catalogue variants of one recording.

        Shazam alternates between entries like "Move on Up" and "Move on Up
        (Extended Version)" for the same audio, so the cadence must survive a
        flip; otherwise every answer restarts the position and nothing settles.
        """
        title, artist = identity
        # Compare the recording, not the catalogue entry: punctuation, bracketed
        # editions and remaster tags differ between entries for the same audio
        # ("Have You Ever Seen the Rain?" vs "... The Rain (2021 Remaster)").
        title = re.sub(r"[\[(].*?[\])]", " ", title.casefold())
        title = re.sub(
            r"\b(remaster(ed)?|deluxe|expanded|edition|version|reissue|anniversary)\b",
            " ",
            title,
        )
        title = re.sub(r"[^\w\s]", " ", title)
        title = " ".join(title.split())
        artist = " ".join(re.sub(r"[^\w\s]", " ", artist.casefold()).split())
        return (title, artist)

    async def _note_track(self, state: _SessionState, result: Recognition) -> None:
        """
        Re-anchor the track position and look its length up once per track.

        Shazam reports where the window sits in its reference recording, so
        that offset plus the time since the answer gives the position without
        asking again.
        """
        family = self._track_family(result.identity)
        fresh = family != state.track_key
        if fresh:
            state.track_key = family
            state.track_duration = None
        if result.offset_seconds is not None:
            state.track_offset = result.offset_seconds
            state.track_started_at = time.monotonic()
        candidates = await self._track_candidates(result)
        state.track_duration = self._pick_duration(
            candidates, result.offset_seconds, keep=state.track_duration
        )
        if fresh and state.track_duration:
            self.logger.debug("Track length for %s is %.0fs", result.title, state.track_duration)

    @staticmethod
    def _pick_duration(
        candidates: list[float], offset: float | None, keep: float | None = None
    ) -> float | None:
        """
        Choose the catalogue length that still contains the matched offset.

        A long track has several catalogue entries — an edit and the full
        version — and the match says which one it is, because the offset cannot
        sit past the end of the recording that is playing.
        """
        offset = max(offset or 0.0, 0.0)
        if keep is not None and keep > offset + 1.0:
            return keep
        later = sorted(length for length in candidates if length > offset + 1.0)
        if later:
            return later[0]
        return max(candidates) if candidates else keep

    async def _track_candidates(self, result: Recognition) -> list[float]:
        """Return every library length for this track, cached per recognised track."""
        if result.identity in self._duration_cache:
            return self._duration_cache[result.identity] or []
        lengths: list[float] = []
        try:
            found = await self.mass.music.search(
                f"{result.title} {result.artist}".strip(),
                media_types=[MediaType.TRACK],
                limit=5,
            )
        except Exception as err:  # noqa: BLE001 - the library may be busy or empty
            self.logger.debug("Could not look up the length of %s: %s", result.title, err)
        else:
            lengths = sorted(
                {
                    float(duration)
                    for track in (found.tracks or [])
                    if (duration := getattr(track, "duration", None)) and float(duration) > 1.0
                }
            )
        self._duration_cache[result.identity] = lengths
        return lengths

    def _has_memory_for_speech(self, session_id: str) -> bool:
        """
        Return whether there is room to load the model, warning when there is not.

        Only the first load costs memory; once the model is in use, another
        session adds a buffer under a megabyte and needs no check.
        """
        if self._classifier is not None and self._classifier.loaded:
            return True
        free = available_memory_mb()
        if free is None or free >= REQUIRED_MEMORY_MB:
            return True
        self.logger.warning(
            "Not enabling speech detection for %s: %d MB free, about %d MB needed. "
            "Recognition continues without it.",
            session_id,
            free,
            REQUIRED_MEMORY_MB,
        )
        return False

    def _speech_wanted(self, streamdetails: StreamDetails) -> bool:
        """Return whether CLAP should listen to this source."""
        mode = str(self.get_config_value(CONF_SPEECH, DEFAULT_SPEECH) or DEFAULT_SPEECH)
        if mode == SPEECH_OFF:
            return False
        if streamdetails.media_type == MediaType.RADIO:
            return True
        if mode == SPEECH_ALL:
            return True
        domain = str(streamdetails.provider).split("--")[0]
        return domain in self.CAST_PROVIDERS

    def _gap_drop_for(self, source: object) -> float:
        """
        Return how far below the programme a gap sits, for this kind of source.

        A radio station's own dynamics move 10 dB and more, so the same threshold
        that correctly finds the groove between two vinyl tracks reports a dozen
        spurious gaps an hour on air. The two are separate settings.
        """
        radio = getattr(source, "media_type", None) == MediaType.RADIO or getattr(
            source, "radio", False
        )
        key = CONF_RADIO_GAP_DROP if radio else CONF_GAP_DROP
        default = DEFAULT_RADIO_GAP_DROP if radio else DEFAULT_GAP_DROP_DB
        return float(self.get_config_value(key, default))

    def _enable_speech(self, session_id: str, state: _SessionState) -> None:
        """Start speech detection once a report has been accepted for this session."""
        if state.speech is not None or state.speech_disabled:
            return
        if not self._speech_wanted(state.streamdetails):
            return
        if not self._has_memory_for_speech(session_id):
            return
        state.speech = self._make_gate(state)
        self.logger.debug("Speech detection is on for %s", session_id)

    def _make_gate(self, state: _SessionState) -> SpeechGate:
        """Build a session buffer for the audio format the source delivers."""
        is_radio = state.streamdetails.media_type == MediaType.RADIO
        enter = float(self.get_config_value(CONF_SPEECH_ENTER, DEFAULT_SPEECH_ENTER))
        return SpeechGate(
            state.sample_rate,
            state.channels,
            state.sample_width,
            float_samples=state.float_samples,
            tracker=SpeechTracker(enter_seconds=enter_seconds_for(is_radio, enter)),
        )

    async def _speech_classifier(self) -> ClapClassifier:
        """Return the shared classifier, loading it on first use."""
        if self._classifier is None:
            self._classifier = ClapClassifier()
        if not self._classifier.loaded:
            await asyncio.to_thread(self._classifier.load)
            self.logger.info("Speech detection model loaded")
        return self._classifier

    async def _classify_speech(self, session_id: str, state: _SessionState) -> None:
        """Classify one window and act on the transition it causes."""
        gate = state.speech
        try:
            if gate is None or state.stopped:
                return
            window = gate.window()
            started = time.monotonic()
            classifier = await self._speech_classifier()
            verdict = await asyncio.to_thread(classifier.classify, window)
            elapsed = time.monotonic() - started
        except ImportError as err:
            # torch and transformers are the server's, not a requirement of this
            # provider: a server that drops them must say so, not fail quietly.
            state.speech_disabled = True
            state.speech = None
            self.logger.warning(
                "Speech detection needs torch and transformers, which this server does not "
                "ship (%s); leaving %s on recognition only",
                err,
                session_id,
            )
            return
        except Exception as err:  # noqa: BLE001 - a model failure must not break the session
            state.speech_disabled = True
            state.speech = None
            self.logger.warning("Speech detection stopped on %s: %s", session_id, err)
            return
        finally:
            state.speech_task = None
        if session_id not in self._state:
            return
        self.logger.log(
            VERBOSE_LOG_LEVEL,
            "Speech gate %s: %s (margin %+.2f, %.2fs)",
            session_id,
            verdict.kind,
            verdict.margin,
            elapsed,
        )
        self._note_inference(session_id, state, elapsed)
        transition = gate.update(verdict.kind)
        if transition == "speech_start":
            if self._likely_vocal(state):
                # A song with vocals reads as speech for a few seconds; while we
                # know we are inside a recognised track, that is not a break.
                self.logger.debug(
                    "Speech on %s ignored: %.0fs into a known track",
                    session_id,
                    self._track_position(state) or 0.0,
                )
                return
            state.speech_frozen = True
            state.generation += 1
            self._cancel_request(state)
            self._fall_back_to_source(session_id, state, "the source started talking")
        elif transition == "speech_end":
            state.speech_frozen = False
            state.wake.set()

    def _likely_vocal(self, state: _SessionState) -> bool:
        """Return whether a speech verdict lands in the middle of a known track."""
        position = self._track_position(state)
        if position is None or not state.track_duration:
            return False
        return position < state.track_duration * state.arm_percent / 100.0

    def _note_inference(self, session_id: str, state: _SessionState, elapsed: float) -> None:
        """Disable speech detection when this host cannot keep up with it."""
        state.speech_timings.append(elapsed)
        if len(state.speech_timings) < 5:
            return
        ordered = sorted(state.speech_timings)
        median = ordered[len(ordered) // 2]
        if median <= self.SLOW_INFERENCE_SECONDS:
            return
        state.speech_disabled = True
        state.speech = None
        self.logger.warning(
            "Speech detection disabled on %s: %.1fs per window is too slow for this host",
            session_id,
            median,
        )

    @staticmethod
    def _window_stats(sample: bytes) -> tuple[float, float, float]:
        """
        Return the peak, the DC offset and the clipped share of a window.

        A peak at full scale with a clip share means the source is driven too
        hard. A large DC offset with a tiny crest factor means the samples were
        read with the wrong signedness: unsigned 16-bit taken as signed sits half
        way up the scale and swamps the music, which looks like a flat level.
        """
        import numpy as np  # noqa: PLC0415 - the provider already runs with numpy

        samples = np.frombuffer(sample, dtype="<i2")
        if samples.size == 0:
            return -120.0, -120.0, 0.0
        peak = int(np.abs(samples).max()) / 32768.0
        mean = abs(float(samples.mean())) / 32768.0
        clipped = float(np.count_nonzero(np.abs(samples) >= 32760)) / samples.size

        def to_db(value: float) -> float:
            return 20.0 * math.log10(value) if value > 0 else -120.0

        return to_db(peak), to_db(mean), clipped

    @staticmethod
    def _is_flat(levels: deque[float]) -> bool:
        """Return whether a full window of levels never moves by even 1 dB."""
        if len(levels) < (levels.maxlen or 10):
            return False
        return (max(levels) - min(levels)) < 1.0

    def _maybe_dump(self, session_id: str, state: _SessionState, sample: bytes) -> None:
        """Dump one window per session when the diagnostic option is on."""
        if not state.dumped and self.get_config_value(CONF_DUMP, DEFAULT_DUMP):
            self._dump_window(session_id, state, sample)

    def _dump_window(self, session_id: str, state: _SessionState, sample: bytes) -> None:
        """Write one window to disk so it can be inspected outside the server."""
        state.dumped = True
        try:
            # Under the server's storage, as other providers do, rather than a
            # path of our own at the root of /data.
            folder = pathlib.Path(self.mass.storage_path) / "shazam_nowplaying" / "debug"
            folder.mkdir(parents=True, exist_ok=True)
            name = session_id.rsplit("#", 1)[-1].rsplit("/", 1)[-1] or "window"
            path = folder / f"{name}.wav"
            path.write_bytes(to_wav_bytes(sample, state.sample_rate, state.channels, 16))
        except OSError as err:
            self.logger.warning("Could not write the diagnostic window: %s", err)
            return
        self.logger.info("Wrote one %0.fs window to %s", state.window, path)

    def _note_level(
        self, state: _SessionState, level: float, peak_dbfs: float, clipped: float
    ) -> None:
        """
        Warn, at most every five minutes, when the input never changes level.

        A clipped capture or a loud hum pins the RMS, which leaves the gap
        detector nothing to measure and hides a run-out completely.
        """
        state.levels.append(level)
        if not self._is_flat(state.levels) or state.misses < 2:
            return
        spread = max(state.levels) - min(state.levels)
        now = time.monotonic()
        if now - state.last_flat_warning < 300.0:
            return
        state.last_flat_warning = now
        self.logger.warning(
            "The input stays at %.1f dBFS with %.1f dB of variation or less "
            "(peak %.1f dBFS, %.2f%% of samples at full scale): it may be clipped or "
            "humming, which hides gaps. Check the capture gain.",
            level,
            spread,
            peak_dbfs,
            clipped * 100.0,
        )

    def _fall_back_on_misses(self, session_id: str, state: _SessionState) -> None:
        """
        Show the source again when nothing in the audio matches.

        A station that matches nothing is playing an advert, a talk break or
        music Shazam does not know; a turntable in its run-out matches nothing
        either way. The previous title is wrong in all of these, so the card goes
        back to the source name and the next match restores it after one answer.
        """
        if state.reported is None:
            return
        if not state.radio and state.idle:
            # Already given up on this stretch of silence; do not re-announce it.
            return
        if state.radio:
            if not state.talk_fallback or state.misses < state.talk_after_misses:
                return
        elif not state.live_fallback or state.misses < LIVE_MISSES:
            return
        self._fall_back_to_source(
            session_id, state, f"nothing matched in {state.misses} attempts in a row"
        )
        if not state.radio and state.streamdetails.uri not in self._announce_tasks:
            # no gap timer was running, so this fallback is the only side-end signal
            self._announce_now(state, ANNOUNCE_REASON_FALLBACK)
        state.relock_single = True
        if not state.radio:
            # A record that has ended leaves nothing to recognise: stop asking
            # every interval and wait for the level to rise again.
            state.idle = True
            self.logger.debug(
                "Nothing playing on %s: backing off to %.0fs", session_id, state.idle_interval
            )

    def _accept(self, state: _SessionState, result: Recognition) -> bool:
        """
        Return whether an answer may be reported.

        Normally two answers must agree. After a gap one is enough, when the
        window matched near the start of the track: that is a track that just
        began, which is exactly what a gap promises.
        """
        if state.relock_single:
            # A station that just came back from an advert is playing a song.
            state.relock_single = False
            state.recent.append(result.identity)
            return True
        if (
            state.reported is not None
            and result.identity != state.reported
            and result.offset_seconds is not None
            and result.offset_seconds <= state.fast_relock_offset
        ):
            # A different track that just started is not a vote to agree on,
            # it is a change: a station that segues songs never leaves a gap
            # for the cadence to react to.
            state.recent.clear()
            state.recent.append(result.identity)
            self.logger.debug(
                "New track at %.0fs into it: %s - %s",
                result.offset_seconds,
                result.artist,
                result.title,
            )
            return True
        if state.fast_path:
            state.fast_path = False
            offset = result.offset_seconds
            if state.fast_relock and offset is not None and offset <= state.fast_relock_offset:
                state.recent.append(result.identity)
                self.logger.debug("Relocked %.0fs into a track after a gap", offset)
                return True
        return self._confirmed(state, result)

    def _prepare_window(
        self, state: _SessionState, window: bytes
    ) -> tuple[bytes, float, tuple[float, float, float]] | None:
        """
        Return a window as 16-bit PCM with its level and stats, or None when it cannot be converted.

        Runs in a worker thread, so it reads only the session format, never the ring.
        """
        sample = self._sample_for_shazam(state, window)
        if sample is None:
            return None
        return sample, pcm_rms_dbfs(sample), self._window_stats(sample)

    def _sample_for_shazam(self, state: _SessionState, sample: bytes) -> bytes | None:
        """Return a window as 16-bit PCM, or None when it cannot be converted."""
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
        self._mark_music(state.streamdetails.uri)
        state.idle = False
        same_track = state.reported is not None and self._track_family(
            state.reported
        ) == self._track_family(result.identity)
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
            if state.radio:
                self.logger.info(
                    "Stopped recognising %s: Music Assistant keeps a station's own titles, "
                    "even one that never changes, so a recognised track cannot be shown",
                    session_id,
                )
            else:
                self.logger.info(
                    "Stopped recognising %s: the stream reports its own metadata", session_id
                )
            return
        if not same_track:
            self.logger.info("Recognised: %s - %s", result.artist, result.title)
        state.reported = result.identity
        self._enable_speech(session_id, state)
