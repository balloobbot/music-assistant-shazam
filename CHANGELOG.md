# Changelog

## 0.5.1 — 2026-12-04

Follow-up to the catalog reading of 0.5.0, which accepted the release and asked for one change.

- **The default chime URL no longer follows `main`.** It is pinned to the commit that published
  `shazam_nowplaying/chime.mp3` (`c8ef611`), so the clip cannot change without a new commit —
  the immutability the adjacent comment always claimed. The saved value of an existing install is
  untouched; the new default applies to new setups.
- **A test guards the pin**: the default must name a full 40-character commit and no branch.

## 0.5.0 — 2026-12-03

A record side can now announce that it has ended.

- **The end of a side can play a reminder** on the player that is using the live input. It goes
  through Music Assistant's own announcement system, so it briefly interrupts the input and hands
  it back afterwards.
- **Three modes**: chime only, chime and announcement, or announcement only. The spoken text and
  the TTS voice are settings; the voice list comes from Music Assistant, so any installed TTS
  engine works and the default follows the server's announcement engine.
- **The reminder is timed from the gap, not from `deep_gap_db`.** A shallow run-out can sit only
  11 dB below the music and never reach the 15 dB deep-gap test; the side is still over. The
  default is 30 seconds, with `GAP_LONG` and the three-miss fallback as earlier or later triggers.
- **The input is re-selected after the clip.** The announcement stops the source; when Music
  Assistant leaves it unselected, the provider puts it back so the next side still plays.
- **An optional repeat** keeps reminding while the input stays selected and nothing is recognised,
  every 60 seconds by default, with a cap and a stop on new music or a source switch.
- **A Home Assistant event carries the same fact** for automations: `shazam_nowplaying_side_end`
  with `source_uri`, `label`, `triggered_at`, `repeat_index`, `side_id` and `reason`, fired
  **before** the audio clip and independently of it. With audio **Off** the event is the whole
  feature: no chime, no speech and no source interruption. Event-only repeats never touch the
  source. The `hass` plugin must be connected and its token must be an admin token; the switch is
  shown disabled with an alert when it is not, and an event that cannot fire is logged with no
  implicit audio fallback. Full contract and the silent-intro limit in
  [docs/side-end-events-spec.md](docs/side-end-events-spec.md).
- **The CLAP section carries a resource note** in the settings: about 590 MB of weights and
  ~1 GB of RAM, off for turntables by default and auto-disabled below 1200 MB.
- **A public-domain chime** ships with the provider (`shazam_nowplaying/chime.mp3`, CC0-1.0). The
  chime is an HTTP URL because Music Assistant's built-in chime is a local file; the docs show how
  to host one on Home Assistant instead.

## 0.4.1 — 2026-12-02

Follow-up to the catalog reading of 0.4.0, which accepted the release and left three suggestions.

- **The diagnostic window is labelled and documented.** *Save one window to disk for diagnosis*
  now has a label and a description in the settings, and writes under the server's storage
  (`<storage>/shazam_nowplaying/debug`) instead of a hardcoded `/data/shazam-debug`. It remains
  off by default and holds a copy of the source audio, which is worth deleting afterwards.
- **The CLAP weights are pinned and loaded as safetensors.** `laion/clap-htsat-fused` is fetched
  at revision `365dea6ef167def6676140ed93bbc43f84dabb28` with `use_safetensors=True`: the model is
  data, so a release cannot change under it, and nothing is unpickled.
- **The manifest description names the download** — about 590 MB of weights from Hugging Face,
  ~1 GB of RAM while loaded — because that description is what the Marketplace shows.
- **A missing `torch`/`transformers` says so.** They are the server's own, not requirements of
  this provider; a server that stops shipping them now logs which package is missing instead of
  disabling speech detection with a generic error.

## 0.4.0 — 2026-11-30

Recognition on a turntable now works, and Shazam is asked about a quarter as often. Every
number below comes from a real session; the reproduction steps and the reasoning are in
[docs/signal-and-settings.md](docs/signal-and-settings.md).

### Fixed

- **A 32-bit float source was read as 32-bit integer.** The type test was upper-case
  (`"F32" in str(content_type)`), but Music Assistant formats that value as the lower-case
  `f32le`, so every Sendspin source — the way a turntable reaches Music Assistant — was
  converted as if it were integer PCM. Everything derived from it was wrong: the level sat at a
  constant **−6 dBFS**, the peak never moved, gap detection found nothing, the flat-input
  warning fired permanently, and **the window sent to Shazam was that same corrupted audio**.
  A clean −23.01 dBFS tone measured −6.01 dBFS before the fix; afterwards the same window
  measures a normal crest factor (1.8 dB → **15.4 dB**) and titles are recognised again.
