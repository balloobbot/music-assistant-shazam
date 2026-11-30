# Shazam Now Playing — a Music Assistant provider

Identifies what a **live input** (turntable, tape deck, line-in) or a **radio station**
plays, with [Shazam](https://github.com/shazamio/ShazamIO), and reports it as the
now-playing metadata of the player. It never touches playback, never writes to the
library and stores nothing.

## Requirements

| Requirement | Why |
| :-- | :-- |
| **Music Assistant 2.11 or newer** | the provider uses the audio-analysis live-source hooks (`media_types`, `report_stream_metadata`), which do not exist in 2.10 and earlier |
| **A server build with aiosendspin 11** for a live input — MA `2.11.0.dev2026112803` or later | earlier 2.11 betas (`2.11.0b11`) cannot start a Sendspin source without local playback: the client logs `Ignoring source start: the client is unavailable or without playback`. Radio recognition is unaffected |
| **A live source that allows audio analysis**, or a radio station | Sendspin exposes *Allow audio analysis* per device, on by default; a source with it off is never analysed |
| **Outbound HTTPS to `shazam.com`** | recognition runs against Shazam's API. No account, key or subscription is needed |
| `shazamio 0.9.0` (installed automatically) | the recognition library, declared in `manifest.json`; wheels exist for x86_64 and aarch64, so a Pi or an ARM server works |

Nothing else is required: no database, no pre-indexed library, no ffmpeg on your side
(the server already ships it).

## Install

Install it from the **community catalog** in Music Assistant: Settings → Providers →
add **Shazam Now Playing**. The server installs the Python requirement by itself.

For development, clone this repository and run `scripts/run.sh`, which starts a server
in dev mode with this folder as its provider source.

## Options

Settings a listener changes without reading a manual are shown first; the numbers that
only need touching when a source misbehaves are under *Advanced*.

| Option | Default | Where | Meaning |
| :-- | :-- | :-- | :-- |
| Show the source name | on | normal | append the station or input to the album line; also what the fallback shows |
| Also recognise radio stations | on | normal | stations that send their own metadata are left alone, even a static station name |
| Show the position in the track | off | normal | report the matched offset as progress |
| Recognition interval | 25 s | normal | time between requests once a track is settled |
| Quick check interval | 6 s | normal | time between requests while an answer is unsettled |
| Recognise again quickly after a gap | on | normal | wake on the gap instead of waiting out the interval |
| Show the input name when nothing matches | on | normal | a run-out or an idle input clears the card after three misses |
| Detect speech with CLAP | radio and casts | normal | speech clears the card and pauses requests during adverts and links |
| Fall back when a station matches nothing | on | normal | adverts and talk breaks clear the song and show the station |
| Audio sent to Shazam | 12 s | advanced | signature window; 12 is the maximum Shazam accepts |
| Answers that must agree | 1 | advanced | identical answers in a row before a track is reported |
| Silence gate | −45 dBFS | advanced | quieter windows are skipped |
| Position after which checks slow down | 45 s | advanced | a confirmed track past this offset is checked at the normal interval only |
| Gap before the card falls back | 8 s | advanced | a quiet run this long means the record stopped; a track-to-track gap is 4–6 s |
| Drop that counts as a gap | 15 dB | advanced | how far below the programme the level must fall; a groove gap sits 15–30 dB down |
| Offset that counts as a track start | 30 s | advanced | after a gap, a match this near the beginning is reported after one answer |
| Unmatched answers before falling back | 1 | advanced | how many misses in a row it takes |

## How it works

```
live source ──1 s PCM──► process_pcm_chunk ─► ring buffer (window + 3 s)
                                                    │
                              every `interval` seconds, in a task
                                                    ▼
                              silence gate ─► last 12 s ─► s16 ─► WAV in memory
                                                    ▼
                              Shazam.recognize(bytes) ─► N agreeing answers
                                                    ▼
                              report_stream_metadata(title, artist, album, art)
```

- `process_pcm_chunk` only copies bytes: Music Assistant drops audio rather than waiting
  for a provider, so anything slow there costs audio.
- A live source rarely sends 16-bit PCM — a Sendspin line-in declares **32-bit float** —
  so the window is downconverted once per recognition.
- A live source produces no analysis row (`_finalize` returns `None`), and Music
  Assistant withdraws the reported metadata when the session ends.
- When a stream reports metadata of its own, Music Assistant refuses the report and the
  recogniser stops for that session.

### When the record ends

The audio is measured in 250 ms frames as it arrives, and each frame is compared with
the median of the programme heard in the last ten seconds. A live input is never
digital silence between two tracks — a groove gap sits 15 to 30 dB below the music —
so the comparison is relative, not a fixed level.

- A quiet run of **0.6 s** or more is a gap when the level falls off a cliff. A fade is
  not, until it has lasted **2 s**: a pressing with high surface noise fades into the
  gap instead of dropping, and a fade that stays down is a track ending.
- A gap of **8 s** or more means the record stopped or the side ended, and the card
  falls back to the station or the input name. Eight, not three, because the ordinary
  gap between two tracks is four to six seconds and clearing on every track change
  makes the card blink. The gap must also be **22 dB below the programme**: a song that
  merely goes quiet keeps its card, because clearing it would be worse than showing the
  previous title a little longer. Music Assistant shows a report until it is replaced,
  so the fallback is a report of the source name, not a withdrawal.
- **Nothing matching is also a run-out.** A stylus sitting in the run-out groove, or an
  input with nothing on it, matches nothing however long you wait. After three answers
  in a row that match nothing the card goes back to the input name — which covers the
  run-out even when the level gives nothing away.
- Either way the recogniser **wakes on the gap** and waits only for one full 12 s
  window of post-gap audio, instead of sleeping out the rest of the interval. After a
  gap, one answer is enough when the match lies within the first 30 s of the track:
  that is a record that just began. A needle dropped in the middle of a track still
  needs the usual agreement (one by default), because nothing about it says a track
  started.

The fallback needs the source name, so it is off when *Show the source name* is off.

### When the station goes to talk

A radio station needs no audio analysis for this: an advert, a talk break and a song
Shazam does not know all have one thing in common — **nothing matches**. When two
answers in a row match nothing, the card goes back to the station name, and the next
match brings the song back after a single answer.

That is deliberately not a speech detector. Broadcast processing flattens the pauses
and dynamics a speech detector would look for, and every cheap audio feature measured
on real streams (level pauses, stereo width, zero crossings) either measured the codec
or the compressor instead. What is left is the recognition itself, which is reliable
exactly when it matters: during an advert or a talk break, Shazam has nothing to say.

The cost is latency: the card clears on the first unmatched answer, so up to one
interval after the break starts. Raise *Unmatched answers before falling back* to 2 to
wait for a second opinion, at the cost of an interval.

### Speech detection (CLAP)

Shazam's no-match is a reliable but slow tell for talk. On top of it the provider
can ask a small audio model directly: every two seconds it embeds the live window with
**CLAP** (`laion/clap-htsat-fused`) and compares it with the embeddings of a few
prompts — *music*, *a song with instruments*, *a person speaking*, *someone talking on
the radio*. Whichever side wins, with a 3 s margin before the verdict changes.

- **3 s of speech** clears the card and **pauses Shazam requests** until 4 s of music
  return, so an advert or a DJ link costs nothing to identify and the card clears in
  about five seconds instead of waiting for a miss.
- It runs off the audio path: the window is classified in a worker, and a window is
  dropped rather than queued when the worker is busy.
- One window costs about **0.2 s of CPU** on a four-core host and the model holds
  roughly **1 GB** while it runs, downloaded on first use into the Hugging Face cache.
- **Radio and casts by default.** A turntable has no adverts and the vinyl path already
  has gap detection; choose *Every live input* to include it.
- **Slow hosts switch it off by themselves**: if the median window takes more than 2 s,
  detection is disabled for that session and the reason is logged.

It complements the no-match rule rather than replacing it: CLAP clears early during
talk, and a Shazam miss still clears for music that simply cannot be identified.

Measured on an hour of Radio 357 (ICY titles as labels, 13 ad breaks) and on two vinyl
rips: **94% of talk time covered, 2.1% of music time flagged, 13 of 14 breaks caught,
median 2 s delay.** A small bias (0.10) toward speech is what buys the coverage —
broadcast adverts sit under music beds and win on their own merit only narrowly.
On vinyl the same gate calls music with margins around −0.2 but wobbles for 2–6 s at
track boundaries, so a live input needs **8 s** of speech before the card reacts
(radio needs 3 s), and the feature is off for turntables by default.

### Performance

Measured on the four-core i5-7500T that runs this instance, with the model warm:

| | Cost |
| :-- | :-- |
| One window (2 s of audio) | **0.19 s** median, 0.30 s p90 |
| Per stream | about **10% of one core** — one inference every 2 s |
| Model in memory | **903 MB** peak (torch + CLAP), loaded once |
| One stream classifying | 997 MB |
| Three streams classifying together | **1099 MB** — about 100 MB for the extra two |
| Whole server, one radio session | ~2.2 GB of its 4 GB limit |

**Memory does not scale with the number of streams.** The model is loaded once per
provider and shared, and each session only holds a three-second buffer (well under a
megabyte), so two or three stations add CPU, not gigabytes. Music Assistant itself is
the rest of the figure — roughly 0.8 GB before the model is loaded.

Every request at *verbose* level logs the window's level, **peak** and **clipped-sample
share** — `(-21.4 dBFS, peak -3.2, 0.00% clipped)` — and the same values appear in the
provider's diagnostics for each running session, together with the misses in a row and
whether the card is showing the source name. A peak of 0 dBFS with a non-zero share is a
capture being driven too hard: the music sounds fine, but the level carries no dynamics
and gap detection cannot work.

Before the model is loaded, the provider checks how much memory it may still use — the
container's cgroup limit and the host's available memory, whichever is smaller. Below
about **1.2 GB** it logs a warning and leaves speech detection off for that session, so
recognition keeps working instead of the server risking an out-of-memory kill.

Three concurrent radio streams were observed running with no auto-disable and no
dropped windows. If a host cannot keep up — a median window above 2 s — speech detection
switches itself off for that session and logs why, which is the signal to lower the
number of analysed sources rather than wait.

### Stations that announce their own titles

The provider only works on stations that send nothing. Music Assistant treats any stream
metadata as the station describing itself, and a recognised track cannot override it — so
a station that broadcasts a single unchanging string (its own name is the common case) is
left alone and its card shows that string. That is a limitation of Music Assistant, not of
the recognition: if a station's card only ever shows the station name, the station is
announcing it. Radio Żak (`ra.man.lodz.pl`) is an example — one title, never updated.

### How often it asks

Two things keep a track change from taking two full intervals.

**A change is not a vote.** When an answer names a different track and matched within
the first 30 s of it, that is a track that just started, not a second opinion: it is
reported at once. With *Answers that must agree* at its default of one, a fresh
identification is also reported on the first answer; raise it to two to get the second
opinion back.

**The interval varies.** A request goes out every **12 s** while the answer is
unsettled — the first answer of a track, an answer that matched nothing, or a match
near the start of a track — and every **25 s** once the same answer has agreed twice
and the match sits 45 s into the track.

On Radio Freccia, which plays a five second jingle and one sentence between songs,
there is nothing to detect: the first window that contains only the new song still
appears 12 s after the change, and the next poll meets it. About 12–25 s instead of
up to 50.

The quick cadence has a floor. Shazam retries what it considers too soon, with answers
of 26 to 52 s, which is why 12 s is the default rather than 6: below that a quick check
can end up slower than the normal interval. If the verbose log shows those long
answers, raise *Quick check interval* rather than lowering it.

### Logging

The provider logs through Music Assistant and uses its levels, including *verbose*,
which is one step below debug. Set the provider's own level under
*Settings → Providers → Shazam Now Playing → Log level*, or leave it on *Global* to
follow the server.

| Level | What appears |
| :-- | :-- |
| info | a session starting, each recognised track, every fallback to the source |
| debug | gap starts and ends, re-locks, answers that matched nothing |
| verbose | one line per request: the window's level, and what Shazam answered and how long it took |

Verbose is the level to use when a source behaves oddly: it shows whether requests are
being made, how loud the window was, and whether an answer was empty or throttled.

## What was measured (2026-11-28)

| Case | Result |
| :-- | :-- |
| Real MP3s, 12 s windows at several positions | matched, correct offsets, album and artwork |
| Same track with a 6 s window | no match — 12 s is both floor and ceiling |
| Shazam request, normal | ~1.2–1.6 s |
| Shazam request, right after another | retried for up to ~53 s before answering |
| WAV from `ffmpeg -f wav -` (streaming header) | rejected: `SignatureError: unexpected end of file` |
| Radio Freccia, Virgin Radio (live) | matched in ~0.3 s |
| Antyradio (live, four different feeds) | never matched; a talk-heavy station with no ICY titles either |
| Vinyl through the Sendspin line-in | matched and shown on a player in another room |
| Pink Floyd — *Money* (382 s, digital) | two quiet passages of 1.0 s and 1.5 s; neither reached the fallback, so no false reset |
| *The Meters* (36 min vinyl rip video, 12 tracks) | 12 gaps for 11 boundaries — every track boundary found, depths 22–27 dB; 1 long enough to fall back |
| Alan Silvestri — *Predator* (75 min, two-sided vinyl rip) | 77 gaps, 6 long enough to fall back; a quiet score gives many shallow gaps, none of which clear the card |
| Rammstein — *Zeit* (single-file album, 44 min) | 17 gaps for 11 tracks, 1 long enough to fall back |
| MGO 2022 (80 min concert, talking between songs) | 21 gaps, 1 long enough to fall back — speech and applause never look like silence |
| Antyradio (5 min live, 128 kbps AAC) | nothing matched for the first two minutes, then *Republika — Odchodząc* matched: adverts and talk are exactly "no match" |

## Inspiration and credits

The idea comes from [**dejavu**](https://github.com/worldveil/dejavu) — the Python audio
fingerprinting library that made "capture the audio, fingerprint it, match it, show what
plays" a weekend project for a lot of people. Its pipeline (spectrogram peaks, locality
sensitive hashes, offset matching) is what this provider does in spirit; it keeps the shape
and swaps the local fingerprint database for Shazam's index, so nothing has to be
pre-indexed and a record that was never in a library can still be recognised.

Recognition itself is [**shazamio**](https://github.com/shazamio/ShazamIO), an asyncio
client of Shazam's own API, and the provider plugs into Music Assistant through its
audio-analysis live-source hooks.

## Licence

Apache-2.0.
