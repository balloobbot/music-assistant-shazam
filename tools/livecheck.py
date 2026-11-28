# ruff: noqa: T201, PLC0415, INP001, S603
# ruff: noqa: T201, PLC0415
"""
Cut windows out of a real audio file and ask Shazam what they are.

Mimics the Music Assistant feed: ffmpeg decodes to 44.1 kHz / 16-bit / stereo
PCM, the bytes go into the same ring buffer the provider uses, and a 12 second
window is recognised from it.

    python tools/livecheck.py song.flac --offsets 20 90 180
"""

from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recognizer import WINDOW_SECONDS, PcmRing, identify, pcm_rms_dbfs

SAMPLE_RATE = 44100
CHANNELS = 2
FRAME_SECONDS = 1.0


def decode_window(path: str, offset: float, seconds: float) -> bytes:
    """Decode ``seconds`` of ``path`` from ``offset`` into raw s16le stereo PCM."""
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-ss",
        str(offset),
        "-t",
        str(seconds),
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


async def check_window(shazam: Any, path: str, offset: float, window: float) -> None:
    """Feed a window through the ring and report what Shazam answers."""
    pcm = decode_window(path, offset, window + 3.0)
    ring = PcmRing.for_format(SAMPLE_RATE, CHANNELS)
    block = int(SAMPLE_RATE * FRAME_SECONDS) * 2 * CHANNELS
    for start in range(0, len(pcm), block):
        ring.write(pcm[start : start + block])

    sample = ring.read_last(window)
    level = pcm_rms_dbfs(sample)
    started = time.monotonic()
    try:
        result = await identify(shazam, sample, SAMPLE_RATE, CHANNELS)
    except Exception as err:  # noqa: BLE001 - a probe reports whatever goes wrong
        print(f"  offset {offset:>6.1f}s  rms {level:6.1f} dBFS  ERROR {err!r}")
        return
    elapsed = time.monotonic() - started
    if result is None:
        print(f"  offset {offset:>6.1f}s  rms {level:6.1f} dBFS  no match ({elapsed:.2f}s)")
        return
    position = "" if result.offset_seconds is None else f" @{result.offset_seconds:.0f}s"
    print(
        f"  offset {offset:>6.1f}s  rms {level:6.1f} dBFS  "
        f"{result.artist} - {result.title}{position} "
        f"[album={result.album!r} art={'yes' if result.artwork_url else 'no'}] "
        f"({elapsed:.2f}s)"
    )


async def main() -> int:
    """Run the requested windows against Shazam."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="audio file to sample")
    parser.add_argument(
        "--offsets",
        nargs="+",
        type=float,
        default=[30.0],
        help="offsets in seconds to sample from",
    )
    parser.add_argument(
        "--window",
        type=float,
        default=WINDOW_SECONDS,
        help="window length in seconds (Shazam ignores 15 and above)",
    )
    args = parser.parse_args()

    from shazamio import Shazam

    print(f"{args.file} — window {args.window:.0f}s")
    async with Shazam() as shazam:
        for offset in args.offsets:
            await check_window(shazam, args.file, offset, args.window)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
