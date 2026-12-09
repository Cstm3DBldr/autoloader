# Recovery: a piece left in the toolhead

How `SA_RECOVER` clears a toolhead that still holds filament while the path
behind it has been pulled back or run out, and why it works the way it does.
`SA_LOAD` runs the same routine by itself when it finds this state.

## The state

```
entry: FILAMENT     extruder: CLEAR     toolhead: FILAMENT
```

A new roll sits at the entry sensor, the extruder sensor reads nothing, and
the toolhead sensor, which is further down, still reads filament. Continuous
filament cannot do that, because the toolhead sensor is past the extruder one.
So the toolhead holds a piece left behind: a snapped end, an old tip, a long
string. Or the toolhead sensor is stuck.

## Why only the new filament can clear it

The extruder can only move filament its gears grip. Once a piece is past
them, nothing in the machine can drive it, and an empty extruder turns
without effect. So the new roll is the mechanism, not a fallback: it is fed
down behind the piece, butts against it in the melt zone, and pushes the
whole column out through the nozzle. An ordinary filament change works the
same way.

That is why `SA_RECOVER` refuses to start with nothing at the entry sensor:
without a roll behind the piece there is nothing to push with.

## Temperature

The routine heats to the **highest** of three figures:

- `TEMP=`, if given
- the load temperature in the path's profile
- the load temperature in the profile last cleared from the path, which is
  usually what the piece is

The two ways to get it wrong are not equal. Too cold for the piece and it does
not move: the extruder grinds a flat onto the new filament and the head jams.
Too hot and the piece degrades, but it still leaves, through a nozzle that is
about to be purged anyway. Hotter is the safe direction, which is why the
cleared profile is used without asking: it can only raise the temperature.

With no profile, no cleared profile and no `TEMP=`, the routine refuses rather
than guess. Give it the higher of the old and new materials' temperatures:

```
SA_RECOVER TOOL=0 TEMP=250
```

## What it does

1. Checks the sensors. Nothing at the entry: refuse. Nothing at the extruder or
   toolhead sensor: nothing to clear.
2. Heats as above, and works out the melt-rate limit for that temperature.
   Feeding faster than the nozzle can melt strips the new filament against a
   plug it cannot get through.
3. Feeds the new roll to the extruder sensor, which this needs, in 50mm pieces, checking the
   encoder after each. One long move would be blind between its ends: against a
   piece wedged in the tube, the drive would grind for the whole Bowden length.
4. Drives and extruder together past the gears. The toolhead sensor already
   reads the piece, so this goes by the measured toolhead distance rather than
   waiting for a sensor that is already on.
5. Purges the column from the gear nip to the melt plus `purge_length`, at the
   melt rate, with a fixed upper bound. Watch the nozzle: the old color should
   give way to the new.
6. Succeeds only when entry, extruder and toolhead sensors all read filament,
   which is an ordinary loaded path.

Every early stop turns the heater off and leaves the path `unknown`.

## What it cannot see

| Failure | What happens |
|---|---|
| The piece will not move (too cold, or a blocked nozzle) | The encoder goes quiet while the drive and extruder push, and the routine stops |
| The new tip wedges beside a jagged break instead of butting it | The encoder reads the new filament moving normally, so nothing flags it. Only the final sensor check and the purge itself show it |
| A broken piece loose in the Bowden | Pushing it can wedge it at the gate or the gear. The feed stops on the encoder, but the piece is still there |
| A nozzle already blocked | Nothing comes out. Without a flow sensor, nothing downstream can detect it |

**A piece that will not pass is a cold pull by hand, not more pushing.** Take
the tube off at the toolhead, pull the piece, and do a cold pull if the nozzle
is blocked.

## Why it is never automatic

It heats a nozzle and pushes material of uncertain identity through it, so it
never starts off a sensor edge. The state monitor only reports the state.
`SA_RECOVER` is started by the operator, and `SA_LOAD` runs it only because
asking to load, with a new roll inserted, is that consent.

A load that finds the toolhead sensor reading filament when its own tip has
only reached the extruder sensor stops and names `SA_RECOVER`, rather than
skipping the push. An unload that parks with the toolhead sensor still reading
says so too.
