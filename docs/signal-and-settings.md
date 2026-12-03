# How the audio is processed, and how the settings fit together

This is the long answer to "what is this provider actually doing with my record player, and why
are there thirty settings". It follows one second of audio from the capture device to the card
on the player, names the numbers that decide what happens, and then shows how the settings
interact — including which one wins when two disagree.

Read it top to bottom once; afterwards the tables in *Settings in detail* are enough.

---

## 1. The path an audio sample takes

```
 turntable ──USB──▶ Sendspin source ──▶ Music Assistant ──▶ this provider
   (ADC)              (network)          audio analysis      │
                                                             ├─▶ ring buffer ──▶ 12 s window
                                                             │        │
                                                             │        ├─▶ frame detector (250 ms)
                                                             │        │      gaps, run-out, rises
                                                             │        │
                                                             │        └─▶ Shazam (one request)
                                                             │               │
                                                             └───────────────┴─▶ card on the player
```

Two clocks run through all of this and it is worth naming them early, because most confusing
behaviour is one being mistaken for the other:

- **audio time** — where we are in the *recording*: frames, seconds of programme, positions
  inside a track. The detector works entirely in audio time.
- **wall time** — how long since the last request. The polling cadence works entirely in wall
  time.

A gap is an event in audio time. A request interval is a wait in wall time. The provider keeps
them apart, and the settings that control one never directly control the other — except through
the two bridges described in §6.

---

## 2. Stage 1 — getting the audio

Music Assistant hands the provider a stream of PCM for a live source (or a radio station). What
matters at this stage:

| Fact | Consequence |
|---|---|
| A Sendspin source declares **32-bit float** (`PCM_F32LE`, 48 kHz, 2 ch) | the bytes must be interpreted as float, not as 32-bit integer. Reading them as integer pins the measured level near −6 dBFS and sends garbage to Shazam — this was a real bug in 0.3.3 and earlier |
| Radio usually arrives as 16-bit integer | both are supported; the format is detected per session |
| The provider never touches playback | it only reads the analysis feed |

**Settings touched here:** none. The format is discovered, not configured.

---

## 3. Stage 2 — the window and the ring

Everything Shazam sees comes from a rolling buffer:

- **`window`** (default **12 s**, range 6–12) — how much audio one request carries. Shazam's
  matcher was built for a ~10 s segment; shorter windows start failing, longer ones add nothing.
  12 s is the ceiling because it is also the safe upper bound of the recogniser's signature
  length.
- The ring holds `window + a little slack`, in the source's native format.
- **`silence_dbfs`** (default **−45 dBFS**) — below this a window is not even sent to Shazam.
  It is a *request-saving* gate, not a gap detector: a record that ended sits near −41 dBFS with
  crackle, so this gate deliberately does not stop the run-out from being examined.

**Relationship:** `window` is the unit of everything downstream. The frame detector runs on the
same audio but independently, in 250 ms frames, so a gap can be recognised before a full window
of post-gap audio exists.

---

## 4. Stage 3 — the frame detector

This is the part that decides "the music stopped", "a new track began", and "this record is
over". It never talks to the network.

### 4.1 Frames and the reference

```
every 250 ms frame:   level = RMS of that frame, in dBFS
reference            = median level of the last 10 s of frames
```

The median (not the mean) makes the reference robust: one crackle cannot move it much, and a
sustained change does move it within a few seconds.

### 4.2 A gap opens

A frame more than `gap_drop_db` below the reference, held for `min_gap_seconds` (a constant,
0.6 s), opens a gap:

```
level < reference − gap_drop_db     for 0.6 s  ──▶  GAP_START
```

- **`gap_drop_db`** (default **15**, range 6–40; this deck runs **10**) and
  **`radio_gap_drop_db`** (default **15**). This is the single most pressings-dependent number:
  the groove between two tracks on a real recording measured **10–14 dB** down, while rips often
  show 22–27 dB. Too high and boundaries are missed; too low and quiet passages split tracks.
  The two values are separate on purpose — a station's own dynamics swing 10 dB in ordinary
  music and in the pauses of a spoken station ID, so five minutes of Radio 357 produced six
  one-second gaps at 10 dB, three at 15 and one at 20.
