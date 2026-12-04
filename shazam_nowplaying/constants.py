"""Constants of the Shazam now-playing provider."""

from __future__ import annotations

from typing import Final

# Config keys.
CONF_INTERVAL: Final[str] = "interval"
CONF_WINDOW: Final[str] = "window"
CONF_SILENCE: Final[str] = "silence_dbfs"
CONF_CONSENSUS: Final[str] = "consensus"
CONF_SHOW_POSITION: Final[str] = "show_position"
CONF_RADIO: Final[str] = "radio"
CONF_SOURCE_LABEL: Final[str] = "source_label"
CONF_FAST_INTERVAL: Final[str] = "fast_interval"
CONF_SETTLED_OFFSET: Final[str] = "settled_offset"
CONF_QUIET_INTERVAL: Final[str] = "quiet_interval"
CONF_ARM_OFFSET: Final[str] = "arm_offset_seconds"
CONF_ARM_PERCENT: Final[str] = "arm_percent"
CONF_GAP_RESET: Final[str] = "gap_reset_seconds"
CONF_DEEP_GAP: Final[str] = "deep_gap_db"
CONF_END_MARGIN: Final[str] = "end_margin_seconds"
CONF_IDLE_INTERVAL: Final[str] = "idle_interval"
CONF_GAP_DROP: Final[str] = "gap_drop_db"
CONF_RADIO_GAP_DROP: Final[str] = "radio_gap_drop_db"
CONF_FAST_RELOCK: Final[str] = "fast_relock"
CONF_FAST_RELOCK_OFFSET: Final[str] = "fast_relock_max_offset"
CONF_SPEECH: Final[str] = "speech_detection"
CONF_SPEECH_ENTER: Final[str] = "speech_enter_seconds"
CONF_LIVE_FALLBACK: Final[str] = "live_no_match_fallback"
CONF_DUMP: Final[str] = "dump_window"
CONF_TALK_FALLBACK: Final[str] = "radio_talk_fallback"
CONF_TALK_MISSES: Final[str] = "radio_talk_after_misses"
CONF_ANNOUNCE: Final[str] = "announce_side_end"
CONF_ANNOUNCE_MODE: Final[str] = "announce_mode"
CONF_ANNOUNCE_TEXT: Final[str] = "announce_text"
CONF_ANNOUNCE_TTS: Final[str] = "announce_tts_engine"
CONF_ANNOUNCE_AFTER: Final[str] = "announce_after_seconds"
CONF_ANNOUNCE_CHIME_URL: Final[str] = "announce_chime_url"
CONF_ANNOUNCE_REPEAT: Final[str] = "announce_repeat"
CONF_ANNOUNCE_REPEAT_INTERVAL: Final[str] = "announce_repeat_seconds"
CONF_ANNOUNCE_REPEAT_MAX: Final[str] = "announce_repeat_max"

# Seconds between two recognitions. Shazam throttles bursts: the first request
# answers in ~1.5 s, a rapid second one can be retried for a minute.
DEFAULT_INTERVAL: Final[int] = 25
MIN_INTERVAL: Final[int] = 15
MAX_INTERVAL: Final[int] = 300

# Signature length. Shazam's own clients send 12 s and answers nothing at all
# from 15 s upward, so 12 is both the default and the ceiling.
DEFAULT_WINDOW: Final[int] = 12
MIN_WINDOW: Final[int] = 6
MAX_WINDOW: Final[int] = 12

# PCM widths Shazam can take once converted (a live source often sends 32-bit float).
SUPPORTED_BIT_DEPTHS: Final[frozenset[int]] = frozenset({16, 24, 32})

# Below this level a window is silence, a run-out groove or a needle drop.
DEFAULT_SILENCE_DBFS: Final[int] = -45
MIN_SILENCE_DBFS: Final[int] = -80
MAX_SILENCE_DBFS: Final[int] = 0

