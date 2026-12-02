"""
Decide whether a window of live audio is speech or music, with CLAP.

The model is LAION's CLAP, which is trained on ten seconds of audio and text
pairs, so a window is classified by comparing its embedding with the embeddings
of a few short prompts. Two things here are deliberately separate:

- :class:`ClapClassifier` owns the model and is the only part that needs torch.
- :class:`SpeechTracker` owns the decision and is plain arithmetic, so the
  hysteresis can be tested without a model or a download.

A window is never classified in the audio callback: the provider hands the
buffer to a worker and drops a window when the worker is still busy.
"""

from __future__ import annotations

import os
import pathlib
import threading
from dataclasses import dataclass, field
from typing import Any, Final

import numpy as np

try:  # the eval tool imports this module as a top-level file
    from .recognizer import downconvert_to_s16
except ImportError:  # pragma: no cover - only the tools path
    from recognizer import downconvert_to_s16  # type: ignore[no-redef]

MODEL_ID: Final[str] = "laion/clap-htsat-fused"
# The commit the weights are pinned to. The model is data, not code, and a
# release must not change under us: this revision is the one whose safetensors
# were read and measured.
MODEL_REVISION: Final[str] = "365dea6ef167def6676140ed93bbc43f84dabb28"
SAMPLE_RATE: Final[int] = 48000
DEFAULT_WINDOW_SECONDS: Final[float] = 2.0
# A verdict has to hold this long before it changes what the card shows, so a
# sung line or a single consonant cannot clear a playing song. A live input
# wobbles at track boundaries (measured on vinyl: 2-6 s of "speech" at margins of
# +0.05), so it needs a longer run before it is believed.
DEFAULT_ENTER_SECONDS: Final[float] = 3.0
# How far the music score may win before a window counts as music. Measured on
# an hour of Radio 357: 0 raises talk coverage from 76% to 94% for 0.5 points of
# false alarms, while vinyl music (margins around -0.2) stays music.
DEFAULT_SPEECH_BIAS: Final[float] = 0.10
LIVE_ENTER_SECONDS: Final[float] = 8.0
DEFAULT_EXIT_SECONDS: Final[float] = 4.0
# The model needs roughly this much free memory the first time it loads. Below
# it, enabling speech detection risks taking the whole server down with it.
REQUIRED_MEMORY_MB: Final[int] = 1200
# One second of slack in the ring, so a window can always be filled.
_RING_SLACK_SECONDS: Final[float] = 1.0

MUSIC_PROMPTS: Final[tuple[str, ...]] = (
    "music",
    "a song with instruments",
    "instrumental music",
    "a band playing music",
)
SPEECH_PROMPTS: Final[tuple[str, ...]] = (
    "a person speaking",
    "a news announcer talking",
    "someone talking on the radio",
)


