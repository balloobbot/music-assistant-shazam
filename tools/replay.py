# ruff: noqa: T201, INP001, S603, S607, C901, PLR0912, PLR0915, PLW2901
"""
Replay a recording through the detection half of the provider, off the air.

This is the offline twin of a live session: it decodes a file to the same PCM the
provider receives, runs the same `GapDetector` and the same 250 ms frame
arithmetic, and - optionally - asks Shazam about the same 12 s windows at the same
offsets, so a tuning change can be judged against a recording instead of against
an hour of live radio.

    # detection only, no network
    tools/replay.py /data/zak.mp3 --labels /data/zak.jsonl

    # recognition as well, one request per --hop seconds of audio
    tools/replay.py /data/zak.mp3 --labels /data/zak.jsonl --shazam

    # a vinyl side: gaps matter, speech does not
    tools/replay.py side.wav --detector-only

Labels are the `{"at": seconds, "title": "..."}` lines `tools/icy-capture.py`
writes, or any JSONL of the same shape; they are used only to score answers.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import pathlib
import re
import subprocess
import sys
from collections.abc import Iterator

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from shazam_nowplaying.recognizer import identify
from shazam_nowplaying.segmenter import GapDetector, SegmentEventKind

RATE = 48000
CHANNELS = 2
BYTES_PER_SECOND = RATE * CHANNELS * 2


def decode(path: str) -> Iterator[bytes]:
    """Yield one second of s16 stereo PCM at a time, decoded by ffmpeg."""
    process = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "quiet",
            "-i",
            path,
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(RATE),
            "-ac",
            str(CHANNELS),
            "-",
        ],
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    while True:
        chunk = process.stdout.read(BYTES_PER_SECOND)
        if not chunk:
            break
        yield chunk
    process.wait()


def load_labels(path: str | None) -> list[tuple[float, str]]:
    """Return (seconds, title) pairs, sorted; empty when there is no label file."""
    if not path:
        return []
    points = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        points.append((float(row.get("at", 0.0)), str(row.get("title", ""))))
    points.sort()
    return points


def label_at(points: list[tuple[float, str]], seconds: float) -> str | None:
    """Return the title announced at this moment, or None when unknown."""
    current = None
    for at, title in points:
        if at <= seconds:
            current = title
        else:
            break
    return current


def normalise(text: str) -> str:
    """Lower-case, punctuation-free form, so labels and answers can be compared."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def matches(label: str, title: str, artist: str) -> bool:
    """Return whether an answer names the track the station announced."""
    want = normalise(label)
    got = normalise(f"{artist} {title}")
    if not want or not got:
        return False
    # A label is usually "Artist - Title"; the answer splits it, so accept either
    # side appearing in the other, or a long shared prefix.
    parts = [
        normalise(part) for part in re.split(r"\s+(?:-|\u2013|\u2014)\s+", label) if part.strip()
    ]
    if any(part and (part in got or got in part) for part in parts):
        return True
    return want in got or got in want


async def run(args: argparse.Namespace) -> int:
    """Replay the file and print what the provider would have done."""
    labels = load_labels(args.labels)
    detector = GapDetector(RATE, CHANNELS, drop_db=args.gap_drop, long_gap_seconds=args.gap_reset)

    shazam = None
    if args.shazam:
        from shazamio import Shazam  # noqa: PLC0415 - only needed when asking

        shazam = Shazam()

    seconds = 0.0
    next_ask = 0.0
    # One byte buffer, trimmed once per chunk: a per-chunk byte counter keeps the
    # window exact and cannot stall the way a float seconds budget can.
    window_bytes = int(args.window * BYTES_PER_SECOND)
    window = bytearray()
    asked = 0
    judged = 0
    correct = 0
    wrong: list[str] = []
    gaps = 0
    latencies: list[float] = []
    print(f"replaying {args.audio} ({'with' if shazam else 'without'} Shazam)")
    for chunk in decode(args.audio):
        seconds += len(chunk) / BYTES_PER_SECOND
        for event in detector.feed(chunk):
            if event.kind is SegmentEventKind.GAP_START:
                gaps += 1
                print(f"  {seconds:7.1f}s  gap started")
            elif event.kind is SegmentEventKind.GAP_LONG:
                print(f"  {seconds:7.1f}s  gap long ({event.duration:.1f}s) -> playback stopped")
            elif event.kind is SegmentEventKind.LEVEL_RISE:
                print(f"  {seconds:7.1f}s  level rose")

        window.extend(chunk)
        if len(window) > window_bytes:
            del window[: len(window) - window_bytes]

        if not shazam or seconds < next_ask:
            continue
        next_ask = seconds + args.hop
        pcm = bytes(window)
        started = time_monotonic()
        result = await identify(shazam, pcm, RATE, CHANNELS)
        if args.sleep:
            await asyncio.sleep(args.sleep)
        elapsed = time_monotonic() - started
        latencies.append(elapsed)
        asked += 1
        want = label_at(labels, seconds)
        if result is None:
            print(f"  {seconds:7.1f}s  nothing{'  [label: ' + want[:48] + ']' if want else ''}")
            continue
        answer = f"{result.artist} - {result.title}"
        if want:
            judged += 1
            if matches(want, result.title, result.artist):
                correct += 1
                print(f"  {seconds:7.1f}s  OK   {answer[:60]}  ({elapsed:.2f}s)")
            else:
                wrong.append(f"{seconds:7.1f}s expected {want[:44]!r} got {answer[:44]!r}")
                print(f"  {seconds:7.1f}s  MISMATCH {answer[:50]}  ({elapsed:.2f}s)")
        else:
            print(f"  {seconds:7.1f}s  {answer[:60]}  ({elapsed:.2f}s)")

    closer = getattr(shazam, "close", None)
    if closer is not None:
        with contextlib.suppress(Exception):
            await closer()

    print()
    print(f"audio       : {seconds:.0f}s")
    print(f"gap starts  : {gaps}")
    if shazam:
        print(f"requests    : {asked}")
        if latencies:
            ordered = sorted(latencies)
            print(
                f"latency     : median {ordered[len(ordered) // 2]:.2f}s  "
                f"p90 {ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]:.2f}s  "
                f"max {ordered[-1]:.2f}s"
            )
        if judged:
            print(f"accuracy    : {correct}/{judged} ({100.0 * correct / judged:.0f}%)")
        for line in wrong[: args.max_wrong]:
            print(f"  wrong     : {line}")
    return 0


def time_monotonic() -> float:
    """Return the monotonic clock, imported late so --detector-only never needs it."""
    import time  # noqa: PLC0415

    return time.monotonic()


def main() -> int:
    """Parse arguments and replay."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", help="file ffmpeg can read (mp3, wav, m4a, ...)")
    parser.add_argument("--labels", help="JSONL of {at, title} from icy-capture.py")
    parser.add_argument("--shazam", action="store_true", help="also ask Shazam")
    parser.add_argument("--window", type=float, default=12.0, help="window seconds (default 12)")
    parser.add_argument("--hop", type=float, default=30.0, help="seconds of audio per request")
    parser.add_argument(
        "--sleep",
        type=float,
        default=5.0,
        help="wall seconds between requests (default 5; 0 hammers Shazam and gets throttled)",
    )
    parser.add_argument("--gap-drop", type=float, default=10.0, help="gap_drop_db (default 10)")
    parser.add_argument(
        "--gap-reset", type=float, default=8.0, help="gap_reset_seconds (default 8)"
    )
    parser.add_argument("--max-wrong", type=int, default=10, help="how many mismatches to print")
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
