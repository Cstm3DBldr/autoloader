#!/bin/bash
# verify.sh — post-deploy sanity check.
#
# Runs on the printer, or from another machine over SSH. Reports config drift,
# symlink state, service health and log errors, and, given patterns, any
# deployed file that still contains one.
#
# Usage:
#   ./scripts/verify.sh                       # the checks
#   ./scripts/verify.sh PATTERN [PATTERN...]  # also scan for these (e.g. after a rename)
#   PRINTER=pi@1.2.3.4 ./scripts/verify.sh    # printer host (or SA_HOST, or scripts/.host)
#   LOCAL_ONLY=1 ./scripts/verify.sh          # don't ssh, run locally
#
# Exits 0 when clean, 1 if any check fails.

set -u

PATTERNS=("$@")
PATTERN_RE=$(IFS='|'; echo "${PATTERNS[*]}")

# "Am I on a printer?" is answered by looking for a Klipper install, not by
# hostname, so the script always checks the machine it runs on when it can.
if [ -d "$HOME/printer_data/config" ] && [ -d "$HOME/klipper" ]; then
    REMOTE="bash -c"
    IS_LOCAL=1
elif [ -n "${LOCAL_ONLY:-}" ]; then
    REMOTE="bash -c"
    IS_LOCAL=1
else
    # From another machine: PRINTER or SA_HOST=user@host, or that one line
    # in scripts/.host (not in the repository). There is no default.
    PRINTER="${PRINTER:-${SA_HOST:-$(cat "$(dirname "${BASH_SOURCE[0]}")/.host" 2>/dev/null)}}"
    [ -n "${PRINTER}" ] || { echo "ERROR: not on a printer. Set SA_HOST=user@printer, or put it in scripts/.host" >&2; exit 1; }
    REMOTE="ssh $PRINTER"
    IS_LOCAL=0
fi

[ "$IS_LOCAL" = 1 ] && echo "Verify against: this machine" || echo "Verify against: $PRINTER"
[ $# -gt 0 ] && echo "Forbidden pattern(s): ${PATTERNS[*]}"
echo

# ── generated config drift ───────────────────────────────────────────────────
# pin_aliases.cfg, hardware.cfg and parameters.cfg are generated from the
# menuconfig answers, so the repo copies are template SOURCES, not the expected
# output. This asks the generator instead -- "would regenerating change
# anything?" -- which catches a hand edit to a generated file, or an update
# whose templates moved on and never got applied.
#
# Tuned values are NOT drift. Refresh mode carries them forward, so a changed
# feed_speed or bowden length reports clean; only structure differs.
GEN_DRIFT=0
echo
echo "── generated config drift (answers + templates vs on-disk) ──"
GEN_OUT=$($REMOTE 'A="$HOME/printer_data/config/autoloader/.autoloader-config"
if [ ! -f "$A" ]; then
    echo "SKIP: no saved answers — this install predates the menuconfig installer"
elif [ ! -f "$HOME/autoloader/installer/generate.py" ]; then
    echo "SKIP: installer/generate.py not present"
else
    cd "$HOME/autoloader" && python3 installer/generate.py \
        --config "$A" --out "$HOME/printer_data/config/autoloader" --dry-run 2>&1 \
        | grep -E "WOULD CHANGE|no longer used|ERROR" || echo "OK"
fi' 2>/dev/null)

case "$GEN_OUT" in
    OK*)
        echo "  ✓ in sync with your saved answers"
        ;;
    SKIP*)
        echo "  – ${GEN_OUT#SKIP: }"
        ;;
    "")
        # Empty means the command produced nothing -- ssh failed, python
        # crashed, the directory was missing. That is unknown, not healthy.
        echo "  ? could not check (no output from the generator)"
        ;;
    *)
        echo "  ✗ regenerating would change these:"
        printf '%s\n' "$GEN_OUT" | sed 's/^/      /'
        echo "    -> run ~/autoloader/post_update.sh to bring them back in step."
        echo "       Your tuned values are carried forward; this is structure only."
        GEN_DRIFT=1
        ;;
esac

# ── owner.<attr> references ──────────────────────────────────────────────────
# Static, so it costs nothing and needs no printer. A helper that reads an
# attribute Autoloader never defines raises AttributeError in a gcode handler,
# which shuts Klipper down, and stays hidden until that one command runs.
ATTR_FAIL=0
echo
echo "── Helper modules vs Autoloader attributes ──"
REPO_ROOT_A="$(cd "$(dirname "$0")/.." && pwd)"
if [ -f "$REPO_ROOT_A/scripts/check_owner_attrs.py" ]; then
    if python3 "$REPO_ROOT_A/scripts/check_owner_attrs.py"; then :; else ATTR_FAIL=1; fi
