# Side-end events — specification (0.5.0, unreleased)

The side-end reminder already detects when a live input ends. This adds the same fact
to the Home Assistant event bus so an automation can act on it — for example, count
repeats while the stylus sits in the run-out and power off the record player.

The provider **emits** the event. Home Assistant runs the logic and controls the power;
the provider never calls a HA service to power anything off.

## Event

Fixed event type:

```text
shazam_nowplaying_side_end
```

Data:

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

- `source_uri` — the input that ended; the stable identity for HA. It is the source URI,
  not the room and not the record player.
- `label` — human name of the input, for display and logs. It is computed for the event
  independently of *Show the source name* (that setting only controls the card).
- `triggered_at` — ISO 8601 UTC, millisecond precision.
- `repeat_index` — 0-based: the first event of an episode is `0`, the first repeat `1`.
- `side_id` — a UUID4 for one side-end episode; repeats share it.
- `reason` — one of:
  - `gap` — the 30 s quiet timer
  - `gap_long` — a deep gap that means playback stopped
  - `fallback` — the three-miss card fallback
  - `repeat` — a repeat while the input stays quiet

- The event fires **before** the audio reminder, so HA gets the fact even if TTS or the
  chime fails.

No `player_id` is sent. The player is the room consuming the source; the record player
is not a Music Assistant player. HA can read the room from its own media player state if
it needs to.

## Episode state machine

| Provider sees | Meaning | `side_id` | `repeat_index` |
|---|---|---|---|
| `GAP_START`, music back before 30 s | ordinary track gap | unchanged | unchanged |
| side-end trigger, no episode active | first event of a new episode | **new UUID4** | `0` |
| side-end trigger, episode active, no music since last event | same quiet stretch | unchanged | `+1` |
| `GAP_END`, `LEVEL_RISE`, accepted `_report` | music returned | episode closes | next event `0` |
| source switched away, repeat cap, provider unload | episode closes | next event new | next event `0` |

`repeat_index` resets **only** with a new `side_id`. A between-track gap closes an active
episode but does not create a new one; the next side-end trigger does. A missed HA event
still increments the provider's index, so HA must use `>=`, never `==`.

Episode state is in memory. An MA or provider restart loses the current `side_id` and
index; the next event starts at `0`. HA may add a time-window fallback using
`triggered_at`.

**Known limit:** a run-out and a silent intro of a just-flipped side look identical. If a
side starts with more than 30 s of silence, the provider keeps the old episode until music
returns, the source is switched, or the repeat cap is reached. There is no needle or side
sensor to distinguish them.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| Detect the end of a side | off | master trigger for events and audio |
| What to play | Chime and announcement | Off (events only), Chime only, Chime and announcement, Announcement only |
| Announcement text | `End of side` | TTS text |
| Announcement voice | server default | TTS engine picker |
| Quiet before announcing | 30 s | timer from the gap start |
| Chime URL | public CC0 chime | HTTP clip for chime modes |
| Fire a Home Assistant event | off | emit `shazam_nowplaying_side_end`; shown always, `read_only` while the HA plugin is unavailable |
| Repeat while nothing is playing | off | repeat audio and/or events |
| Repeat every | 60 s | |
| Maximum repeats | 10 | 0 = until music returns or the input is switched away |

Event-only mode (audio **Off**, event switch on) never stops or re-selects the source.
Audio modes keep the existing stop-and-reselect behaviour.

The event switch is always visible. When the `hass` plugin is unavailable or not
connected it is `read_only` (disabled), with an alert that the plugin must be enabled and
its token must be an administrator token. The admin-token requirement is always in the
description, not only in the disabled alert.

The CLAP section carries a Smart Fades-style resource note: about 590 MB of weights,
~1 GB of RAM, off for turntables by default, auto-disabled below 1200 MB.

## Firing

The provider calls Home Assistant's `fire_event` through the `hass` plugin:

```python
hass = self.mass.get_provider("hass")
await hass.hass.send_command(
    "fire_event",
    event_type="shazam_nowplaying_side_end",
    event_data=event_data,
)
```

`fire_event` requires an admin token for the MA integration. A failure (no plugin, not
connected, non-admin token, websocket error) is logged; there is **no implicit audio
fallback**. Event delivery is best effort.

## HA automation example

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

`repeat_index >= 3` is the 4th event of the same `side_id`. At the 60 s repeat interval
that is about three minutes into a stuck run-out. Three legitimate 7" sides in five
minutes have different `side_id`s and do not trigger it.

## Release

Part of **0.5.0**, unreleased. No tag and no catalog release until the operator says so.
