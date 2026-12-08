# A filament path's state as the autoloader panels show it
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Every panel that shows a path's state, counts loaded paths or gates LOAD
# and UNLOAD asks here, so no two touchscreen panels can disagree. The
# Mainsail panel has its own copy (saEffectiveState in
# web/mainsail-plugin/src/mixin.ts); change both.

LOADED  = 'loaded'
LOW     = 'low'
PARTIAL = 'partial'
EMPTY   = 'empty'
UNKNOWN = 'unknown'

# States whose toolhead holds filament. A low path's roll has ended, but its
# tube still feeds the print, so it counts as loaded.
HOLDS_FILAMENT = (LOADED, LOW)

# The `autoloader` status fields effective_state reads.
STATUS_KEYS = ('path_states', 'entry_filament', 'toolhead_filament',
               'extruder_filament')


def _at(seq, i):
    return seq[i] if isinstance(seq, (list, tuple)) and i < len(seq) else None


def effective_state(i, states, entry, toolhead, extruder):
    """Path *i*'s state from its three sensors, falling back to the state the
    printer stored when there is no sensor data.

    The stored state can be stale after a manual feed or a Klipper restart,
    so the sensors decide where they can. Low is the exception: only the
    printer knows that a roll ended under a loaded path rather than never
    being there, so a stored `low` stands while the entry sensor reads clear.
    Filament back at the entry makes the printer set the path loaded again.
    """
    stored = _at(states, i) or UNKNOWN
    e = _at(entry, i)
    if e is None:
        return stored
    if stored == LOW and not e:
        return LOW
    th = bool(_at(toolhead, i))
    ex = bool(_at(extruder, i))
    if e and th and ex:
        return LOADED
    if e or th or ex:
        return PARTIAL
    return EMPTY


def can_load(state):
    """SA_LOAD feeds from the roll at the entry sensor. A loaded path has
    nothing to add, and a low path's roll has ended, so neither can load."""
    return state not in HOLDS_FILAMENT


def can_unload(state):
    """SA_UNLOAD works from whatever the sensors read, so anything but an
    empty path can unload, including a low path's tail."""
    return state != EMPTY
