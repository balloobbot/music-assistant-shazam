# ruff: noqa: T201, INP001, S603
"""
Find the gaps in a recording, with the detector the provider runs.

Decodes a file to the format a live source delivers, feeds it through
``GapDetector`` in real-time-sized blocks and prints every transition, so the
thresholds can be tuned on a known record or a known station instead of live.

    python tools/segmenter_eval.py side-a.flac --reset 3
    python tools/segmenter_eval.py station.mp3 --offset 600 --duration 300
"""

from __future__ import annotations

import argparse
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "shazam_nowplaying"))

from segmenter import (
    DEFAULT_DROP_DB,
    DEFAULT_MIN_GAP_SECONDS,
    GapDetector,
    SegmentEventKind,
)

SAMPLE_RATE = 44100
CHANNELS = 2
BYTES_PER_SECOND = SAMPLE_RATE * CHANNELS * 2


def decode(path: str, offset: float, duration: float) -> bytes:
    """Decode the requested span into raw s16le stereo PCM."""
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-ss",
        str(offset),
    ]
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
        str(CHANNELS),
        "-ar",
        str(SAMPLE_RATE),
        "-",
    ]
    return subprocess.run(command, check=True, capture_output=True).stdout


def main() -> int:
    """Measure the recording and print its gaps."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="audio file to measure")
    parser.add_argument("--offset", type=float, default=0.0, help="start position in seconds")
    parser.add_argument(
        "--duration", type=float, default=0.0, help="seconds to measure (0 = to the end)"
    )
    parser.add_argument("--drop-db", type=float, default=DEFAULT_DROP_DB)
    parser.add_argument("--min-gap", type=float, default=DEFAULT_MIN_GAP_SECONDS)
    parser.add_argument(
        "--reset",
        type=float,
        default=8.0,
        help="a gap this long falls back to the source name (the provider default)",
    )
    args = parser.parse_args()

    pcm = decode(args.file, args.offset, args.duration)
    detector = GapDetector(
        SAMPLE_RATE,
        CHANNELS,
        drop_db=args.drop_db,
        min_gap_seconds=args.min_gap,
        long_gap_seconds=args.reset,
    )
    print(
        f"{args.file} - {SAMPLE_RATE} Hz, {CHANNELS} ch, {len(pcm) / BYTES_PER_SECOND:.1f} s "
        f"(drop {args.drop_db:.0f} dB, min gap {args.min_gap:.1f} s, reset {args.reset:.0f} s)"
    )

    levels: list[float] = []
    gaps = resets = 0
    block = int(BYTES_PER_SECOND)
    for start in range(0, len(pcm), block):
        for event in detector.feed(pcm[start : start + block]):
            if event.kind is SegmentEventKind.GAP_START:
                gaps += 1
                print(f"{event.at + args.offset:9.2f}s  gap starts")
            elif event.kind is SegmentEventKind.GAP_LONG:
                resets += 1
                print(
                    f"{event.at + args.offset:9.2f}s  {event.duration:5.2f}s of quiet,"
                    f" {event.depth:4.0f} dB down  -> back to the source"
                )
            else:
                print(f"{event.at + args.offset:9.2f}s  gap ends, {event.duration:5.2f}s")
        if detector.level_dbfs is not None:
            levels.append(detector.level_dbfs)

    if levels:
        heard = [level for level in levels if level > -55.0]
        print(
            f"\nlevel: median {statistics.median(heard):6.1f} dBFS, "
            f"quietest {min(levels):6.1f} dBFS over {len(levels)} s"
        )
    print(f"{gaps} gap(s), {resets} long enough to fall back to the source")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
