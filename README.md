# Shazam Now Playing — a Music Assistant provider

Identifies what a **live input** (turntable, tape deck, line-in) or a **radio station**
plays, with [Shazam](https://github.com/shazamio/ShazamIO), and reports it as the
now-playing metadata of the player. It never touches playback, never writes to the
library and stores nothing.

> [!WARNING]
> **This provider is not light.** Recognition alone costs one Shazam request every 25 seconds
> and a few megabytes. **Speech detection** — on by default for radio and casts — downloads the
> CLAP model (**about 590 MB of weights**) and keeps **about 1 GB of RAM** resident while it is
> loaded; three concurrent streams measured about 1.1 GB. Those figures come from an **i5-7500T**;
> a Raspberry Pi or a small NAS has far less headroom. Music Assistant disables the feature on its own below
> 1200 MB of available memory, and it can be turned off by hand: set **Detect speech with CLAP**
> to *Off* to keep recognition only.

> [!IMPORTANT]
> **Unofficial API — use at your own risk.** The provider recognises audio with
> [shazamio](https://github.com/shazamio/ShazamIO), which talks to **Shazam's private,
> reverse-engineered API**. Using it this way is contrary to Shazam's terms of service. Shazam
> may throttle, block, or break it at any time without notice, and there is no account, key or
> support path to appeal to. Keep the request interval at 20 seconds or more. If those terms are
> not acceptable, use a provider built on a licensed service instead — see [Alternatives](#alternatives).

## Requirements

| Requirement | Why |
| :-- | :-- |
| **Music Assistant 2.11 or newer** | the provider uses the audio-analysis live-source hooks (`media_types`, `report_stream_metadata`), which do not exist in 2.10 and earlier |
| **aiosendspin 11** — *only when you analyse a Sendspin line-in*, and **not a requirement of this provider** | if you listen to a turntable that reaches Music Assistant as a Sendspin source, the server must be able to start that source. 2.11 betas (`2.11.0b11`) ship aiosendspin 10 and cannot: the client logs `Ignoring source start: the client is unavailable or without playback`, so no audio arrives and there is nothing to recognise. That is a Music Assistant/Sendspin matter — radio works on any 2.11, and the provider never checks the version |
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

The settings screen groups them: **General**, then **Turntable and live inputs**, then
**Announcements**, then **Radio**, then **Diagnostics**. Anything marked *advanced* only
needs touching when a source misbehaves; the reasoning behind each number is in
[docs/signal-and-settings.md](docs/signal-and-settings.md).

### General

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Detect speech with CLAP *(RAM heavy, check documentation)* | radio and casts | speech clears the card and pauses requests during adverts and links; costs about 1 GB of memory while loaded |
| Show the source name | on | append the station or input to the album line; also what the fallback shows |
| Show the position in the track | off | report the matched offset as progress |
| Check interval | 25 s | time between requests once a track is settled |
| Quick check interval | 12 s | time between requests while an answer is unsettled |
| Answers that must agree | 1 | identical answers in a row before a track is reported |
| Window | 12 s | signature window; 12 is the maximum Shazam accepts |
| Silence gate | −45 dBFS | quieter windows are not sent at all |
| Position after which checks slow down *(advanced)* | 45 s | a confirmed track past this offset may use the quiet interval |

**CLAP is powerful but resource-intensive**: it downloads `laion/clap-htsat-fused`
(about 590 MB of weights) from Hugging Face and holds about 1 GB of RAM while loaded. It is
off for turntables by default, disabled automatically below 1200 MB of available memory, and
can be turned off on a small host. Recognition itself costs no model download.

### Turntable and live inputs

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Show the input name when nothing matches | on | a run-out or an idle input clears the card after three misses |
| Drop that counts as a gap | 10 dB | how far below the programme the level must fall; a vinyl groove measured 10–14 dB |
| Drop that means playback stopped *(advanced)* | 15 dB | deeper than a track-to-track groove; a run-out measured 18 dB |
| Gap before the card falls back *(advanced)* | 8 s | a quiet run this long means the record stopped |
| Recognise again quickly after a gap | on | wake on the gap instead of waiting out the interval |
| Offset that counts as a track start *(advanced)* | 30 s | after a gap, a match this near the beginning is reported after one answer |
| Quiet interval while mid-track *(advanced)* | 90 s | how rarely the middle of a known track is checked |
| Arm for the end of the track at *(advanced)* | 80 % | from here checks return to the quick interval |
| Arm position when the length is unknown *(advanced)* | 180 s | the same for a record the library does not know |
| Stop waiting this long before the track ends *(advanced)* | 15 s | the quiet wait never runs past this point |
| Wait this long while nothing is playing *(advanced)* | 300 s | after the card falls back, until the level rises again |

### Announcements

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Detect the end of a side | off | trigger the reminder and/or the HA event when a live side ends |
| What to play | Chime and announcement | `Off (events only)`, `Chime only`, `Chime and announcement`, or `Announcement only` |
| Announcement text | `End of side` | words spoken by the TTS engine; use the language of the chosen voice |
| Announcement voice | server default | any TTS engine Music Assistant knows |
| Quiet before announcing | 30 s | timed from the gap start, not from the deep-gap threshold |
| Chime URL | public CC0 chime | HTTP clip for `Chime only` and the pre-announce chime; see below |
| Fire a Home Assistant event | off | emit `shazam_nowplaying_side_end` for an automation; independent of the audio mode |
| Repeat while nothing is playing | off | keep reminding while the input is selected and quiet |
| Repeat every | 60 s | seconds between reminders |
| Maximum repeats *(advanced)* | 10 | 0 repeats until music returns or the input is switched away |

The reminder goes through Music Assistant's announcement system, so it briefly stops the
input for the clip and then re-selects it. It is timed from the **gap start** (30 s by
default), not from the deep-gap test: a run-out can sit only 11 dB below the music and never
reach the 15 dB deep-gap threshold, while the side is still over. `GAP_LONG` and the
three-miss fallback also trigger it, whichever comes first.

**Chime URL** must be an HTTP address ending in `.mp3`, `.wav`, `.flac`, `.ogg`, `.m4a` or
`.aac`. Music Assistant's built-in chime is a local file and cannot be used for `Chime only`.
The default is the public-domain two-tone chime in `shazam_nowplaying/chime.mp3`, released
under CC0 and pinned to the commit that published it, so the clip cannot change without a
new commit. To host your own on Home Assistant, put the file in `/config/www/` and use
`http://<home-assistant>:8123/local/<file>.mp3`; it must be reachable by Music Assistant and
by the player. Leave the field empty to use Music Assistant's own chime for
`Chime and announcement`; `Chime only` then has nothing to play.

**Fire a Home Assistant event** is independent of the audio mode. With audio **Off** it is
the whole feature: no chime, no speech and no source interruption. The event type is fixed:

```text
shazam_nowplaying_side_end
```

and the data is:

```json
{
  "source_uri": "sendspin://audio_source/U1tqdV9xgRmCY5Spgyzek1ZkjKlwA9pF-uOOHuZZBkQ",
  "label": "Line-in (Turntable Pi)",
  "triggered_at": "2026-12-03T09:31:23.860Z",
  "repeat_index": 0,
  "side_id": "b0f5e2a1-7c4d-4a8e-9f13-2a6d8c1e5b70",
  "reason": "gap"
}
```

`source_uri` is the input identity; `label` is display text and is still filled when
*Show the source name* is off; `side_id` is a UUID4 per side-end episode; `repeat_index` is
0-based and resets only with a new `side_id`; `reason` is `gap`, `gap_long`, `fallback` or
`repeat`. The event fires **before** the audio clip. An HA automation can power off the
record player after the run-out repeats:

```yaml
alias: Power off the record player after the run-out repeats
trigger:
  - platform: event
    event_type: shazam_nowplaying_side_end
condition:
  - condition: template
    value_template: >
      {{ trigger.event.data.source_uri ==
         'sendspin://audio_source/U1tqdV9xgRmCY5Spgyzek1ZkjKlwA9pF-uOOHuZZBkQ' }}
  - condition: template
    value_template: "{{ trigger.event.data.repeat_index >= 3 }}"
action:
  - service: switch.turn_off
    target:
      entity_id: switch.record_player_plug
mode: single
```

`repeat_index >= 3` is the 4th event for the same `side_id`, about three minutes into a
stuck run-out at the 60 s interval. The `hass` plugin must be enabled and connected and its
token must be an **admin** token; the switch is shown disabled while HA is unavailable, and the
token requirement is always visible in an alert under the switch. An event that cannot fire is
logged, with no implicit audio fallback. The full contract and the silent-intro limitation are in
[docs/side-end-events-spec.md](docs/side-end-events-spec.md).

**Repeating** is for a side that keeps spinning in the run-out. After the first reminder the
provider repeats it while the player still has the input selected and nothing has been
recognised; a new track or `Level rise` stops it, as does switching the player away. Music
Assistant stops a silent Sendspin input after 60 seconds, so the audio path re-selects the
input after each clip; a 60 s repeat keeps it alive. Event-only repeats never touch the
source. A manual stop to idle is indistinguishable from that automatic stop, so the audio
path re-selects in that case too.

### Radio

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Also recognise radio stations | on | stations that send their own metadata are left alone — see the note below |
| Drop that counts as a gap on radio *(advanced)* | 15 dB | a station's own dynamics reach 10 dB, so this is higher than the vinyl value |
| Fall back when a station matches nothing | on | adverts and talk breaks clear the song and show the station |
| Unmatched answers before falling back *(advanced)* | 1 | how many misses in a row it takes |
| Seconds of speech before the card clears *(advanced)* | 6 s | a vocal is shorter than this; a real break is longer |

**A station that sends any title is never overridden**, even a title that never changes and is
just the station name. That is Music Assistant's rule, not a setting here: it refuses an
analysis report whenever the stream has metadata of its own, so such a station is not analysed
at all. See [docs/signal-and-settings.md](docs/signal-and-settings.md#7-stage-6--reporting-and-falling-back).

### Diagnostics

| Option | Default | Meaning |
| :-- | :-- | :-- |
| Dump one window per session *(advanced)* | off | writes 12 s of what Shazam hears under `<storage>/shazam_nowplaying/debug` |

## Testing it yourself

`tools/replay.py` replays a recording through the same window, detector and Shazam call the
provider uses, so a change can be judged without going on air:

```sh
# detection only, no network
tools/replay.py recording.mp3 --labels labels.jsonl

# recognition as well, one request per minute of audio, paced
tools/replay.py recording.aac --shazam --hop 60 --sleep 6
```

It prints a timeline of gaps, rises, recognitions and misses, and a summary with the request
count, latency percentiles and accuracy against the labels. `tools/icy-capture.py` records a
station together with the titles it announces, which is where the labels come from.

## How it works

A short version follows. For the long one — every stage of the audio path, what each setting
decides, and which setting wins when two disagree — read
**[docs/signal-and-settings.md](docs/signal-and-settings.md)**.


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
  roughly **1 GB** while it runs. The weights — `laion/clap-htsat-fused`, **Apache-2.0**,
  about **590 MB** as `model.safetensors` — are downloaded from Hugging Face on first use, at a
  **pinned revision**, and loaded with `use_safetensors=True`, so nothing is unpickled. No audio
  is sent there; only the weights come in.
- `torch` and `transformers` are the **server's own** (Music Assistant ships them for Sonic
  Analysis), not requirements of this provider: adding them would make every user install
  ~900 MB for a feature they may never enable. A server without them logs that and leaves the
  session on recognition only.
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
Since 0.4.0 such a station is not analysed at all: Music Assistant attaches the station's
metadata just after the session starts, so the provider recognises one window, learns the
report will be refused, and stops rather than spending CPU on an answer nobody can see.

### How often it asks

The cadence is the setting most worth understanding, because it decides both how quickly a
change appears and how much of Shazam's request budget the provider spends. In order, the
first rule that applies wins:

| Situation | Waits |
| :-- | :-- |
| nothing matched and the card is cleared | **300 s** — a finished record has nothing to recognise |
| nothing matched otherwise | quick, then the normal interval |
| a different track, or an unsettled answer | **12 s** |
| an identified track, still before its end | **90 s** |
| the same track, past 80 % of its length | **12 s** again |

The last two need a track length, which comes from the Music Assistant library. A record the
library does not know is armed 180 s in instead, and the wait is always clamped so it cannot
run past either the arm point or the expected end of the track — a 90 s wait scheduled seven
seconds before the last fifth was a real bug that left a new song unnamed for a minute and a
half.

**A change is still not a vote.** An answer that names a different track and matched within
its first 30 s is reported at once; with *Answers that must agree* at its default of one, any
fresh identification is. Raise it to two for a second opinion.

**The quick cadence has a floor.** Shazam retries what it considers too soon, answering after
26 to 52 s, which is why 12 s is the default rather than 6: below that a quick check can be
slower than the normal interval. Unpaced replays reproduce it — one request took 103 s.

On a station that plays a five second jingle and one sentence between songs there is nothing
to detect, so the first window containing only the new song appears 12 s after the change and
the next poll meets it.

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

## Alternatives

Two other providers in the community catalog name what plays on a live input, if this one's
approach does not suit you:

- **Audio Recognizer** ([ChrisMisker/music-assistant-audd-local-recognizer](https://github.com/ChrisMisker/music-assistant-audd-local-recognizer)) — AudD plus local fingerprints.
- **Song Recognition** ([raine-works/ma-song-recognition](https://github.com/raine-works/ma-song-recognition)) — Shazam or ACRCloud, so a licensed backend is an option.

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

`shazam_nowplaying/chime.mp3` is a two-tone sine chime generated for this project and
released under CC0-1.0; see [shazam_nowplaying/chime.LICENSE](shazam_nowplaying/chime.LICENSE).
