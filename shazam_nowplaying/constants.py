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
DEFAULT_CONSENSUS: Final[int] = 2
MIN_CONSENSUS: Final[int] = 1
MAX_CONSENSUS: Final[int] = 5

# Also recognise radio stations that send no metadata of their own.
DEFAULT_RADIO: Final[bool] = True

# Show the source (station or line-in) next to the album, so the card still says
# which input is playing once a track is recognised.
DEFAULT_SOURCE_LABEL: Final[bool] = True

# Report the position inside the recognised track, when the answer carries one.
DEFAULT_SHOW_POSITION: Final[bool] = False

# Extra audio kept beyond the window, so a short source buffer still fills one.
RING_SLACK_SECONDS: Final[float] = 3.0

# shazamio retries a throttled request for about a minute before giving up.
REQUEST_TIMEOUT: Final[float] = 90.0