# How many identical answers in a row decide that a track is really playing.
# One reports the first answer; two costs an interval but rejects a false match.
DEFAULT_CONSENSUS: Final[int] = 1
MIN_CONSENSUS: Final[int] = 1
MAX_CONSENSUS: Final[int] = 5

# Also recognise radio stations that send no metadata of their own.
DEFAULT_RADIO: Final[bool] = True

# Show the source (station or line-in) next to the album, so the card still says
# which input is playing once a track is recognised.
DEFAULT_SOURCE_LABEL: Final[bool] = True

# Report the position inside the recognised track, when the answer carries one.
DEFAULT_SHOW_POSITION: Final[bool] = False

# A lifted stylus, a side change or the run-out: a quiet run this long means the
# reported track is over, so the card falls back to the name of the source. Eight
# seconds leaves the ordinary gap between two tracks alone, which is 4 to 6 s on
# a pressing.
DEFAULT_DEEP_GAP: Final[int] = 15
MIN_END_MARGIN: Final[int] = 0
MAX_END_MARGIN: Final[int] = 120
DEFAULT_END_MARGIN: Final[int] = 15
MIN_IDLE_INTERVAL: Final[int] = 60
MAX_IDLE_INTERVAL: Final[int] = 1800
DEFAULT_IDLE_INTERVAL: Final[int] = 300
MIN_SPEECH_ENTER: Final[int] = 3
MAX_SPEECH_ENTER: Final[int] = 20
DEFAULT_SPEECH_ENTER: Final[int] = 6
DEFAULT_RADIO_GAP_DROP: Final[int] = 15
MIN_DEEP_GAP: Final[int] = 8
MAX_DEEP_GAP: Final[int] = 40
DEFAULT_GAP_RESET_SECONDS: Final[int] = 8
MIN_GAP_RESET_SECONDS: Final[int] = 0
MAX_GAP_RESET_SECONDS: Final[int] = 60

# How far below the programme a frame must fall to be quiet. A groove gap on a
# pressing sits 15 to 30 dB down, never at digital silence.
DEFAULT_GAP_DROP_DB: Final[int] = 15
MIN_GAP_DROP_DB: Final[int] = 6
MAX_GAP_DROP_DB: Final[int] = 40

# Recognise again as soon as a full window exists after a gap, and accept the
# first answer when it lands at the start of a track.
DEFAULT_FAST_RELOCK: Final[bool] = True
DEFAULT_FAST_RELOCK_OFFSET: Final[int] = 30
MIN_FAST_RELOCK_OFFSET: Final[int] = 5
MAX_FAST_RELOCK_OFFSET: Final[int] = 120

# While an answer is not settled — the first answer of a new track, a miss, or
# the start of a track — ask again sooner, so a change is confirmed in one quick
# poll instead of waiting out the full interval.
DEFAULT_FAST_INTERVAL: Final[int] = 12
MIN_QUIET_INTERVAL: Final[int] = 10
MAX_QUIET_INTERVAL: Final[int] = 600
DEFAULT_QUIET_INTERVAL: Final[int] = 90
MIN_ARM_PERCENT: Final[int] = 50
MAX_ARM_PERCENT: Final[int] = 95
DEFAULT_ARM_PERCENT: Final[int] = 80
MIN_ARM_OFFSET: Final[int] = 0
MAX_ARM_OFFSET: Final[int] = 900
DEFAULT_ARM_OFFSET: Final[int] = 180
MIN_FAST_INTERVAL: Final[int] = 5
MAX_FAST_INTERVAL: Final[int] = 60

# Once a track is confirmed and this far in, it is unlikely to change in the
# next few seconds, so the normal interval is enough.
DEFAULT_SETTLED_OFFSET: Final[int] = 45
MIN_SETTLED_OFFSET: Final[int] = 10
MAX_SETTLED_OFFSET: Final[int] = 300