- A fade is treated differently from a cliff: a gentle drop has to persist 2 s before it opens a
  gap, so a song that merely gets quieter does not end.

### 4.3 A gap closes

```
level > (median of the gap's own frames) + 6 dB   for 0.5 s  ──▶  GAP_END
```

The threshold is measured against *the silence*, not the programme, so a needle dropped into a
quieter track still ends the gap. The 0.5 s hold exists because **a run-out groove crackles**:
closing on a single loud frame restarts the long-gap timer, and the end of the side is then never
announced. This was measured: five gaps on one side, none surviving.

### 4.4 The gap becomes "playback stopped"

Two independent conditions, both required:

```
the gap has been open for gap_reset_seconds   AND
the gap's median level is deep_gap_db below the programme that preceded it
                                                       ──▶  GAP_LONG
```

- **`gap_reset_seconds`** (default **8 s**) — how long a gap must last to mean the track is over.
  Longer than a normal track-to-track groove (1–3 s), so a boundary is not mistaken for the end.
- **`deep_gap_db`** (default **15 dB**, range 8–40) — how far down it must sit. This one was
  measured: a run-out groove sat **18 dB** below the music, and the old fixed 22 dB never
  triggered, so the card only cleared via the slow miss path.

`GAP_LONG` clears the card to the source name immediately (§7).

### 4.5 A rise, without any gap

Some boundaries leave no detachable gap at all — a segued track, a DJ mix, a pressing with
surface noise bridging the tracks. For those:

```
level > reference + 10 dB   AND   level > −35 dBFS   for 1 s   ──▶  LEVEL_RISE
```

- **10 dB** clears normal musical dynamics (which swing ±6 dB around the median).
- **−35 dBFS** is an absolute floor: pops in a silent groove are tens of dB above a −55 dBFS
  median and would otherwise fire constantly. This was measured too: the first version fired
  **35 times in 7 minutes** on a run-out, defeating the quiet interval and getting the provider
  throttled.
- The 10 s cooldown is the backstop.

`LEVEL_RISE` does not clear the card. It **wakes the polling loop**, which then asks Shazam
immediately instead of waiting out its interval.

### 4.6 How these four events are used

| Event | What the provider does |
|---|---|
| `GAP_START` | cancels any in-flight request (its answer would describe pre-gap audio), wakes the loop, marks the next answer as a "fast re-lock" candidate |
| `GAP_LONG` | clears the card to the source name immediately |
| `GAP_END` | makes the loop wait until a full window of post-gap audio exists, then ask once |
| `LEVEL_RISE` | clears the idle flag and wakes the loop |

**CLAP is powerful but resource-intensive**: it downloads `laion/clap-htsat-fused`
(about 590 MB of weights) from Hugging Face and holds about 1 GB of RAM while loaded. It is
off for turntables by default, disabled automatically below 1200 MB of available memory, and
can be turned off on a small host. Recognition itself costs no model download.

---

## 5. Stage 4 — the request itself

One request carries one window. The relevant settings:

- **`consensus`** (default **1**, range 1–5) — how many *agreeing* answers are needed before the
  card changes. At 1 a single answer is believed, which is fast and lets one bad match through;
  at 2 a wrong answer is outvoted but a change takes ~an interval longer.
- Answers about a different recording, matched within `fast_relock_max_offset`, are treated as
  **changes, not votes**, and are reported at once (§7). That is what keeps a segued station
  from waiting for consensus.
- Shazam throttles bursts: 12 s spacing is the measured floor, and a burst can be retried for
  ~50 s. Every interval below is bounded by that.

**Relationship:** `consensus` only applies to *reporting*. The detector runs regardless, and
`GAP_LONG` bypasses consensus entirely — a record that ended does not need two votes.

---

## 6. Stage 5 — when to ask next

