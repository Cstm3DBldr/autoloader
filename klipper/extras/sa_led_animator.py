# Background LED animator for the autoloader's toolhead LEDs
#
# Copyright (C) 2026  Cstm3DBldr
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# One reactor timer drives two things, and both yield during a print or an
# autoloader operation:
#
#   1. Logo pulse: each docked toolhead whose path is not loaded breathes
#      its logo LED, in the path's saved filament color if it has one,
#      otherwise white. Brightness eases toward its target, so a pause
#      fades out rather than cutting off.
#
#   2. Nozzle LEDs: any tool whose hotend fan is running shows
#      the 'heating' color, whether mounted or docked. Otherwise the mounted
#      tool follows its load state, one step brighter than the docked
#      tools, and the tool a load is working on shows the work light.
#      "Warm" is read from the toolhead's heater_fan, so Klipper's own
#      threshold is reused rather than duplicated.
#
# A Python extra rather than a [delayed_gcode] loop: the reactor timer
# needs no gcode mutex, so it never contends with prints or autoloader
# sequences, and the easing math is awkward to express in gcode.
#
# Which LEDs it drives comes from _sa_led_vars in leds_core.cfg, the same
# four variables every LED macro reads and the installer's LED questions
# fill in:
#
#   led_prefix, led_suffix   tool N's chain is <prefix><N><suffix>
#   logo_idx                 the logo LED's index in that chain
#   nozzle_idx               the nozzle LEDs' indexes, comma separated
#
# They are read once at klippy:ready, so a change takes a RESTART. The
# nozzle colors come from the same macro's colors.nozzle.
#
#   [sa_led_animator]
#   #breathing_period: 4.0      # seconds per full pulse cycle
#   #min_brightness: 0.0        # brightness at the trough of the pulse
#   #max_brightness: 0.40       # brightness at the peak
#   #update_rate_hz: 5.0        # ticks per second
#   #smoothing_factor: 0.30     # LERP step toward target each tick
#                               # (1.0 = snap, 0.1 = very slow easing)
#   #hotend_fan_template: "heater_fan T%d_hotend_fan"
#                               # printf-style name of each tool's hotend
#                               # heater_fan

import logging
import math

# Every LED type SET_LED drives, which is every type a chain name can
# belong to.
LED_TYPES = ('neopixel', 'dotstar', 'led', 'pca9533', 'pca9632')

# Chains looked for, at least: tools 0..7, or num_paths if that is more.
MIN_CHAINS = 8


def parse_indexes(value):
    """'1,2', 3 or (1, 2) -> [1, 2]: chain indexes counted from 1, as
    SET_LED's INDEX takes them. Raises ValueError for anything else."""
    parts = value if isinstance(value, (list, tuple)) else str(value).split(',')
    out = [int(str(p).strip()) for p in parts if str(p).strip()]
    if not out or min(out) < 1:
        raise ValueError("no LED index of 1 or more in %r" % (value,))
    return out


