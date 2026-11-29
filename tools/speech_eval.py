# ruff: noqa: T201, INP001, S603
"""
Score the CLAP speech gate against a recording, and against radio labels.

Two ways to check it:

- with ``--labels`` (the jsonl from ``icy-capture.py``), titles the station
  announced are the ground truth: a title that names the station itself, or that
  lasts less than 45 seconds, is a jingle, an advert or a link — everything else
  is music;
- without labels, the tool prints the verdict timeline, which is what the
  unlabelled Metal Top rips can offer.

    python tools/speech_eval.py capture.mp3 --labels capture.jsonl
    python tools/speech_eval.py "Metal Top 357 ... .mp3" --duration 600
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "shazam_nowplaying"))

import numpy as np
from speech import DEFAULT_SPEECH_BIAS, SAMPLE_RATE, ClapClassifier

BYTES_PER_SECOND = SAMPLE_RATE * 2
# A title shorter than this is a link or an advert, not a song.
SHORT_TITLE_SECONDS = 45.0


def decode(path: str, offset: float, duration: float) -> np.ndarray:
    """Decode the requested span to 48 kHz mono float32."""
    command = ["ffmpeg", "-v", "error", "-ss", str(offset)]
    if duration > 0:
        command += ["-t", str(duration)]
    command += [
        "-i",
        path,
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-",
    ]
    raw = subprocess.run(command, check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def load_labels(path: str) -> list[tuple[float, str]]:
    """Read the title changes recorded from the stream."""
    labels: list[tuple[float, str]] = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            labels.append((float(item["at"]), str(item["title"])))
    return labels


def label_at(labels: list[tuple[float, str]], at: float) -> str | None:
    """Return music or speech for a moment, from the titles around it."""
    current: tuple[float, str] | None = None
    following: tuple[float, str] | None = None
    for index, item in enumerate(labels):
        if item[0] <= at:
            current = item
            following = labels[index + 1] if index + 1 < len(labels) else None
        else:
            break
    if current is None:
        return None
    title = current[1].lower()
    if "radio 357" in title:
        return "speech"
    if following is not None and following[0] - current[0] < SHORT_TITLE_SECONDS:
        return "speech"
    return "music"


def _timeline(verdicts: list[tuple[float, str, float]], step: float) -> None:
    """Print the verdicts as runs, which is all an unlabelled file can show."""
    print("\ntimeline:")
    run_kind: str | None = None
    run_start = 0.0
    run_count = 0
    margins: list[float] = []
    for at, kind, margin in [*verdicts, (None, "", 0.0)]:
        if kind != run_kind:
            if run_kind is not None:
                print(
                    f"  {run_start:8.1f}s  {run_kind:6} {run_count * step:5.0f}s"
                    f"  margin {sum(margins) / len(margins):+.2f}"
                )
            run_kind, run_start, run_count, margins = kind, float(at or 0.0), 0, []
        if kind:
            run_count += 1
            margins.append(margin)


def _dump(path: str, verdicts: list[tuple[float, str, float]]) -> None:
    """Write the verdicts so a bias can be swept without running the model again."""
    lines = [
        json.dumps({"at": at, "kind": kind, "margin": margin}) + "\n"
        for at, kind, margin in verdicts
    ]
    pathlib.Path(path).write_text("".join(lines), encoding="utf-8")


def _score(labels: list[tuple[float, str]], verdicts: list[tuple[float, str, float]]) -> list[str]:
    """Compare the window verdicts with the labels and describe the result."""
    scored = [(at, kind) for at, kind, _ in verdicts if label_at(labels, at) is not None]
    if not scored:
        return ["", "no labelled windows"]
    truth = [label_at(labels, at) for at, _ in scored]
    speech_windows = [t for t in truth if t == "speech"]
    missed = [
        at
        for (at, kind), want in zip(scored, truth, strict=False)
        if want == "speech" and kind != "speech"
    ]
    false_alarm = [
        at
        for (at, kind), want in zip(scored, truth, strict=False)
        if want == "music" and kind == "speech"
    ]
    recall = 1 - len(missed) / len(speech_windows) if speech_windows else float("nan")
    music_windows = len(truth) - len(speech_windows)
    false_rate = len(false_alarm) / music_windows if music_windows else float("nan")
    lines = [
        f"\nwindows: {len(scored)}  (speech {len(speech_windows)}, music {music_windows})",
        f"talk recall: {recall:.1%}   music called speech: {false_rate:.1%}",
    ]
    if false_alarm:
        lines.append("false alarms at: " + ", ".join(f"{at:.0f}s" for at in false_alarm[:12]))
    if missed:
        lines.append("missed talk at: " + ", ".join(f"{at:.0f}s" for at in missed[:12]))
    return lines


def main() -> int:
    """Classify windows and report agreement and the timeline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="audio file to score")
    parser.add_argument("--labels", help="jsonl of title changes")
    parser.add_argument("--offset", type=float, default=0.0)
    parser.add_argument("--duration", type=float, default=0.0)
    parser.add_argument("--window", type=float, default=2.0)
    parser.add_argument("--step", type=float, default=2.0)
    parser.add_argument("--bias", type=float, default=DEFAULT_SPEECH_BIAS, help="speech bias")
    parser.add_argument("--dump", help="write verdicts as jsonl for a bias sweep")
    args = parser.parse_args()

    audio = decode(args.file, args.offset, args.duration)
    labels = load_labels(args.labels) if args.labels else None
    classifier = ClapClassifier()
    print("loading CLAP...", flush=True)
    classifier.load()

    size = int(SAMPLE_RATE * args.window)
    stride = max(1, int(SAMPLE_RATE * args.step))
    verdicts: list[tuple[float, str, float]] = []
    for start in range(0, len(audio) - size + 1, stride):
        verdict = classifier.classify(audio[start : start + size], bias=args.bias)
        verdicts.append((args.offset + start / SAMPLE_RATE, verdict.kind, verdict.margin))

    if args.dump:
        _dump(args.dump, verdicts)

    _timeline(verdicts, args.step)

    if not labels:
        print("\nno labels given: timeline only")
        return 0

    scored = [(at, kind) for at, kind, _ in verdicts if label_at(labels, at) is not None]
    if not scored:
        print("\nno labelled windows")
        return 0
    truth = [(at, label_at(labels, at)) for at, _ in scored]
    speech_windows = [t for _, t in truth if t == "speech"]
    music_windows = [t for _, t in truth if t == "music"]
    missed = [
        at
        for (at, kind), (_, want) in zip(scored, truth, strict=False)
        if want == "speech" and kind != "speech"
    ]
    false_alarm = [
        at
        for (at, kind), (_, want) in zip(scored, truth, strict=False)
        if want == "music" and kind == "speech"
    ]
    recall = 1 - len(missed) / len(speech_windows) if speech_windows else float("nan")
    false_rate = len(false_alarm) / len(music_windows) if music_windows else float("nan")
    print(f"\nwindows: {len(scored)}  (speech {len(speech_windows)}, music {len(music_windows)})")
    print(f"talk recall: {recall:.1%}   music called speech: {false_rate:.1%}")
    if false_alarm:
        print("false alarms at: " + ", ".join(f"{at:.0f}s" for at in false_alarm[:12]))
    if missed:
        print("missed talk at: " + ", ".join(f"{at:.0f}s" for at in missed[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