This is where most settings meet. The loop evaluates a fixed order and **the first rule that
applies wins**:

```
1. nothing matched, and we are idle          → idle_interval          (default 300 s)
2. nothing matched                            → misses < talk_after_misses ? quick : interval
3. no track on the card, or a different one   → quick                  (a fast re-lock candidate)
4. fewer agreeing answers than `consensus`    → quick
5. match offset unknown, or < settled_offset  → quick
6. track length known:
      position >= length × arm_percent        → quick
      otherwise                               → min( quiet, arm_at − position,
                                                        (length − end_margin) − position )
7. length unknown, arm_offset set:
      position >= arm_offset                  → quick
      otherwise                               → min( quiet, arm_offset − position )
8. otherwise                                  → interval               (default 25 s)
```

where

```
quick  = min(fast_interval, interval)         default 12 s
quiet  = max(interval, quiet_interval)        default 90 s
```

The important consequences of that ordering:

- **A tracked track needs an offset.** Rules 6 and 7 only apply once a match carried an offset
  past `settled_offset`; until then the provider stays on `quick`, which is why the first minute
  of a record is the most request-hungry.
- **`quiet_interval` is a maximum, not a promise.** Rules 6 and 7 take the *minimum* of the quiet
  wait and the remaining time to the arm point or to the expected end. Without that clamp a 90 s
  wait could be scheduled 7 s before the last fifth — measured, and it cost 91 s of stale card.
- **The arm point is the deal.** `arm_percent` (default **80 %**) of the track length, or
  `arm_offset_seconds` (default **180 s**) when the library does not know the recording, is where
  the provider starts listening closely again. Before it, a song's middle cannot change.
- **`end_margin_seconds`** (default **15 s**) is insurance: the wait never runs past
  `length − end_margin`, so a badly overestimated length still gets a look in before the
  theoretical end.
- **`idle_interval`** is the exit. Once the card has fallen back because nothing matched, the
  provider stops asking every interval — there is nothing to recognise. `LEVEL_RISE` is what
  brings it back, and it does so within seconds of the needle landing.

### 6.1 Where the length comes from

`arm_percent` needs a track length, which comes from a Music Assistant library search on the
recognised title and artist:

- Several catalogue entries may match — an edit, the album cut, a long version. The provider
  keeps them all and picks the **shortest one that still contains the current offset**, because
  the offset cannot sit past the end of the recording that is playing. That is what stops a
  9-minute track from being timed as its 3-minute single.
- A record that is **not in the library at all** gets no length; the provider falls back to
  `arm_offset_seconds`.

### 6.2 Catalogue variants

Shazam alternates between entries such as "Move on Up" and "Move on Up (Extended Version)" for
the same audio. Titles are compared with version suffixes (parenthetical or dash-suffixed)
stripped, so that alternation neither restarts the position nor re-reports the card.

---

## 7. Stage 6 — reporting and falling back

- **`source_label`** — appends the station or input to the album line, because Music Assistant
  has nowhere else to put it.
- **`show_position`** — reports the offset as playback position.
- **`radio`**, **`radio_talk_fallback`**, **`radio_talk_after_misses`** — a station that matches
  nothing is in an advert or a talk break, so the card returns to the station name after
  `radio_talk_after_misses` misses (default 1).
- **`live_no_match_fallback`** — the same for a live input after **3** consecutive misses
  (constant `LIVE_MISSES`). This is what catches a record that ended when the groove level never
  dropped enough; it is the slow path (~85 s at a 25 s interval), which is why `GAP_LONG` exists.
- **A station that sends any title is never overridden, and no setting changes that.**
  Music Assistant refuses an analysis report whenever the stream has metadata of its own —
  `controllers/streams/audio_analysis.py`, `_has_own_metadata()`: any buffer whose
  `streamdetails.stream_metadata` is not `None`, cached for the session. The *content* does not
  matter: a station that repeats its own name disqualifies itself exactly like one that sends
  real titles. The provider logs `Stopped recognising …: Music Assistant keeps a station's own
  titles` when it happens. Radio ZAK is the worked example — its music is recognised reliably
  against a recording, but the station sends a static `StreamTitle`, so the answer is thrown
  away upstream of this provider.