class SaLedAnimator:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.breathing_period = config.getfloat(
            'breathing_period', 4.0, above=0.5, maxval=30.0)
        self.min_brightness = config.getfloat(
            'min_brightness', 0.0, minval=0.0, maxval=1.0)
        self.max_brightness = config.getfloat(
            'max_brightness', 0.40, minval=0.0, maxval=1.0)
        self.update_rate_hz = config.getfloat(
            'update_rate_hz', 5.0, above=0.5, maxval=60.0)
        self.smoothing = config.getfloat(
            'smoothing_factor', 0.30, above=0.01, maxval=1.0)
        self.hotend_fan_template = config.get(
            'hotend_fan_template', 'heater_fan T%d_hotend_fan')
        self._tick_interval = 1.0 / self.update_rate_hz
        self._current = {}   # tool_n -> last emitted brightness
        self._warm_prev = {}  # tool_n -> was the hotend fan on last tick
        self._led_chains = []
        self._logo_idx = []
        self._nozzle_idx = []
        self._hold_until = 0.0
        self.printer.register_event_handler('klippy:ready', self._handle_ready)
        self.printer.lookup_object('gcode').register_command(
            '_SA_LED_HOLD', self.cmd_SA_LED_HOLD,
            desc=self.cmd_SA_LED_HOLD_help)

    cmd_SA_LED_HOLD_help = ("Stop the LED animator painting for SECONDS "
                            "(default 30), so a test pattern stays visible")

    def cmd_SA_LED_HOLD(self, gcmd):
        seconds = gcmd.get_float('SECONDS', 30.0, minval=0.0, maxval=600.0)
        self._hold_until = self.printer.get_reactor().monotonic() + seconds

    def _read_layout(self):
        """(prefix, suffix, logo indexes, nozzle indexes) from _sa_led_vars,
        or None when the macro or one of its four variables is missing or
        unreadable."""
        macro = self.printer.lookup_object('gcode_macro _sa_led_vars', None)
        variables = getattr(macro, 'variables', None)
        if variables is None:
            logging.info("sa_led_animator: no [gcode_macro _sa_led_vars]; "
                         "animator will not run")
            return None
        try:
            return (str(variables['led_prefix']),
                    str(variables['led_suffix']),
                    parse_indexes(variables['logo_idx']),
                    parse_indexes(variables['nozzle_idx']))
        except (KeyError, ValueError) as e:
            logging.info("sa_led_animator: _sa_led_vars needs led_prefix, "
                         "led_suffix, logo_idx and nozzle_idx (%s); animator "
                         "will not run", e)
            return None

    def _find_led_helper(self, name):
        """The led_helper of the LED object called *name*, of any type."""
        for led_type in LED_TYPES:
            obj = self.printer.lookup_object('%s %s' % (led_type, name), None)
            if obj is not None:
                return getattr(obj, 'led_helper', None)
        return None

    def _handle_ready(self):
        self.gcode    = self.printer.lookup_object('gcode')
        self.reactor  = self.printer.get_reactor()

        layout = self._read_layout()
        if layout is None:
            return
        prefix, suffix, self._logo_idx, self._nozzle_idx = layout
        highest = max(self._logo_idx + self._nozzle_idx)
        sa = self.printer.lookup_object('autoloader', None)
        count = max(MIN_CHAINS, int(getattr(sa, 'num_paths', 0) or 0))

        # One chain per toolhead, <prefix><N><suffix>.
        #
        # Drive each chain's led_helper directly. SET_LED through
        # run_script_from_command fails silently from a reactor timer; it is
        # only safe inside another gcode command's handler, where the gcode
        # mutex is held. _set_color + _check_transmit is the internal path
        # other animation extras use from reactor callbacks.
        for i in range(count):
            name = '%s%d%s' % (prefix, i, suffix)
            led_helper = self._find_led_helper(name)
            if led_helper is None:
                continue
            length = getattr(led_helper, 'led_count', None)
            if length is None:
                length = len(getattr(led_helper, 'led_state', []))
            if highest > length:
                logging.info(
                    "sa_led_animator: %s has %d LED(s) but _sa_led_vars "
                    "names index %d; skipping it", name, length, highest)
                continue
            self._led_chains.append((i, name, led_helper))
            self._current[i] = 0.0

        if not self._led_chains:
            logging.info("sa_led_animator: no %s<N>%s chains found; "
                         "animator will not run", prefix, suffix)
            return

        # Start 5s after ready, like the _SA_LEDS_STARTUP fallback, so the
        # autoloader has restored path_color_hexes from save_variables first.
        # register_timer then update_timer: some Klipper versions leave a
        # timer at NEVER until update_timer is called.
        self._timer = self.reactor.register_timer(self._animate)
        self.reactor.update_timer(
            self._timer, self.reactor.monotonic() + 5.0)
        logging.info(
            "sa_led_animator: started — %s, logo %s, nozzle %s, "
            "period=%.1fs, max_brightness=%.2f, rate=%.1fHz, smoothing=%.2f",
            ", ".join(name for _, name, _ in self._led_chains),
            self._logo_idx, self._nozzle_idx, self.breathing_period,
            self.max_brightness, self.update_rate_hz, self.smoothing)

    # ──────────────────────────────────────────────────────────────────
    # Reactor timer callback — fires at update_rate_hz
    # ──────────────────────────────────────────────────────────────────

    def _animate(self, eventtime):
        try:
            self._tick(eventtime)
        except Exception:
            logging.exception("sa_led_animator: tick failed (suppressed)")
        return eventtime + self._tick_interval

    def _tick(self, eventtime):
        # _SA_LED_HOLD: paint nothing, so a test pattern is not overwritten.
        if eventtime < self._hold_until:
            return

        # 1. Read printer-wide state ───────────────────────────────────
        idle_state = self._idle_state(eventtime)
        sa         = self.printer.lookup_object('autoloader', None)
        if sa is None:
            return  # autoloader not loaded — nothing to animate

        cal_state         = getattr(sa, '_cal_state', '') or ''
        path_states       = list(getattr(sa, 'path_states', []) or [])
        path_color_hexes  = list(getattr(sa, 'path_color_hexes', []) or [])
        active_tool       = self._active_tool_number()

        # Pause while a print runs or an autoloader operation is in flight,
        # so the animation does not overwrite the operation's own LED changes.
        # A what-next menu waiting for an answer is not one: nothing moves,
        # and the nozzle beside it may still be hot.
        calibrating = sa.cal_owns_machine()
        paused = (idle_state == 'printing') or calibrating

        # 2. Compute the ideal brightness for this tick from a sine
        #    wave (smooth 0 -> 1 -> 0 -> ... over breathing_period).
        phase = (eventtime % self.breathing_period) / self.breathing_period
        wave  = (math.sin(2.0 * math.pi * phase) + 1.0) / 2.0
        ideal = self.min_brightness + wave * (
            self.max_brightness - self.min_brightness)

        # 3. Per toolhead: a loaded path's logo belongs to the macros; every
        #    other path pulses, in its saved filament color if it has one.
        for tool_n, led_name, led_helper in self._led_chains:
            # Active mounted tool: leave alone (other macros handle it)
            if tool_n == active_tool:
                self._current[tool_n] = 0.0
                continue

            state = (path_states[tool_n]
                     if tool_n < len(path_states)
                     else 'unknown')
            hex_c = (path_color_hexes[tool_n]
                     if tool_n < len(path_color_hexes)
                     else '') or ''

            if state == 'loaded':
                # Only 'loaded' earns a solid logo, painted by the macros in
                # the filament color. Every waiting slot reads the same.
                self._current[tool_n] = 0.0
                continue

            # Waiting (empty / unknown / parked at entry): pulse, in the
            # saved color if there is one. Nothing repaints a stored color
            # after a Klipper restart, so the pulse is what shows it.
            tint = self._hex_to_logo_rgb(hex_c)

            target = 0.0 if paused else ideal

            # LERP toward target: a gentle fade out going into a print and
            # back in coming out of one.
            current  = self._current.get(tool_n, 0.0)
            smoothed = current + (target - current) * self.smoothing
            self._current[tool_n] = smoothed

            self._emit(led_helper, smoothed, tint)

        # 4. Nozzle LEDs, when not printing (standby, paused, complete,
        # error). A warm nozzle is a safety indicator: its heater_fan runs
        # above the fan's heater_temp (Klipper's default is 50C).
        #
        # print_stats.state, not idle_timeout.state: idle_timeout reads
        # 'Printing' during any gcode, even a console SET_LED, which would
        # flip ownership of the nozzle back and forth.
        actively_printing = self._is_actively_printing(eventtime)
        animator_owns_nozzle = not actively_printing and not calibrating
        # The work light (sa_sequences._worklight): the nozzle of the tool a
        # load or unload is working on is painted white every tick while the
        # operation holds the gcode lock, so a macro that touches it mid-load
        # is corrected within a tick. idle_timeout cannot tell this: it reads
        # Ready all through a heat-up. Once the lock is free and no dialog is
        # open, the flag is stale and the nozzle is the animator's again.
        worklight = getattr(sa, '_worklight_path', None)
        if worklight is not None and not (self._gcode_busy() or cal_state):
            worklight = None
        if animator_owns_nozzle:
            for tool_n, _, helper in self._led_chains:
                warm = self._is_tool_warm(tool_n, eventtime)
                was_warm = self._warm_prev.get(tool_n)
                self._warm_prev[tool_n] = warm

                if tool_n == worklight:
                    state_name = 'ready'
                elif warm:
                    # Heat outranks load state and mounting: a hot nozzle is
                    # a warning whether or not the head is mounted, including
                    # docked after a cycle and mid-change, when active_tool
                    # is -1.
                    state_name = 'heating'
                elif tool_n == active_tool:
                    # Mounted and cool: follow the load state, one step
                    # brighter than the docked heads.
                    st = (path_states[tool_n]
                          if tool_n < len(path_states) else 'unknown')
                    if st == 'loaded':
                        state_name = 'loaded_active'
                    elif st == 'partial':
                        state_name = 'staged'
                    else:
                        state_name = 'off'
                elif was_warm:
                    # Docked and just cooled past the fan threshold. Emit once
                    # to clear the warning; the macros own a cool docked head,
                    # so nothing else would overwrite it.
                    st = (path_states[tool_n]
                          if tool_n < len(path_states) else 'unknown')
                    state_name = 'loaded_cold' if st == 'loaded' else 'off'
                else:
                    # Docked and cool: the macros own this nozzle.
                    continue

                color = self._get_nozzle_color(state_name)
                if color is None:
                    continue
                # Compare with the LED's actual state (led_helper.led_state),
                # not a cache of what was last emitted, so a write by any
                # macro is corrected. The cost: STATUS_* macros fired by hand
                # outside a print do not stick. During a print the animator
                # yields, so they do.
                if self._read_nozzle_state(helper) != color:
                    self._emit_nozzle(helper, color)

    # ──────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────

    def _gcode_busy(self):
        """True while a gcode command holds the lock, as a load or unload
        does from its first line to its last, heat-up included."""
        try:
            return bool(self.printer.lookup_object('gcode').get_mutex().test())
        except Exception:
            return False

    def _idle_state(self, eventtime):
        """Return idle_timeout state lowercased ('idle' / 'ready' / 'printing')."""
        it = self.printer.lookup_object('idle_timeout', None)
        if it is None:
            return 'idle'
        try:
            return str(it.get_status(eventtime).get('state', 'Idle')).lower()
        except Exception:
            return 'idle'

    def _active_tool_number(self):
        """Return the currently mounted tool's number, or -1 if none."""
        tpe = self.printer.lookup_object('tool_probe_endstop', None)
        if tpe is None:
            return -1
        try:
            return int(getattr(tpe, 'active_tool_number', -1))
        except Exception:
            return -1

    def _hex_to_logo_rgb(self, hex_c):
        """Convert a stored filament hex to (r,g,b) for the logo LED.

        Mirrors `_sa_set_logo_filament` in leds_core.cfg, so a slot's pulse
        and its solid painted color are the same hue. That macro is the
        source of truth; change this with it:

          * max channel 0            -> None (caller pulses white)
          * max channel < 0.15       -> rescale brightest to 0.0075, NO
                                        gamma (at the strip's quantization
                                        floor gamma would crush it to zero)
          * otherwise                -> g * 0.85 when green is not the
                                        dominant channel, then sRGB
                                        gamma 2.2 on all three

        Returns None for a blank, unparseable or black value.
        """
        h = (hex_c or '').strip().lstrip('#')
        if len(h) != 6:
            return None
        try:
            r = int(h[0:2], 16) / 255.0
            g = int(h[2:4], 16) / 255.0
            b = int(h[4:6], 16) / 255.0
        except ValueError:
            return None

        max_ch = max(r, g, b)
        if max_ch <= 0.0:
            return None
        if max_ch < 0.15:
            scale = 0.0075 / max_ch
            return (r * scale, g * scale, b * scale)
        if not (g >= r and g >= b):
            g *= 0.85
        return (r ** 2.2, g ** 2.2, b ** 2.2)

    def _emit(self, led_helper, brightness, tint=None):
        """Stage a color on the logo LED(s) through the led_helper.

        Safe from a reactor timer: _check_transmit schedules the actual
        transmit itself.
        """
        b = max(0.0, min(1.0, brightness))
        if tint is None:
            color = (b, b, b, b)
        else:
            # Scale the gamma-corrected filament color by the pulse
            # envelope. W stays 0 -- mixing the white channel into a
            # tinted logo washes the hue out on these RGBW strips.
            color = (tint[0] * b, tint[1] * b, tint[2] * b, 0.0)
        try:
            for idx in self._logo_idx:
                led_helper._set_color(idx, color)
            led_helper._check_transmit()
        except Exception:
            # Log the first failure only, to avoid log spam.
            if not getattr(self, '_emit_failed_logged', False):
                logging.exception("sa_led_animator: _emit failed "
                                  "(further failures suppressed)")
                self._emit_failed_logged = True

    def _emit_nozzle(self, led_helper, color):
        """Push one color to every nozzle LED."""
        try:
            for idx in self._nozzle_idx:
                led_helper._set_color(idx, tuple(color))
            led_helper._check_transmit()
        except Exception:
            if not getattr(self, '_nozzle_emit_failed_logged', False):
                logging.exception("sa_led_animator: _emit_nozzle failed "
                                  "(further failures suppressed)")
                self._nozzle_emit_failed_logged = True

    def _read_nozzle_state(self, led_helper):
        """Return the nozzle LEDs' last-sent (r,g,b,w), or None.

        led_state is Klipper's record of what was last sent to the chip,
        counted from 0 where INDEX counts from 1. _emit_nozzle keeps every
        nozzle LED the same, so reading the first is enough.
        """
        try:
            return tuple(led_helper.led_state[self._nozzle_idx[0] - 1])
        except Exception:
            return None

    def _is_actively_printing(self, eventtime):
        """True while print_stats reads 'printing'.

        idle_timeout.state is too coarse: it reads 'Printing' during any
        gcode, even a one-line SET_LED from the console.
        """
        ps = self.printer.lookup_object('print_stats', None)
        if ps is None:
            return False
        try:
            return ps.get_status(eventtime).get('state') == 'printing'
        except Exception:
            return False

    def _is_tool_warm(self, tool_n, eventtime):
        """True if tool N's hotend heater_fan is running.

        The fan's heater_temp already defines "warm", so the threshold is
        not duplicated here.
        """
        name = self.hotend_fan_template % tool_n
        fan = self.printer.lookup_object(name, None)
        if fan is None:
            return False
        try:
            return float(fan.get_status(eventtime).get('speed', 0.0)) > 0.0
        except Exception:
            return False

    def _get_nozzle_color(self, state_name):
        """Look up (r,g,b,w) from _sa_led_vars.colors.nozzle.

        The colors live only in leds_core.cfg. Returns None if the macro or
        state is missing; the caller then skips the emit rather than guess.
        """
        macro = self.printer.lookup_object(
            'gcode_macro _sa_led_vars', None)
        if macro is None or not hasattr(macro, 'variables'):
            return None
        try:
            colors = macro.variables.get('colors', {})
            c = colors.get('nozzle', {}).get(state_name)
            if c is None:
                return None
            return (float(c.get('r', 0.0)), float(c.get('g', 0.0)),
                    float(c.get('b', 0.0)), float(c.get('w', 0.0)))
        except Exception:
            return None


def load_config(config):
    return SaLedAnimator(config)
