# Changelog

## 0.2.0 — 2026-11-29

- **Gaps between tracks.** The audio is measured in 250 ms frames against the
  programme of the last ten seconds. A quiet run of 8 s that sits 22 dB down clears
  the card back to the source name, and recognition wakes on the gap instead of
  waiting out the interval.
- **Fast re-lock.** After a gap, one answer is enough when it matches within 30 s of a
  track's start, so the next record appears in about 15 s instead of up to 50. A needle
  dropped mid-track still needs the usual two agreeing answers.
- **Radio talk and adverts.** When two answers in a row match nothing, the card returns
  to the station name; the next match restores the song after a single answer.
- New settings: *Gap before the card falls back* (8 s), *Drop that counts as a gap*
  (15 dB), *Recognise again quickly after a gap*, *Offset that counts as a track start*
  (30 s), *Fall back when a station matches nothing*, *Unmatched answers before falling
  back* (2).
- Settings are grouped into normal and advanced, and every description states the
  default and when to change it.
- Logging follows Music Assistant's levels, including *verbose*: track changes and
  fallbacks at info, gap and re-lock detail at debug, and one line per request (level,
  answer, time) at verbose.
- `tools/segmenter_eval.py` scores a recording offline with the same detector the
  provider runs.
- `tools/livecheck.py` and `tools/container_test.sh` work again after the repository
  restructure.

## 0.1.0 — 2026-11-28

- First release: identifies what a live input or a radio station plays with Shazam and
  reports it as now-playing metadata.