- **`speech_detection`** — off / radio and casts (default) / every live input. CLAP classifies a
  2 s window; speech clears the card and pauses requests, music resumes them. It costs ~900 MB
  and about 10 % of one core per stream while loaded, and it is built **lazily**: the gate
  appears only after the first report Music Assistant accepts, so a station that will be
  refused never pays for the model.
- **`speech_enter_seconds`** (default **6 s**, range 3–20) — how long a speech verdict must hold
  before the card drops to the station name. Measured on Radio Freccia: 96 speech runs in an
  hour, half of them four seconds or shorter, against a three-second threshold — which is what
  made the card flap twice a song. A live input always uses 8 s.

---

## 8. The settings, and what each one touches

| Setting | Default | Decides | Interacts with |
|---|---|---|---|
| `window` | 12 s | how much audio one request carries | `silence_dbfs`, `interval` |
| `silence_dbfs` | −45 | whether a window is sent at all | `window`, throttling |
| `gap_drop_db` | 15 (10 on this deck) | how quiet opens a gap on a live input | `deep_gap_db`, `gap_reset_seconds` |
| `radio_gap_drop_db` | 15 | the same for a radio station | `GAP_START` on radio |
| `gap_reset_seconds` | 8 | how long a gap means "track over" | `deep_gap_db` (both required) |
| `deep_gap_db` | 15 | how deep a gap means "playback stopped" | `gap_reset_seconds`, `GAP_LONG` |
| `fast_relock` / `fast_relock_max_offset` | on / 30 s | one answer is enough just after a gap | `consensus` |
| `interval` | 25 s | the plain cadence | everything in §6 |
| `fast_interval` | 12 s | "quick" cadence | `settled_offset` |
| `settled_offset` | 45 s | offset after which quiet polling may apply | `arm_percent` |
| `quiet_interval` | 90 s | how rarely the middle of a track is checked | `arm_percent`, `arm_offset_seconds`, `end_margin_seconds` |
| `arm_percent` | 80 % | when close listening resumes (length known) | `quiet_interval`, `end_margin_seconds` |
| `arm_offset_seconds` | 180 s | the same when the length is unknown | `quiet_interval` |
| `end_margin_seconds` | 15 s | never sleep past the expected end | `quiet_interval`, `arm_percent` |
| `idle_interval` | 300 s | what happens after the card is cleared | `LEVEL_RISE` (wakes it) |
| `consensus` | 1 | votes needed to change the card | `fast_relock`, `radio_talk_after_misses` |
| `live_no_match_fallback` | on | clearing the card after 3 misses | `idle_interval` |
| `speech_detection` | radio + casts | pauses requests during speech | host memory, `interval` |
| `speech_enter_seconds` | 6 s | how long speech must hold to clear the card | `speech_detection` |
| `radio_talk_after_misses` | 1 | misses before a station falls back | `live_no_match_fallback` |
| `announce_side_end` | off | play a reminder when a live side ends | `announce_after_seconds` |
| `announce_mode` | chime + announcement | what the reminder contains | `announce_text`, `announce_chime_url` |
| `announce_text` | End of side | the words spoken by TTS | `announce_tts_engine` |
| `announce_tts_engine` | server default | which voice speaks the text | `announce_text` |
| `announce_after_seconds` | 30 s | how long a gap must stay open | `GAP_START`, not `deep_gap_db` |
| `announce_chime_url` | public CC0 chime | the HTTP clip for chime-only and the pre-chime | `announce_mode` |
| `announce_ha_event` | off | fire `shazam_nowplaying_side_end` on the HA event bus | `hass` plugin, admin token |
| `announce_repeat` | off | repeat while the input stays quiet | `announce_repeat_seconds` |
| `announce_repeat_seconds` | 60 s | seconds between reminders | `announce_repeat` |
| `announce_repeat_max` | 10 | how many repeats, 0 = until music | `announce_repeat` |

