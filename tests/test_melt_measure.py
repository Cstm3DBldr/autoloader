#!/usr/bin/env python3
# Tests for the toolhead sensor test's last part, run without a printer
#
# Filament fed down by hand until it stops in the hotend, then pulled back by
# the extruder until the toolhead sensor clears: that count is the toolhead
# sensor to the melt. It replaced extruding until the operator saw plastic,
# which read 41mm and 55mm on the same head.
#
#     python3 tests/test_melt_measure.py
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "klipper", "extras"))
import sa_calibration  # noqa: E402

failures = []


def check(what, got, want):
    if got != want:
        failures.append("%s: got %r, want %r" % (what, got, want))


def setup(depth, active="extruder", grips=True, was=41.0, temp=25.0,
          target=0.0, printing="standby"):
    """T0's filament *depth* mm past the toolhead sensor's clear edge.
    Returns (cal, owner, state)."""
    st = types.SimpleNamespace(depth=depth, gcode=[], said=[], saved={},
                               prompts=[], passed=False)

    def run_script(g):
        st.gcode.append(g)
        if g.startswith("G1 E-") and grips:
            st.depth -= float(g.split()[1][2:])

    owner = types.SimpleNamespace(
        _cal_state=None, _cal_data={'path': 0, 'proved': []},
        _extruder_names=["extruder"], _toolhead_to_nozzle=[was],
        sensor_delay=0,
        _toolhead_sensor_active=lambda p: st.depth > 0,
        reactor=types.SimpleNamespace(monotonic=lambda: 0.,
                                      pause=lambda t: None),
        gcode=types.SimpleNamespace(run_script_from_command=run_script),
        _print_state=lambda: printing,
        printer=types.SimpleNamespace(lookup_object=lambda n: (
            types.SimpleNamespace(get_extruder=lambda: types.SimpleNamespace(
                get_name=lambda: active)) if n == "toolhead" else
            types.SimpleNamespace(get_heater=lambda: types.SimpleNamespace(
                get_temp=lambda t: (temp, target))))),
        sequences=types.SimpleNamespace(
            _allow_cold_extrude=lambda p: "cold",
            _restore_extrude_floor=lambda t: st.gcode.append("floor back")))
    cal = object.__new__(sa_calibration.SACalibration)
    cal.owner = owner
    cal._emit_ui_prompt = lambda gcmd, title, body, *a, **k: \
        st.prompts.append(body)
    cal._prompt = lambda gcmd, title, *a, **k: st.prompts.append(
        title + " " + k.get('detail', ''))
    cal._ui_title = lambda: "Step 10"
    cal._save_variables = st.saved.update
    cal._sen_pass_render = lambda gcmd: setattr(st, 'passed', True)
    gcmd = types.SimpleNamespace(respond_info=st.said.append)
    return cal, owner, st, gcmd


# Measured, then saved: the count of 1mm pulls until the sensor cleared.
cal, owner, st, gcmd = setup(47.4)
cal._melt_ask(gcmd)
check("asks with the motor off", st.gcode[-1],
      "SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0")
check("asks", owner._cal_state, "sen_th_melt")
cal._melt_respond(gcmd, "measure")
check("measured", owner._cal_data.get('melt'), 48.0)
check("asks before saving", owner._cal_state, "sen_th_melt_save")
check("shows the old value", "was 41.0" in st.prompts[-1], True)
check("cold floor put back", "floor back" in st.gcode, True)
check("motor off after", st.gcode[-1],
      "SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0")
cal._melt_save_respond(gcmd, "yes")
check("saved", st.saved, {'toolhead_to_nozzle_0': 48.0})
check("in use at once", owner._toolhead_to_nozzle[0], 48.0)
check("then the pass screen", (owner._cal_state, st.passed),
      ("sen_th_pass", True))

# Not saved: the old value stays.
cal, owner, st, gcmd = setup(30.0)
cal._melt_ask(gcmd)
cal._melt_respond(gcmd, "measure")
cal._melt_save_respond(gcmd, "no")
check("don't save", (st.saved, owner._toolhead_to_nozzle[0], st.passed),
      ({}, 41.0, True))

# The filament has not reached the toolhead sensor: nothing is driven.
cal, owner, st, gcmd = setup(0.0)
cal._melt_ask(gcmd)
cal._melt_respond(gcmd, "measure")
check("not in: asks again", owner._cal_state, "sen_th_melt")
check("not in: no pull", any(g.startswith("G1") for g in st.gcode), False)
check("not in: says why", "reads CLEAR" in st.prompts[-1], True)

# Another tool active: G1 E would drive the wrong extruder.
cal, owner, st, gcmd = setup(40.0, active="extruder1")
cal._melt_ask(gcmd)
cal._melt_respond(gcmd, "measure")
check("wrong tool: no pull", any(g.startswith("G1") for g in st.gcode), False)

# The extruder does not grip: bounded, and it says so.
cal, owner, st, gcmd = setup(40.0, grips=False)
cal._melt_ask(gcmd)
cal._melt_respond(gcmd, "measure")
pulls = sum(1 for g in st.gcode if g.startswith("G1 E-"))
check("no grip: bounded", pulls, int(cal._MELT_MAX / cal._MELT_STEP))
check("no grip: asks again", owner._cal_state, "sen_th_melt")
check("no grip: says the latch", "latch" in st.prompts[-1], True)