else
    echo "  – checker not present"
fi

# ── Symlinks ─────────────────────────────────────────────────────────────────
echo "── Klipper extras symlinks ──"
$REMOTE 'for f in autoloader.py sa_motion.py sa_sequences.py sa_calibration.py sa_encoder.py sa_led_animator.py; do
    p="$HOME/klipper/klippy/extras/$f"
    if [ -L "$p" ] && [ -e "$p" ]; then
        printf "  ✓ %-22s -> %s\n" "$f" "$(readlink "$p")"
    elif [ -L "$p" ]; then
        printf "  ✗ %-22s BROKEN (symlink target missing)\n" "$f"
    else
        printf "  ✗ %-22s MISSING\n" "$f"
    fi
done'

echo
echo "── Moonraker component symlink ──"
$REMOTE 'p="$HOME/moonraker/moonraker/components/sa_moonraker.py"
if [ -L "$p" ] && [ -e "$p" ]; then
    printf "  ✓ sa_moonraker.py        -> %s\n" "$(readlink "$p")"
elif [ -L "$p" ]; then
    printf "  ✗ sa_moonraker.py        BROKEN\n"
else
    printf "  ✗ sa_moonraker.py        MISSING\n"
fi'

# ── Service health ───────────────────────────────────────────────────────────
echo
echo "── Service health ──"
$REMOTE 'for s in klipper moonraker KlipperScreen; do
    state=$(systemctl is-active "$s" 2>/dev/null || echo "unknown")
    if [ "$state" = "active" ]; then
        printf "  ✓ %-15s %s\n" "$s" "$state"
    else
        printf "  ✗ %-15s %s\n" "$s" "$state"
    fi
done'

# ── Forbidden pattern scan (only when patterns were given) ──────────────────
HITS=""
if [ $# -gt 0 ]; then
echo
echo "── Forbidden patterns in deployed files ──"
HITS=$($REMOTE "
hits=''
for d in \"\$HOME/KlipperScreen/panels\" \"\$HOME/KlipperScreen\" \"\$HOME/printer_data/config/autoloader\"; do
    [ -d \"\$d\" ] || continue
    f=\$(grep -rlE \"$PATTERN_RE\" \"\$d\" 2>/dev/null)
    [ -n \"\$f\" ] && hits=\"\$hits\$f\\n\"
done
for f in \"\$HOME/printer_data/config/printer.cfg\" \"\$HOME/printer_data/config/moonraker.conf\" \"\$HOME/printer_data/config/sa_klipperscreen.conf\"; do
    [ -f \"\$f\" ] || continue
    if grep -qE \"$PATTERN_RE\" \"\$f\" 2>/dev/null; then
        hits=\"\$hits\$f\\n\"
    fi
done
if [ -d \"\$HOME/mainsail/assets\" ]; then
    f=\$(grep -lE \"$PATTERN_RE\" \"\$HOME/mainsail/index.html\" \"\$HOME\"/mainsail/assets/*.js 2>/dev/null | head -10)
    [ -n \"\$f\" ] && hits=\"\$hits\$f\\n\"
fi
printf \"%b\" \"\$hits\"
")

if [ -z "$HITS" ]; then
    echo "  ✓ clean"
else
    echo "$HITS" | grep -v '^$' | sed 's/^/  ✗ /'
fi
fi

# ── Recent log errors ────────────────────────────────────────────────────────
echo
echo "── Recent klippy.log errors (last 200 lines) ──"
# Exclude: Stats lines (rx_error/tx_error counters), TMC stealthchop refs,
# and CAN error counters that show up in normal idle output.
$REMOTE 'tail -200 "$HOME/printer_data/logs/klippy.log" \
    | grep -v "^Stats " \
    | grep -iE "error|traceback|exception" \
    | grep -vi "stealthchop\|rx_error=0\|tx_error=0\|bytes_invalid=0" \
    | tail -5 | sed "s/^/  /" || echo "  (none)"'

echo
echo "── Recent moonraker.log errors (current startup only) ──"
$REMOTE 'awk "/Starting Moonraker on/{out=\"\"} {out=out\$0\"\\n\"} END{print out}" "$HOME/printer_data/logs/moonraker.log" | grep -iE "ERROR|Exception|warning|Failed" | tail -5 | sed "s/^/  /" || echo "  (none)"'

echo
# Combined exit: any forbidden pattern, drift or attribute failure fails the run.
[ -n "$HITS" ] || [ $GEN_DRIFT -ne 0 ] || [ $ATTR_FAIL -ne 0 ] && exit 1 || exit 0