### 8.1 Rules of thumb for the relationships

- **`gap_drop_db` < `deep_gap_db`.** Otherwise every gap would also be "the end of playback".
- **`deep_gap_db` and `gap_reset_seconds` are ANDed.** A shallow gap can be long, or a deep gap
  short, and neither clears the card alone.
- **`arm_percent` is a maximum wait allocator.** Raising it makes the quiet phase longer (fewer
  requests) but concentrates the end-of-track checking into a shorter window.
- **`quiet_interval` cannot exceed the remaining track time** — the clamp in §6 makes the
  setting a ceiling rather than a schedule.
- **`idle_interval` only applies after a fallback.** It is not a general "poll slowly" knob.
- **The reminder is timed from the gap, not from `deep_gap_db`.** A shallow run-out can be 11 dB
  down and never satisfy the 15 dB deep-gap test; the side is still over. `announce_after_seconds`
  is the maximum wait, and `GAP_LONG` or the three-miss fallback can fire it sooner.

### 8.2 The side-end reminder

A live input has a clear end: the music stops, the stylus sits in the run-out, and nothing
matches. The reminder is an optional announcement played through Music Assistant's own
announcement system on the player that is using the input.

**Trigger.** `GAP_START` starts a timer of `announce_after_seconds` (30 s by default). If the
gap is still open and no music was reported, the reminder plays. `GAP_LONG` (deep gap) and the
three-miss fallback also trigger it, whichever comes first. `GAP_END`, `LEVEL_RISE` and any
recognised track cancel a pending timer. This is deliberately independent of `deep_gap_db`: the
Chef side measured on 2026-12-02 had a run-out only **11 dB** below the music, so `GAP_LONG`
never fired and the card took 96 s to clear on misses. The timer would have reminded at 30 s.

**Playback.** The clip is a Music Assistant announcement, so it briefly stops the input, plays,
and then restores what was playing. In practice the restore can leave the input unselected when
the card had already fallen back; the provider checks and re-selects it, because the next side
would otherwise never reach the recogniser.

**Modes.** `chime` plays an HTTP chime clip. `chime_text` plays that chime as the pre-announce
chime and then the spoken text. `text` speaks without a chime. Music Assistant's built-in chime
is a local file and the announcement API only accepts HTTP for the clip, so chime-only needs a
URL. The provider publishes a CC0 two-tone chime for the default; a Home Assistant file under
`/config/www/` served at `http://<ha>:8123/local/…` works too.

**Home Assistant event.** The provider can emit the side-end fact itself, independent of
the audio mode. The event type is fixed at `shazam_nowplaying_side_end`; the data is:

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

- `source_uri` is the input identity. `label` is display text and is still filled when *Show
  the source name* is off. No `player_id` is sent: the player is the room, not the record player.
- `side_id` is a UUID4 per episode; `repeat_index` is 0-based and resets only with a new
  `side_id`; `reason` is `gap`, `gap_long`, `fallback` or `repeat`.
- The event fires **before** the audio clip. Event-only (audio **Off**) never stops or
  re-selects the source.
- `fire_event` requires an **admin** token for the MA integration. The switch is shown
  `read_only` with an alert when the `hass` plugin is unavailable or not connected; an event that
  cannot fire is logged, with no implicit audio fallback.

The episode closes on `GAP_END`, `LEVEL_RISE` or an accepted `_report`; the next side end starts
a new `side_id` at index 0. A missed HA event still increments the provider's index, so HA must
use `>=`, never `==`. The full contract and the silent-intro limit are in
[docs/side-end-events-spec.md](side-end-events-spec.md).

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

