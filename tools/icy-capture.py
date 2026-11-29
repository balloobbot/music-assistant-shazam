# ruff: noqa: T201, INP001, S310
"""
Record a radio stream and the titles it announces, as labels for tuning.

Opens one ICY connection, so the audio and the `StreamTitle` blocks come from
the same bytes: every title change is stamped with seconds since the start.
Stations that announce nothing give an audio file and an empty label file,
which is still useful as an unlabelled corpus.

    python tools/icy-capture.py https://stream.radio357.pl/ --seconds 3600 \
        --audio /data/radio357.mp3 --labels /data/radio357.jsonl
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import time
import urllib.request
from typing import BinaryIO

USER_AGENT = "music-assistant-shazam-labeller/0.1"
TITLE = re.compile(rb"StreamTitle='(.*?)';", re.DOTALL)


def read_audio(response: BinaryIO, audio: BinaryIO, size: int) -> bool:
    """Copy exactly one metadata interval of audio; False when the stream ended."""
    remaining = size
    while remaining:
        chunk = response.read(remaining)
        if not chunk:
            return False
        audio.write(chunk)
        remaining -= len(chunk)
    return True


def read_title(response: BinaryIO) -> str | None:
    """Read one ICY metadata block and return the announced title, if any."""
    size_byte = response.read(1)
    size = (size_byte[0] if size_byte else 0) * 16
    if not size:
        return None
    match = TITLE.search(response.read(size))
    if match is None:
        return None
    return match.group(1).decode("utf-8", "replace").strip()


def record(url: str, seconds: int, audio_path: str, labels_path: str) -> int:
    """Stream for a while, writing the audio and the title changes."""
    request = urllib.request.Request(url, headers={"Icy-MetaData": "1", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        metainfo = int(response.headers.get("icy-metaint") or 0)
        print(
            f"connected: content-type={response.headers.get('content-type')} "
            f"icy-metaint={metainfo}",
            flush=True,
        )
        if metainfo <= 0:
            print("this stream sends no ICY metadata; labels will be empty", flush=True)

        started = time.monotonic()
        last_title: str | None = None
        titles = 0
        with (
            pathlib.Path(audio_path).open("wb") as audio,
            pathlib.Path(labels_path).open("w", encoding="utf-8") as labels,
        ):
            try:
                while time.monotonic() - started < seconds:
                    if metainfo <= 0:
                        chunk = response.read(65536)
                        if not chunk:
                            return 1
                        audio.write(chunk)
                        continue
                    if not read_audio(response, audio, metainfo):
                        return 1
                    title = read_title(response)
                    if not title or title == last_title:
                        continue
                    last_title = title
                    titles += 1
                    at = round(time.monotonic() - started, 3)
                    labels.write(json.dumps({"at": at, "title": title}) + "\n")
                    labels.flush()
                    print(f"{at:8.1f}s  {title}", flush=True)
            except KeyboardInterrupt:
                pass
    print(f"done: {titles} title(s)", flush=True)
    return 0


def main() -> int:
    """Parse the arguments and record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="stream URL")
    parser.add_argument("--seconds", type=int, default=3600, help="how long to record")
    parser.add_argument("--audio", required=True, help="audio file to write")
    parser.add_argument("--labels", required=True, help="jsonl of title changes")
    args = parser.parse_args()
    return record(args.url, args.seconds, args.audio, args.labels)


if __name__ == "__main__":
    raise SystemExit(main())
