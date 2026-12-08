# Single-channel filament encoder for the autoloader
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# One instance per [sa_encoder N] section. Pulses are counted through
# Klipper's buttons module, so every encoder counts all the time, whatever
# the drive is doing. A single-channel sensor cannot sense direction: the
# caller sets it with set_direction() before each move.

import logging

class SAEncoder:
    def __init__(self, config):
        self.printer  = config.get_printer()
        # Name is the suffix after "sa_encoder" or just "sa_encoder" for single instance
        parts = config.get_name().split()
        self.name = parts[-1] if len(parts) > 1 else 'main'

        # mm of filament per count; set by SA_CALIBRATE_ENCODER
        self.mm_per_pulse = config.getfloat('mm_per_pulse', 1.0)

        # Count both edges of each tooth. It doubles the resolution at no cost
        # in top speed, since a state too short to sample is missed either
        # way. Turn off only for a sensor whose duty cycle is so uneven that
        # one of the two states cannot be sampled.
        self.count_both_edges = config.getboolean('count_both_edges', True)

        self._distance  = 0.0
        self._direction = 1     # +1 = forward (loading), -1 = reverse (unloading)

        sensor_pin = config.get('sensor_pin')
        buttons = self.printer.load_object(config, 'buttons')
        buttons.register_buttons([sensor_pin], self._pulse_callback)

        # A calibrated mm_per_pulse in save_variables overrides the config
        self.printer.register_event_handler('klippy:ready', self._on_ready)

        logging.info("SA Encoder '%s' ready — %.4f mm/pulse", self.name, self.mm_per_pulse)

    def _on_ready(self):
        sv = self.printer.lookup_object('save_variables', None)
        if sv is None:
            return
        allvars = sv.allVariables
        key = 'encoder_mpp_%s' % self.name
        if key not in allvars:
            return
        try:
            saved = float(allvars[key])
        except (ValueError, TypeError):
            return

        # A saved value with no edge marker was calibrated counting one edge,
        # so it is twice the per-edge figure. Halve it until
        # SA_CALIBRATE_ENCODER saves a marked value.
        edges = allvars.get('encoder_edges_%s' % self.name, None)
        if self.count_both_edges and edges is None:
            self.mm_per_pulse = saved / 2.0
            logging.info(
                "SA Encoder '%s': mm_per_pulse %.5f -> %.5f — the saved value "
                "was calibrated counting one edge and both are now counted. "
                "Re-run SA_CALIBRATE_ENCODER to measure it properly.",
                self.name, saved, self.mm_per_pulse)
            return

        self.mm_per_pulse = saved
        logging.info(
            "SA Encoder '%s': mm_per_pulse=%.5f (from save_variables)",
            self.name, self.mm_per_pulse)

    # ------------------------------------------------------------------
    # Interrupt callback — called by Klipper reactor on each pin edge
    # ------------------------------------------------------------------

    def _pulse_callback(self, eventtime, state):
        if state or self.count_both_edges:
            self._distance += self.mm_per_pulse * self._direction

    # ------------------------------------------------------------------
    # API used by the autoloader
    # ------------------------------------------------------------------

    def set_direction(self, forward=True):
        """Set the sign applied to each pulse; call before moving."""
        self._direction = 1 if forward else -1

    def reset_distance(self):
        """Zero the counter and return the previous value."""
        old = self._distance
        self._distance = 0.0
        return old

    def get_distance(self):
        """Return mm moved since the last reset (positive toward the extruder)."""
        return self._distance

    # ------------------------------------------------------------------
    # Klipper status (readable in macros as printer['sa_encoder 0'].distance)
    # ------------------------------------------------------------------

    def get_status(self, eventtime):
        return {
            'distance':     round(self._distance, 2),
            'mm_per_pulse': self.mm_per_pulse,
            'direction':    self._direction,
        }

# Support both [sa_encoder] (single) and [sa_encoder name] (named) sections
def load_config(config):
    return SAEncoder(config)

def load_config_prefix(config):
    return SAEncoder(config)