**Repeat.** When enabled, a provider-level loop repeats the reminder every
`announce_repeat_seconds` while the player still has the input selected and no track has been
recognised. It is keyed by the source URI, not by the analysis session, because every
announcement stops and recreates the session. A new recognition or `LEVEL_RISE` stops it, as
does switching the player to another source. Music Assistant stops a silent Sendspin input after
60 seconds, so the loop re-selects the input after each clip; a 60 s interval keeps it alive.
A manual stop to idle looks the same as that automatic stop, so the loop re-selects then too.

---

## 9. Worked examples from real sessions

**A boundary with a deep groove** (music −19.6 dBFS, run-out −41 dBFS):

```
gap_drop_db 10 → gap opens (22 dB below the reference)
gap held 8 s, median 18 dB down
deep_gap_db 15 → satisfied
→ GAP_LONG, card back to "Line-in (Turntable Pi)" about 8 s after the side ended
```

Before the hysteresis fix the same side produced five gaps and zero `GAP_LONG`, and the card
cleared 85 s later through the miss path.

**A shallow boundary that produced no gap**:

```
reference −24 dBFS, programme continues at −25 → −28 → −31 dBFS
no gap (never 10 dB down), but the new track starts 12 dB above the median
→ LEVEL_RISE, the loop wakes, the ask lands within a second
```

**The overshoot that started all this**:

```
position 159 s of 208 s, arm at 166 s, quiet_interval 90 s
old: next in 90 s  → the new song stayed unnamed for 91 s
new: min(90, 7, 34) = 7 s
```

---

## 10. Tuning recipes

**Vinyl on a deck with surface noise** (the setup these numbers come from)

```
gap_drop_db            10
deep_gap_db            15
gap_reset_seconds       8
quiet_interval         90
arm_percent            80
arm_offset_seconds    180
idle_interval         300
consensus               1–2
speech_detection      off for the live input
```

**A quiet, heavily compressed pressing.** Raise `gap_drop_db` toward 14 only if boundaries are
being invented in quiet passages; lower `deep_gap_db` toward 12 if the run-out is still not
cleared.

**Radio.** Leave the gap settings alone; the talk fallback (`radio_talk_fallback`,
`radio_talk_after_misses`) does the work, and CLAP can be enabled where memory allows.

**A small host.** Turn `speech_detection` off, raise `interval` to 30 s and `quiet_interval` to
120 s. The provider refuses to load CLAP below ~1.2 GB of free memory on its own.

---

## 11. Known limits

- **A track not in the library** gets no length, so only `arm_offset_seconds` applies and the
  quiet phase is guesswork.
- **Side-end events cannot see a physical side change.** A run-out and a silent intro of a
  just-flipped side look identical; the episode continues until music, a source switch or the
  repeat cap. An MA/provider restart loses the current `side_id` and index; HA can fall back to
  a time window over `triggered_at`.
- **Catalogue lengths can be shorter than the vinyl track**, which makes `arm_percent` fire early
  and leaves the provider polling quickly for most of a long album side.
- **A recognition that never happens** (an unknown record) cannot arm anything: rules 6 and 7
  need an offset, so the provider stays on `interval`.
- **The provider does not require aiosendspin 11; a Sendspin *source* does.** This provider needs
  Music Assistant 2.11 and nothing else. If the turntable reaches Music Assistant as a Sendspin
  line-in, that path needs aiosendspin 11 on the server (2.11 betas ship 10 and cannot start a
  source). Radio needs neither, and nothing here checks the version.
- **The source has one capture owner.** Anything else reading the ADC — a second `arecord`, a
  detector — competes with the player and is not supported.
- **Shazam is an unofficial API.** Throttling, blocks and breakage are expected risks, not
  exceptions.
- **The reminder interrupts the input.** Music Assistant's announcement path stops the player
  for the clip and hands it back afterwards; the provider re-selects the input when needed.
  Every repeat does this again, so a one-minute repeat is deliberately intrusive.
- **Chime-only needs an HTTP chime URL.** Music Assistant's built-in chime is a local file and
  the announcement API does not accept it as the clip.

---

*Settings that are only useful when diagnosing something (`dump_window`, `log_level`) are left
out of the tables above; they change no decision.*
