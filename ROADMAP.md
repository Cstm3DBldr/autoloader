# Roadmap

What is planned and not built yet. Nothing here works today; the
[docs](docs/) describe what does. Items are roughly in the order they are
likely to be built.

## Running without the extruder or toolhead sensor

**Today:** both are required. The code can load and unload without either:
a load pushes a measured distance into the extruder's gears, and the encoder
checks the fill. But that has not been tested on a printer, so the docs call
the sensors required and the installer warns when one is off.

**To do:** load, unload and run a print on a printer with each sensor
switched off in turn, then with both off, and call them optional only for
the cases that passed.

## Print the tail, then reload

**Today:** when a roll runs out mid-print, the flow watch pauses as soon as the
tail passes the encoder, which is about a Bowden length early. `SA_PURGE_TAIL`
then pushes the whole tube of filament out through the nozzle.

**Planned:** on a `low` path, a quiet encoder is expected, so the print keeps
going and uses the tail up. The pause comes when the toolhead's extruder sensor
clears, which leaves the tail in the extruder gears at a measured point. The new
roll is then fed to that sensor and pushes the remnant out, as `SA_RECOVER`
does today, and the print resumes. Unloading the tail and loading normally
stays available.

Decided so far:

- Without an extruder sensor, a distance budget stands in for it: print
  `bowden_length - (50 + sensor_to_gear)` mm of the tail, then pause.
- While the tail prints, its encoder is still on purpose, so the flow watch
  cannot see a jam on that tool. The extruder's own count can: more extrusion
  than the tube held, plus a margin, with the extruder sensor still reading,
  means a jam.

## Encoder features

Built on the `encoder-features` branch, tested off the machine, and not yet
run on a printer, because they change how pauses and run-outs behave:

- **Signed net feed:** the encoder cannot tell direction, so each pulse takes
  its sign from the extruder's travel at that moment. A retraction that
  reaches the encoder is then taken off instead of counted as feed.
- **Run-out budget:** the distance budget above, spent while the tool is
  mounted.
- **`SA_FLOW_TEST`:** a tool's real maximum flow, found by extruding at rising
  mm³/s and watching its encoder.
- **`SA_FILAMENT_USAGE`:** filament used per path, this print and in total, in
  millimeters and grams.
- **`SA_ENCODER_HEALTH`:** each path's encoder against its drive, and where its
  loads stop, over the last ten loads.

## Buffer and feed assist

A tension or compression sensor on each channel, like the buffer in an AMS.
During a print, the drive gear engages on the mounted tool's channel and feeds
forward to cancel the drag the extruder would otherwise pull against. Only one
toolhead is mounted at a time, so only one channel needs it. To settle before
building:

- While assist is armed, the one drive motor and selector are busy, so a
  run-out or a load request on another path must wait or take over safely.
- The selector must follow every tool change: disarm, move, re-arm, and fail
  safe if it cannot.

## Calibration additions

- **A Bowden jog panel:** move filament along a chosen path in steps from the
  touchscreen, for setup and for clearing a problem by hand.
- **Bowden length without an extruder sensor:** feed until the filament stops
  against the extruder gears and the encoder goes still, and take that as the
  length.
- **Tip-forming calibration:** form a tip, let the operator score it, and save
  the answer per filament product line rather than per path, since a spool
  moves between paths. Only PLA, PETG and ASA have measured tip settings today;
  the other materials' rows are estimates.

## Materials

- **A load support level per material:** supported, load slowly (no
  full-speed blast), or not supported (refuse, with the reason). Flexible
  filaments such as TPU, and abrasive ones such as PA-CF, are not candidates
  for automatic loading.
- **Optional tip-forming aids,** all off by default: part-fan assist while
  forming, a ram-and-stamp sequence, and an extruder current boost during the
  fill.

## Tool map and failover

A print can use a different toolhead than the one its G-code names, and a roll
that runs out mid-print can hand the print to another toolhead instead of
pausing. The idea comes from the Map / Failover page in
[tool_feeder](https://github.com/broncosis/tool_feeder).

- **Map:** `T1` in the G-code prints with toolhead 3, for a file sliced
  before the rolls were moved.
- **Failover to a free toolhead:** when a path runs out and another toolhead
  holds the same filament, the print carries on with that one. The new head
  heats to the print temperature, the toolchanger switches, and the print goes
  on. The empty path waits for its new roll as it does today.
- **The printer offers the backup.** It knows every path's profile, so any
  toolhead loaded with the same material and color qualifies, without being
  set by hand. A head holding anything else is never used.
- **With a splitter,** the same map names a second channel on the same
  toolhead: the auto-refill below.
- **A Map / Failover page** for each tool, and an overview of the whole map,
  on the touchscreen and the web panel, reachable during a print.

To settle before building:

- The `T<n>` commands belong to klipper-toolchanger, which this project does
  not modify. Mapping needs a hook both toolchanger forks support, or a
  wrapper the installer adds without editing their files.
- No backup, or the backup is empty too: pause with a dialog, as today. A
  failover never fails a print.
- The map resets at the end of every print, so one print's failover does not
  carry into the next.

## More than one channel per toolhead

Several channels joined by a splitter after their encoders, so each keeps its
own entry sensor, encoder and park position, while the extruder and toolhead
sensors become shared.

- **Gating:** never load a channel while another channel on the same toolhead
  is past the splitter. An unload parks behind the splitter.
- **Calibration:** a channel-to-toolhead map, and a Bowden length per channel.
- **Slicer:** extra tools (T6, T7, ...) mapped to a toolhead and a channel. A
  change between channels on the mounted head is a filament swap mid-print:
  form a tip, unload behind the splitter, load the other channel, purge.
- **Auto-refill,** a second use of the same hardware: channels holding exactly
  the same filament act as one tool that never runs out, switching when one
  roll ends.

Until this is built, every path feeds exactly one toolhead.

## Smaller items

- **Spool rewind during unload:** take up the slack an unload pushes back, with
  a small motor per spool switched from spare pins on the board.
- **Toolhead LEDs:** dark filament colors breathe on the same beat as the rest
  without ever going fully dark.
- **Clear a remnant with no roll behind it.** `SA_RECOVER` needs a new roll to
  push with; nothing clears a piece when there is none.
- **Tests for the load and unload sequences** that run without a printer.