# A radio station that matches nothing is playing an advert, a talk break or
# music Shazam does not know. The previous title is wrong in every case, so the
# card goes back to the station after this many answers in a row.
# Where CLAP may decide that a source is talking. A radio station and a cast
# receiver benefit; a turntable does not, and it costs about a gigabyte.
DEFAULT_SPEECH: Final[str] = "radio_casts"
SPEECH_OFF: Final[str] = "off"
SPEECH_RADIO_CASTS: Final[str] = "radio_casts"
SPEECH_ALL: Final[str] = "all"

DEFAULT_TALK_FALLBACK: Final[bool] = True

# A turntable in its run-out, or an input with nothing on it, matches nothing.
# After this many answers in a row the card goes back to the input name.
DEFAULT_LIVE_FALLBACK: Final[bool] = True
DEFAULT_DUMP: Final[bool] = False
LIVE_MISSES: Final[int] = 3
DEFAULT_TALK_MISSES: Final[int] = 1
MIN_TALK_MISSES: Final[int] = 1
MAX_TALK_MISSES: Final[int] = 5

# Announcements when a side ends. The reminder is played through Music
# Assistant's own announcement system on the player that consumes the input.
DEFAULT_ANNOUNCE: Final[bool] = False
ANNOUNCE_MODE_OFF: Final[str] = "off"
ANNOUNCE_MODE_CHIME: Final[str] = "chime"
ANNOUNCE_MODE_CHIME_TEXT: Final[str] = "chime_text"
ANNOUNCE_MODE_TEXT: Final[str] = "text"
DEFAULT_ANNOUNCE_MODE: Final[str] = ANNOUNCE_MODE_CHIME_TEXT
DEFAULT_ANNOUNCE_TEXT: Final[str] = "End of side"
DEFAULT_ANNOUNCE_EVENT: Final[bool] = False
CONF_ANNOUNCE_EVENT: Final[str] = "announce_ha_event"
ANNOUNCE_EVENT_TYPE: Final[str] = "shazam_nowplaying_side_end"
ANNOUNCE_REASON_GAP: Final[str] = "gap"
ANNOUNCE_REASON_GAP_LONG: Final[str] = "gap_long"
ANNOUNCE_REASON_FALLBACK: Final[str] = "fallback"
ANNOUNCE_REASON_REPEAT: Final[str] = "repeat"
# A public-domain two-tone chime published with this provider. The URL points
# at the commit that published the file, not a branch, so the clip cannot change
# without a new commit; users can replace it with a file on their own server.
DEFAULT_ANNOUNCE_CHIME_URL: Final[str] = (
    "https://raw.githubusercontent.com/mikekacz/music-assistant-shazam/"
    "c8ef61174f6c8cb090016c7fbc71ac1a21737f70/shazam_nowplaying/chime.mp3"
)
# A side that ends with a shallow run-out never reaches the deep-gap test, so
# the reminder is timed from the gap itself rather than from deep_gap_db.
DEFAULT_ANNOUNCE_AFTER: Final[int] = 30
MIN_ANNOUNCE_AFTER: Final[int] = 10
MAX_ANNOUNCE_AFTER: Final[int] = 300
DEFAULT_ANNOUNCE_REPEAT: Final[bool] = False
DEFAULT_ANNOUNCE_REPEAT_INTERVAL: Final[int] = 60
MIN_ANNOUNCE_REPEAT_INTERVAL: Final[int] = 30
MAX_ANNOUNCE_REPEAT_INTERVAL: Final[int] = 1800
DEFAULT_ANNOUNCE_REPEAT_MAX: Final[int] = 10
MIN_ANNOUNCE_REPEAT_MAX: Final[int] = 0
MAX_ANNOUNCE_REPEAT_MAX: Final[int] = 50

# Extra audio kept beyond the window, so a short source buffer still fills one.
RING_SLACK_SECONDS: Final[float] = 3.0

# shazamio retries a throttled request for about a minute before giving up.
REQUEST_TIMEOUT: Final[float] = 90.0