# Straight after an unload the nozzle is hot: a cooling screen with the
# temperature and no MEASURE button, kept current by the poll, then the
# question once it is cool.
cal, owner, st, gcmd = setup(40.0, temp=95.0)
st.ks, st.buttons = [], []
cal._emit_ui_prompt = lambda gcmd, title, body, buttons, **k: (
    st.prompts.append(body), st.ks.append(k.get('ks_line')),
    st.buttons.append([b[1] for b in buttons]))
cal._sen_arm = lambda delay=0.25: st.gcode.append("poll %.0f" % delay)
cal._melt_ask(gcmd)
check("hot: says the temperature", "95°C" in st.ks[-1], True)
check("hot: short enough for the touchscreen", len(st.ks[-1]) <= 100, True)
check("hot: no MEASURE button", "measure" in st.buttons[-1], False)
check("hot: polls", st.gcode[-1], "poll 5")
cal._melt_respond(gcmd, "measure")
check("hot: no pull", any(g.startswith("G1") for g in st.gcode), False)
check("hot: still the cooling screen", "95°C" in st.ks[-1], True)
n = len(st.ks)
owner.printer.lookup_object = lambda name: types.SimpleNamespace(
    get_heater=lambda: types.SimpleNamespace(get_temp=lambda t: (94.0, 0.)))
cal._melt_poll(gcmd)
check("cooling: no redraw for a degree", len(st.ks), n)
owner.printer.lookup_object = lambda name: types.SimpleNamespace(
    get_heater=lambda: types.SimpleNamespace(get_temp=lambda t: (80.0, 0.)))
cal._melt_poll(gcmd)
check("cooling: redrawn", "80°C" in st.ks[-1], True)
owner.printer.lookup_object = lambda name: types.SimpleNamespace(
    get_heater=lambda: types.SimpleNamespace(get_temp=lambda t: (48.0, 0.)),
    get_extruder=lambda: types.SimpleNamespace(get_name=lambda: "extruder"))
cal._melt_poll(gcmd)
check("cool: asks for the filament", "cool enough" in st.ks[-1], True)
check("cool: MEASURE back", "measure" in st.buttons[-1], True)
check("cool: no more polling", owner._cal_data['cooling'], None)
cal._melt_respond(gcmd, "measure")
check("cool: measures", owner._cal_data.get('melt'), 40.0)

# A heater still on is turned off, but never in a print or a pause.
cal, owner, st, gcmd = setup(40.0, target=220.0)
cal._melt_ask(gcmd)
check("heater off", "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0"
      in st.gcode, True)
cal, owner, st, gcmd = setup(40.0, target=220.0, printing="paused")
cal._melt_ask(gcmd)
check("paused: heater left alone",
      any(g.startswith("SET_HEATER") for g in st.gcode), False)

# Skipped: nothing saved, on to the pass screen.
cal, owner, st, gcmd = setup(40.0)
cal._melt_ask(gcmd)
cal._melt_respond(gcmd, "skip")
check("skip", (st.saved, st.passed), ({}, True))

# Page 12's way back to the gate reports whether it got there: an unload
# that stops with the tip at the extruder sensor must not read as home.
for stuck in (False, True):
    ext = {'on': True}
    owner = types.SimpleNamespace(
        STATE_UNKNOWN="unknown", path_states=["partial"],
        _suppress_unload_prompt=False,
        _extruder_sensor_active=lambda p: ext['on'],
        _toolhead_sensor_active=lambda p: False,
        motion=types.SimpleNamespace(servo_disengage=lambda: None))

    def unload(gcmd, path, stuck=stuck):
        ext['on'] = stuck
    owner.sequences = types.SimpleNamespace(do_unload=unload)
    cal = object.__new__(sa_calibration.SACalibration)
    cal.owner = owner
    check("to the gate, stuck=%s" % stuck, cal._thg_to_gate(None, 0),
          not stuck)

# The test's toolchange leaves the extruder motor off, so its knob turns
# when the next stages ask for it. After an unload it was still holding.
said = []
owner = types.SimpleNamespace(
    load_park_z=50.0, _extruder_names=["extruder"],
    reactor=types.SimpleNamespace(monotonic=lambda: 0.),
    gcode=types.SimpleNamespace(run_script_from_command=said.append),
    printer=types.SimpleNamespace(lookup_object=lambda n: types.SimpleNamespace(
        get_status=lambda t: {'homed_axes': 'xyz',
                              'axis_maximum': [350., 350., 340.]})))
cal = object.__new__(sa_calibration.SACalibration)
cal.owner = owner
cal._sen_action(types.SimpleNamespace(respond_info=lambda m: None),
                'toolchange', 0)
check("toolchange: motor off last", said[-1],
      "SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0")

if failures:
    print("\n".join("FAIL  " + f for f in failures))
    sys.exit(1)
print("melt measure: all passed")