def _embedding(output: Any) -> Any:
    """Return the pooled embedding, whichever shape the model version returns."""
    return getattr(output, "pooler_output", output)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What one window sounded like."""

    kind: str  # "music" or "speech"
    # Signed: speech score minus music score. Positive is speech; near zero is
    # unsure, and a small negative bias can buy recall at little false-alarm cost.
    margin: float


def to_mono_48k(
    pcm: bytes,
    sample_rate: int,
    channels: int,
    sample_width: int,
    *,
    float_samples: bool,
) -> np.ndarray:
    """
    Turn a chunk of PCM into mono float32 at the rate CLAP expects.

    The conversion is for a classifier, not for listening: linear interpolation
    to 48 kHz keeps every cue CLAP uses, at a fraction of the cost of a resampler.

    :param pcm: Raw little-endian PCM.
    :param sample_rate: Sample rate of the input.
    :param channels: Interleaved channels.
    :param sample_width: Bytes per sample.
    :param float_samples: True when a 4-byte input is IEEE float.
    """
    if sample_width == 3:
        pcm = downconvert_to_s16(pcm, sample_width, float_samples=False)
        sample_width = 2
    if sample_width == 2:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    elif sample_width == 4 and float_samples:
        samples = np.frombuffer(pcm, dtype="<f4").astype(np.float32)
    elif sample_width == 4:
        integers = np.frombuffer(pcm, dtype="<i4").astype(np.float32)
        samples = integers / 2147483648.0
    else:
        msg = f"unsupported sample width: {sample_width}"
        raise ValueError(msg)
    usable = len(samples) - len(samples) % max(1, channels)
    samples = samples[:usable]
    mono = samples.reshape(-1, channels).mean(axis=1)
    if sample_rate == SAMPLE_RATE or mono.size == 0:
        return mono
    wanted = round(mono.size * SAMPLE_RATE / sample_rate)
    if wanted <= 0:
        return np.zeros(0, dtype=np.float32)
    source = np.arange(mono.size, dtype=np.float64)
    target = np.linspace(0.0, mono.size - 1, wanted)
    return np.asarray(np.interp(target, source, mono), dtype=np.float32)


@dataclass
class SpeechTracker:
    """Turn a stream of per-window verdicts into start and end of speech."""

    enter_seconds: float = DEFAULT_ENTER_SECONDS
    exit_seconds: float = DEFAULT_EXIT_SECONDS
    speech: bool = False
    _run_kind: str = ""
    _run_seconds: float = 0.0

    def update(self, kind: str, seconds: float) -> str | None:
        """
        Feed one verdict and return a transition, if there is one.

        :param kind: "music" or "speech".
        :param seconds: How much audio the verdict covers.
        """
        if kind != self._run_kind:
            self._run_kind = kind
            self._run_seconds = 0.0
        self._run_seconds += seconds
        if not self.speech and kind == "speech" and self._run_seconds >= self.enter_seconds:
            self.speech = True
            return "speech_start"
        if self.speech and kind == "music" and self._run_seconds >= self.exit_seconds:
            self.speech = False
            return "speech_end"
        return None


class ClapClassifier:
    """The CLAP model, loaded once and shared by every session."""

    def __init__(self, model_id: str = MODEL_ID) -> None:
        """Keep the model id; nothing is loaded until the first classification."""
        self._model_id = model_id
        self._model: Any = None
        self._processor: Any = None
        self._text_embeddings: Any = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        """Return whether the model is in memory."""
        return self._model is not None

    def load(self) -> None:
        """
        Load the model and embed the prompts. Blocking; call from a worker thread.

        The prompt embeddings are computed once and the text tower is not kept,
        which is the difference between a gigabyte and two.
        """
        import torch  # noqa: PLC0415 - only needed when speech detection is on
        from transformers import ClapModel, ClapProcessor  # noqa: PLC0415

        with self._lock:
            if self._model is not None:
                return
            torch.set_num_threads(max(1, min(4, os.cpu_count() or 4)))
            processor = ClapProcessor.from_pretrained(self._model_id, revision=MODEL_REVISION)
            model = ClapModel.from_pretrained(
                self._model_id, revision=MODEL_REVISION, use_safetensors=True
            )
            model.eval()
            prompts = MUSIC_PROMPTS + SPEECH_PROMPTS
            inputs = processor(text=list(prompts), return_tensors="pt", padding=True)
            with torch.no_grad():
                text = _embedding(model.get_text_features(**inputs))
            text = text / text.norm(dim=-1, keepdim=True)
            self._text_embeddings = text
            self._processor = processor
            self._model = model

    def classify(self, window: np.ndarray, bias: float = DEFAULT_SPEECH_BIAS) -> Verdict:
        """
        Return what one window of 48 kHz mono audio sounds like.

        :param window: Mono float32 samples in [-1, 1].
        :param bias: How far the music score may win before the window is music;
            a small positive bias keeps adverts with a music bed on the speech side.
        """
        import torch  # noqa: PLC0415

        if self._model is None or self._processor is None or self._text_embeddings is None:
            msg = "the classifier is not loaded"
            raise RuntimeError(msg)
        inputs = self._processor(audio=[window], sampling_rate=SAMPLE_RATE, return_tensors="pt")
        with torch.no_grad():
            audio = _embedding(self._model.get_audio_features(**inputs))
        audio = audio / audio.norm(dim=-1, keepdim=True)
        scores = (audio @ self._text_embeddings.T).squeeze(0)
        music = float(scores[: len(MUSIC_PROMPTS)].mean())
        speech = float(scores[len(MUSIC_PROMPTS) :].mean())
        margin = speech - music
        return Verdict(kind="speech" if is_speech(margin, bias) else "music", margin=margin)


def available_memory_mb() -> int | None:
    """
    Return how much memory this process may still use, in MB.

    Both limits matter inside a container: the cgroup's, and the host's, so the
    smaller one wins. None means neither could be read.
    """
    headroom: int | None = None
    try:
        limit = pathlib.Path("/sys/fs/cgroup/memory.max").read_text().strip()
        if limit != "max":
            used = int(pathlib.Path("/sys/fs/cgroup/memory.current").read_text().strip())
            headroom = (int(limit) - used) // 1_000_000
    except OSError, ValueError:
        pass
    try:
        for line in pathlib.Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                host = int(line.split()[1]) // 1024
                headroom = host if headroom is None else min(headroom, host)
                break
    except OSError, ValueError, IndexError:
        pass
    return headroom


def enter_seconds_for(is_radio: bool, radio_seconds: float | None = None) -> float:
    """Return how long a speech verdict must hold for this kind of source."""
    if not is_radio:
        return LIVE_ENTER_SECONDS
    return DEFAULT_ENTER_SECONDS if radio_seconds is None else radio_seconds


def is_speech(margin: float, bias: float = DEFAULT_SPEECH_BIAS) -> bool:
    """Return whether a signed margin counts as speech under this bias."""
    return margin > -bias


@dataclass
class SpeechGate:
    """Buffer one session's audio and decide when speech starts and ends."""

    sample_rate: int
    channels: int
    sample_width: int
    float_samples: bool
    window_seconds: float = DEFAULT_WINDOW_SECONDS
    tracker: SpeechTracker = field(default_factory=SpeechTracker)
    _buffer: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))

    @property
    def capacity(self) -> int:
        """Return how many samples the ring keeps."""
        return int(SAMPLE_RATE * (self.window_seconds + _RING_SLACK_SECONDS))

    def feed(self, pcm: bytes) -> None:
        """Append a chunk of the session's PCM, keeping only the newest window."""
        mono = to_mono_48k(
            pcm,
            self.sample_rate,
            self.channels,
            self.sample_width,
            float_samples=self.float_samples,
        )
        if mono.size == 0:
            return
        self._buffer = np.concatenate((self._buffer, mono))[-self.capacity :]

    @property
    def ready(self) -> bool:
        """Return whether a full window is buffered."""
        return self._buffer.size >= int(SAMPLE_RATE * self.window_seconds)

    def window(self) -> np.ndarray:
        """Return the newest window, exactly as long as the model wants."""
        wanted = int(SAMPLE_RATE * self.window_seconds)
        return self._buffer[-wanted:]

    def update(self, kind: str) -> str | None:
        """Record one verdict and return the transition it caused."""
        return self.tracker.update(kind, self.window_seconds)
