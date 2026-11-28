# Shazam Now Playing — Music Assistant provider

Identifies what plays on a **live input** (turntable, tape deck, line-in) with
[Shazam](https://github.com/shazamio/ShazamIO) and reports it as now-playing
metadata on the Music Assistant player. Nothing is stored, nothing is added to
the library, and playback is never touched.

This is the [dejavu](https://github.com/worldveil/dejavu) idea with the local
fingerprint database replaced by Shazam's cloud index: same pipeline (capture →
fingerprint → match → now-playing), no pre-indexing and no database, but the
match only works where the internet does.

## Status

Scaffold for **Music Assistant 2.11+**: it uses the audio-analysis
provider's live-source hooks (`media_types = {AUDIO_SOURCE}` plus
`report_stream_metadata`), which do not exist in 2.10 and earlier.

## How it works

```
live source ──1 s PCM──► process_pcm_chunk ─► ring buffer (window + 3 s)
                                                    │
                              every `interval` seconds, in a task
                                                    ▼
                              silence gate ─► last 12 s ─► WAV in memory
                                                    ▼
                              Shazam.recognize(bytes) ─► N agreeing answers
                                                    ▼
                              report_stream_metadata(title, artist, album, art)
```

- `process_pcm_chunk` only copies bytes; the controller drops audio rather than
  waiting for a provider, so anything slow here costs audio.
- Sources rarely send 16-bit PCM — a Sendspin line-in declares **32-bit float** —
  so the window is downconverted to s16 once per recognition. Rejecting it up
  front (the first version did) makes the provider silently do nothing.
- The answer is reported, never persisted: a live source has no analysis row and
  `_finalize` returns `None`.
- When the source reports metadata of its own, Music Assistant refuses the
  report and the recogniser stops for that session.

## Measured against real files (2026-11-28, vault202)

Both files were decoded with ffmpeg to 44.1 kHz / 16-bit / stereo and pushed
through the same ring buffer the provider uses.

| File | Window | Result |
| :-- | :-- | :-- |
| `Nocny Kochanek — Wódeczka` (mp3) at 30 s | 12 s | match, offset 33 s, album + art |
| same, at 120 s | 12 s | match, offset 123 s |
| same, at 200 s | 12 s | match, offset 203 s |
| `White Lies — Death` (mp3) at 60 s | 12 s | match, offset 64 s |
| `Nocny Kochanek — Wódeczka` at 60 s | 6 s | **no match** |
| same, at 60 s | 12 s | match |
| same, asking for 20 s | 12 s (capped) | match |

Operation notes from the same session:

- A request answers in **~1.2–1.6 s**; Shazam throttles bursts and a rapid
  second request was retried for **~53 s** before succeeding, so the provider
  spaces requests (`interval`, default 25 s) instead of firing back to back.
- **12 s is a ceiling, not a preference.** 6 s fails and 15 s and above answer
  nothing at all. The config range enforces this.
- A WAV with streaming placeholder sizes (what `ffmpeg -f wav -` writes) is
  rejected by Shazam's decoder with `SignatureError: unexpected end of file`;
  the frame count must be written up front. `to_wav_bytes` builds it in memory.

### Live radio (same day)

| Stream | Window | Result |
| :-- | :-- | :-- |
| Radio Freccia (IT) | 12 s × 2 | `Young the Giant — Cough Syrup` both times, ~0.3 s |
| Virgin Radio (IT) | 12 s × 2 | `Aerosmith — Amazing` both times, ~0.3 s |
| Antyradio (PL) | 12 s × 4 over 95 s | no match, every time |

Antyradio never matched while two other stations matched instantly, so that is
station-side (processing or content), not a provider defect.


## Configuration

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Recognition interval | 25 s | time between two Shazam requests |
| Audio sent to Shazam | 12 s | signature window, hard maximum 12 |
| Silence gate | −45 dBFS | windows quieter than this are skipped |
| Answers that must agree | 2 | consensus before a track is reported |
| Show the position in the track | off | report `offset + window` as progress |
| Show the source name | on | append the station or line-in to the album line, e.g. `Wasteland, Baby! · Radio Freccia` |

## Development

The recogniser has no Music Assistant imports, so it is testable on its own:

```bash
python -m venv .venv && .venv/bin/pip install shazamio==0.9.0 pytest pytest-asyncio
.venv/bin/python -m pytest tests -q
.venv/bin/python tools/livecheck.py "/path/to/track.mp3" --offsets 30 90
```

The provider tests (`tests/test_provider_ma.py`) need `music_assistant` on the
path and are skipped elsewhere; run them inside the beta container or a server
checkout.

## Installing it in Music Assistant

Community providers are installed from the catalog index; until this one is
listed, run it from a thin image based on the server image:

```dockerfile
FROM ghcr.io/music-assistant/server:beta
RUN /app/venv/bin/pip install shazamio==0.9.0
COPY custom_components/shazam_nowplaying /app/venv/lib/python3.14/site-packages/music_assistant/providers/shazam_nowplaying
```

The live source must allow audio analysis (Sendspin: *Allow audio analysis*,
on by default per device).