- **Crackle cancelled the run-out.** A gap closed on a single loud frame, and the pops in a
  real run-out groove did exactly that: five gaps on one side, none surviving the eight seconds
  needed to announce the end. A gap now closes only after the level stays up for **0.5 s**.
- **A catalogue variant counted as a new track.** Titles are compared with punctuation,
  bracketed editions and remaster tags removed, so "Have You Ever Seen the Rain?" and
  "… The Rain (2021 Remaster)" are one recording. That pair was re-reported three times in 26
  seconds with no fallback between them; across an hour, duplicates fell from 10 to 0.
- **The quiet wait could sleep past the end of a track.** One measured case slept 90 s with the
  arm point only 7 s away, leaving a new song unnamed for 91 s. The wait is now clamped to the
  arm point and to `end_margin_seconds` before the expected end.

### Changed

- **Polling follows the track.** Once a track is identified, checks drop to one every 90 s
  while it is well before its end and return to the quick interval from **80 % of the track**.
  The length comes from the Music Assistant library, falling back to arming 180 s in when the
  record is unknown; a catalogue with several entries uses the one that still contains the
  matched offset. Measured: 164 → 121 requests per hour on the same station.
- **Gap thresholds are per source.** *Drop that counts as a gap* is **10 dB** for a live input —
  the groove between two tracks measured 10–14 dB down — and a separate
  *Drop that counts as a gap on radio* defaults to **15 dB**, because a station's own dynamics
  and the pauses of a spoken ID reach 10 dB routinely (five minutes of Radio 357: six gaps at
  10 dB, three at 15).
- **The run-out depth is a setting.** A gap had to sit 22 dB below the programme to mean
  playback stopped, which a real run-out (measured **18 dB** down) never reaches; *Drop that
  means playback stopped* defaults to **15 dB**.
- **Radio speech needs 6 seconds, not 3.** On an hour of Radio Freccia the card dropped to the
  station and back every four seconds: 96 speech runs, half of them four seconds or shorter,
  one track reported eight times. Fallbacks fell from 20 to about 13 per hour, and speech is
  ignored while the provider knows it is inside a recognised track.
- **Nothing playing means no more asking.** After the card falls back, the provider waits
  `idle_interval` (**300 s**) instead of the normal interval; the level-rise event brings it
  back within seconds of the needle landing.

### Added

- **A louder track wakes the loop without a gap.** A step of **10 dB** above the programme,
  above −35 dBFS and held for a second, reports a rise and asks at once — for a segued
  boundary, or a groove too shallow to read as a gap.
- **Speech detection is built lazily**, on the first report Music Assistant accepts, so a
  station that will be refused never pays for the ~1 GB CLAP model.
- **A station that sends its own titles is not analysed at all.** Music Assistant prefers a
  station's metadata and refuses our reports, so analysing it was pure waste — nine seconds of
  model loading before the first answer revealed it.
- **The settings are grouped** — General, Turntable and live inputs, Radio, Diagnostics — with
  the speech switch first and its RAM cost in the name.
- **`tools/replay.py`** replays a recording through the same window, detector and Shazam call,
  so a tuning change can be judged on a corpus rather than on an hour of live radio.

### Notes

- A station that sends **any** title is never overridden, even a title that never changes; this
  is Music Assistant's rule (`audio_analysis.py`, `_has_own_metadata`), not a setting here.
  Radio ZAK is the worked example: its music is recognised reliably against a recording, and
  the answer is still discarded because the station repeats its own name.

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

- **Documented which stations are left alone.** A station that sends any title of its own
  is never overridden, even when that title never changes and is just the station name.
  The setting and the README now say so; behaviour is unchanged.
- **Documented what speech detection costs** so it can be judged before it is used:
  0.19 s of CPU per two-second window, roughly 10% of one core per stream, 903 MB for
  the model, and about 100 MB more for three concurrent streams.
- **Speech detection refuses to start on a full host.** Before loading the model it
  checks the memory available to the container and the host, and below about 1.2 GB it
  logs a line and leaves the session on recognition only, instead of risking an
  out-of-memory kill.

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
