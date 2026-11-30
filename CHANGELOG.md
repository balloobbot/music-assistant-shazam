# Changelog

## 0.3.3 — 2026-11-30

- Log the window's **peak and clipped-sample share** at verbose level, and include them in
  the flat-input warning, so a capture that is being driven too hard is named rather than
  guessed at.
- Expose the same figures in the provider's **diagnostics** per session: level, peak,
  clipped share, misses in a row and whether the card shows the source name.

## 0.3.2 — 2026-11-30

- **Run-out and idle inputs clear the card.** A live input that matches nothing three
  times in a row now falls back to its own name, the same way a radio station does —
  which catches a record that has ended even when the groove's level never drops.
  Setting: *Show the input name when nothing matches*, on by default.
- **Flat-input warning.** If the level of the audio being sent to Shazam varies by less
  than 1 dB across ten windows and nothing is matching, the provider logs that the input
  may be clipped or humming and that gaps cannot be detected — the diagnosis for a line
  in with too much gain.

## 0.3.1 — 2026-11-29

- Say plainly, in the radio setting and the README, that a station which announces any
  title is left alone — including one that repeats its own name, where Music Assistant
  shows that name instead of a recognised track. No behaviour change.
- Document the measured cost: 0.19 s per window, ~10% of a core per stream, 903 MB
  for the model and about 100 MB more for three streams at once.
- Warn and skip speech detection for a session when less than about 1.2 GB of memory is
  free, instead of risking an out-of-memory kill on a busy host.

## 0.3.0 — 2026-11-29

- **Speech detection with CLAP.** A two-second window is embedded with
  `laion/clap-htsat-fused` and compared with prompts for music and speech. Three seconds
  of speech clears the card and pauses Shazam requests; four seconds of music resume
  them. It runs in a worker off the audio path, costs about 0.2 s of CPU per window and
  roughly a gigabyte of memory, and disables itself on a host that cannot keep up.
- The setting chooses *Off*, *Radio and casts* (default) or *Every live input*, so a
  turntable stays on the gap detector alone. A live input needs 8 s of speech (radio
  3 s), because vinyl wobbles for a few seconds at track boundaries.
- Measured on an hour of Radio 357 with ICY labels: 94% of talk covered, 2.1% of music
  flagged, 13 of 14 breaks caught, median 2 s to react.
- Tools: `speech_eval.py` scores the gate against a recording, and `icy-capture.py`
  records a station together with the titles it announces, as labels.

## 0.2.0 — 2026-11-29

- **Gaps between tracks.** The audio is measured in 250 ms frames against the
  programme of the last ten seconds. A quiet run of 8 s that sits 22 dB down clears
  the card back to the source name, and recognition wakes on the gap instead of
  waiting out the interval.
- **Fast re-lock.** After a gap, one answer is enough when it matches within 30 s of a
  track's start, so the next record appears in about 15 s instead of up to 50. A needle
  dropped mid-track still needs the usual two agreeing answers.
- **Adaptive polling.** The interval is no longer fixed: 12 s while the answer is
  unsettled (a new track, a miss, or a match near the start), 25 s once the same answer
  has agreed twice and the match is 45 s into the track.
- **A change is not a vote.** When an answer names a different track and matched
  within its first 30 s, it is reported immediately instead of waiting for a second
  agreeing answer. On a station that segues songs with a jingle instead of silence,
  a change now lands in about 12–25 s rather than up to 50.
- **One answer is enough by default.** *Answers that must agree* and *Unmatched answers
  before falling back* both default to 1; raise either for a second opinion.
- **Settings no longer stop recognition.** The inherited `update_config` reloads the
  provider on any change, which ends the analysis session and leaves the source
  unrecognised until it is restarted; the settings are now applied to the running
  session in place.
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
