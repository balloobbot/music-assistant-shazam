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

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Recognition interval | 25 s | time between two Shazam requests |
| Audio sent to Shazam | 12 s | signature window, 12 is the maximum Shazam accepts |
| Silence gate | −45 dBFS | quieter windows are skipped |
| Answers that must agree | 2 | identical answers in a row before a track is reported |
| Show the source name | on | append the station or input to the album line |
| Also recognise radio stations | on | stations that send their own metadata are left alone |
| Show the position in the track | off | report the matched offset as progress |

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
