#!/bin/bash
# install.sh — install, uninstall or restore the autoloader on a Klipper host.
#
#   ~/autoloader/install.sh               install (setup menu, or defaults with no terminal)
#   ~/autoloader/install.sh --uninstall   remove it; calibration is kept aside
#   ~/autoloader/install.sh --restore     also put the edited files back from the restore point
#
# After install, updates run through Moonraker's Update Manager and
# post_update.sh. scripts/verify.sh confirms everything is in place.

set -e
# Overridable so the installer can be tested against scratch directories: it
# writes to printer.cfg, symlinks into Klipper and restarts services, none of
# which should need a working printer to test (see tests/install_sandbox.sh).
KLIPPER_PATH="${SA_KLIPPER_PATH:-${HOME}/klipper}"
MOONRAKER_PATH="${SA_MOONRAKER_PATH:-${HOME}/moonraker}"
INSTALL_PATH="${SA_INSTALL_PATH:-${HOME}/autoloader}"
CONFIG_DIR="${SA_CONFIG_DIR:-${HOME}/printer_data/config}"
KS_PATH="${SA_KS_PATH:-${HOME}/KlipperScreen}"

MAINSAIL_PATH="${SA_MAINSAIL_PATH:-${HOME}/mainsail}"
MOONRAKER_URL="${SA_MOONRAKER_URL:-http://localhost:7125}"
RESTORE_ROOT="${SA_RESTORE_ROOT:-${HOME}/autoloader-restore}"
STATE="${SA_STATE_FILE:-${HOME}/.autoloader-install.json}"
conf_edit() { python3 "${INSTALL_PATH}/installer/conf_edit.py" "$@"; }
# Is this symlink one of ours? Compared both as written and fully resolved,
# so a home directory reached through a symlink still matches.
is_ours() {
    local t r
    [ -L "$1" ] || return 1
    t="$(readlink "$1")"
    r="$(readlink -f "$1" 2>/dev/null || true)"
    case "$t" in "${INSTALL_PATH}"/*) return 0 ;; esac
    case "$r" in "$(cd "${INSTALL_PATH}" 2>/dev/null && pwd -P)"/*) return 0 ;; esac
    return 1
}
PCFG_INCLUDE="[include autoloader/autoloader.cfg]"
KSCONF="${CONFIG_DIR}/KlipperScreen.conf"
MRCONF="${CONFIG_DIR}/moonraker.conf"

CHANGED=0   # set to 1 once this run starts changing the printer
say()  { echo "[INSTALL] $*"; }
stop() {
    echo "" >&2
    echo "STOP — $*" >&2
    [ "${CHANGED}" = "0" ] && echo "Nothing on the printer was changed." >&2
    exit 1
}

# What Moonraker says the printer is doing: printing, paused, standby, ... or
# "unknown" when Moonraker is not answering.
print_state() {
    curl -s -m 5 "${MOONRAKER_URL}/printer/objects/query?print_stats=state" 2>/dev/null \
        | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["result"]["status"]["print_stats"]["state"])
except Exception: print("unknown")' 2>/dev/null || echo unknown
}
# Klipper's own state: ready, startup, error, shutdown -- or "down".
klippy_state() {
    curl -s -m 5 "${MOONRAKER_URL}/printer/info" 2>/dev/null \
        | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["result"]["state"])
except Exception: print("down")' 2>/dev/null || echo down
}
klippy_message() {
    curl -s -m 5 "${MOONRAKER_URL}/printer/info" 2>/dev/null \
        | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["result"]["state_message"].strip()[:600])
except Exception: print("")' 2>/dev/null
}
wait_klippy() {   # wait up to $1 s for Klipper to settle; echo the state
    local s="down" i
    for i in $(seq 1 "${1:-60}"); do
        sleep 1
        s="$(klippy_state)"
        case "$s" in ready|error|shutdown) break ;; esac
    done
    echo "$s"
}
klippy_left_ready() {   # did Klipper go down within $1 s of a restart request?
    local i
    for i in $(seq 1 $(( ${1:-15} * 2 ))); do
        [ "$(klippy_state)" != "ready" ] && return 0
        sleep 0.5
    done
    return 1
}
restart_service() {   # through Moonraker, which needs no sudo
    curl -s -m 10 -X POST "${MOONRAKER_URL}/machine/services/restart?service=$1" >/dev/null 2>&1 \
        || sudo -n systemctl restart "$1" 2>/dev/null || true
}
state_set() {   # state_set KEY JSON-VALUE
    python3 - "$STATE" "$1" "$2" <<'PY'
import json, os, sys
path, key, val = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(path)) if os.path.exists(path) else {}
d[key] = json.loads(val)
json.dump(d, open(path, "w"), indent=2)
PY
}
state_get() {   # state_get KEY -> value (JSON for lists/objects), "" when absent
    [ -f "$STATE" ] || { echo ""; return; }
    python3 - "$STATE" "$1" <<'PY'
import json, sys
v = json.load(open(sys.argv[1])).get(sys.argv[2], "")
print(v if isinstance(v, str) else json.dumps(v))
PY
}

MS_PLUGIN() {   # the Mainsail panel helper, shared with post_update.sh
    SA_REPO="${INSTALL_PATH}" SA_MAINSAIL_PATH="${MAINSAIL_PATH}" SA_MOONRAKER_URL="${MOONRAKER_URL}"         python3 "${INSTALL_PATH}/scripts/mainsail_plugin.py" "$@"
}

# Everything this project put on the printer, taken back out. Used by
# --uninstall, --restore and the automatic rollback, so all three remove the
# same things and only the treatment of the user's own files differs.
remove_ours() {
    local f theme
    # Symlinks into this repository only -- never a file someone else put there.
    for f in "${KLIPPER_PATH}"/klippy/extras/*.py "${MOONRAKER_PATH}"/moonraker/components/sa_moonraker.py; do
        is_ours "$f" && rm -f "$f"
    done
    # KlipperScreen copies, by the names this repository ships.
    for f in "${INSTALL_PATH}"/KlipperScreen/panels/sa_*.py; do
        rm -f "${KS_PATH}/panels/$(basename "$f")" "${KS_PATH}/panels/__pycache__/$(basename "$f" .py)".*.pyc
    done
    for f in "${INSTALL_PATH}"/KlipperScreen/sa_*.py; do
        rm -f "${KS_PATH}/$(basename "$f")" "${KS_PATH}/__pycache__/$(basename "$f" .py)".*.pyc
    done
    for f in "${INSTALL_PATH}"/KlipperScreen/addons/*.py; do
        rm -f "${KS_PATH}/addons/$(basename "$f")"
    done
    if [ -d "${KS_PATH}/addons" ]; then
        rm -rf "${KS_PATH}/addons/__pycache__"
        rmdir "${KS_PATH}/addons" 2>/dev/null || true
    fi
    for theme in "${KS_PATH}"/styles/*/images; do
        for f in "${INSTALL_PATH}"/KlipperScreen/images/*.svg; do
            rm -f "${theme}/$(basename "$f")"
        done
    done
    rm -f "${CONFIG_DIR}/sa_klipperscreen.conf"
    bash "${INSTALL_PATH}/scripts/patch_klipperscreen.sh" --revert 2>/dev/null || true
    if [ "$(state_get enable_addons_set)" = "true" ]; then
        python3 "${INSTALL_PATH}/scripts/ks_addons_flag.py" "${KSCONF}" unset || true
    fi
    # Mainsail panel.
    MS_PLUGIN remove || true
    # An update-manager file older versions wrote; Moonraker never reads it.
    rm -f "${HOME}/.moonraker/config/update_manager/autoloader.ini"
    # The config directory -- but never the calibration in it. variables.cfg
    # is every Bowden length, encoder mm/pulse and selector position, hours
    # of measurement that exist nowhere else; user.cfg, the answers and
    # hardware.cfg (the CAN UUID) and any adapted LEDs go with it.
    if [ -d "${CONFIG_DIR}/autoloader" ]; then
        local keep_bak="${HOME}/autoloader-config-backup-$(date +%Y-%m-%d-%H%M%S)"
        mkdir -p "${keep_bak}"
        for f in variables.cfg user.cfg .autoloader-config hardware.cfg; do
            [ -f "${CONFIG_DIR}/autoloader/${f}" ] && cp -a "${CONFIG_DIR}/autoloader/${f}" "${keep_bak}/"
        done
        for f in leds filament_profiles; do
            [ -d "${CONFIG_DIR}/autoloader/${f}" ] && cp -a "${CONFIG_DIR}/autoloader/${f}" "${keep_bak}/"
        done
        rm -rf "${CONFIG_DIR}/autoloader"
        echo "  Your calibration and settings were kept in ${keep_bak}"
    fi
}

# The marked lines in the user's own files -- everything else in them stays.
# Each output line names its file, so the result for each one is unambiguous.
remove_our_lines() {
    [ -f "${CONFIG_DIR}/printer.cfg" ] && echo "  printer.cfg: $(conf_edit remove "${CONFIG_DIR}/printer.cfg" include --legacy-line "${PCFG_INCLUDE}")" || true
    [ -f "${MRCONF}" ] && echo "  $(basename "${MRCONF}"): $(conf_edit remove "${MRCONF}" moonraker)" || true
    [ -f "${KSCONF}" ] && echo "  $(basename "${KSCONF}"): $(conf_edit remove "${KSCONF}" klipperscreen)" || true
}

# Exact copies of the user's files from a restore point or a run snapshot.
# Without "quiet", the file being replaced is kept first as a .bkp, so a
# --restore is itself undoable.
restore_files() {   # restore_files DIR [quiet]
    local rp="$1" quiet="${2:-}" f
    [ -f "${rp}/edited.list" ] || { echo "  no restore point at ${rp}" >&2; return 1; }
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        [ -e "${rp}/files${f}" ] || continue
        # KlipperScreen's screen.py belongs to KlipperScreen. If KlipperScreen
        # has updated since the copy was taken, the old file would not match
        # the rest of it; the patch revert in remove_ours has already taken
        # our hook out of the current one.
        if [ "$(basename "$f")" = "screen.py" ] && [ -f "${rp}/ks_head" ]; then
            if [ "$(git -C "$(dirname "$f")" rev-parse HEAD 2>/dev/null)" != "$(cat "${rp}/ks_head")" ]; then
                echo "  left ${f} alone: KlipperScreen has updated since the restore point"
                continue
            fi
        fi
        if [ -z "$quiet" ] && [ -e "$f" ] && ! cmp -s "$f" "${rp}/files${f}"; then
            cp -a "$f" "${f}.$(date +%Y-%m-%d-%H%M%S).bkp"
        fi
        cp -a "${rp}/files${f}" "$f"
        [ -z "$quiet" ] && echo "  restored ${f}"
    done < "${rp}/edited.list"
    return 0
}

restart_all() {
    if [ "${SA_SKIP_RESTART:-0}" = "1" ]; then
        echo "  (not restarting services: SA_SKIP_RESTART=1)"
        return
    fi
    restart_service klipper; restart_service moonraker; restart_service KlipperScreen
}

# ── Uninstall / restore ──────────────────────────────────────────────────────
# --uninstall  takes out the autoloader: its files, its symlinks and ONLY the
#              marked lines it added to printer.cfg, moonraker.conf and
#              KlipperScreen.conf. Anything else you changed in them since stays.
# --restore    for a printer that will not start: also puts printer.cfg,
#              moonraker.conf, KlipperScreen.conf and KlipperScreen's screen.py
#              back EXACTLY as they were before the install (byte for byte,
#              from the restore point). Changes you made to them since are lost
#              -- the restore point is kept, so nothing else is.
case "${1:-}" in
--uninstall|--restore)
    MODE="${1#--}"
    st="$(print_state)"
    if [ "$st" = "printing" ] || [ "$st" = "paused" ]; then
        if [ "${SA_FORCE:-0}" != "1" ]; then
            stop "a print is ${st}. Finish or cancel it first (or SA_FORCE=1 if the printer is wedged)."
        fi
    fi
    echo "[$(echo "$MODE" | tr a-z A-Z)] Removing the autoloader..."
    RP="$(state_get restore_point)"
    remove_ours
    if [ "$MODE" = "restore" ]; then
        [ -n "$RP" ] || RP="$(ls -d "${RESTORE_ROOT}"/* 2>/dev/null | head -1)"
        restore_files "$RP" || echo "  (no restore point found -- removed the marked lines instead)"
    fi
    remove_our_lines
    rm -f "$STATE"
    restart_all
    echo ""
    echo "✓ Done. The autoloader is removed."
    [ -n "$RP" ] && echo "  The pre-install copies stay in ${RP}"
    echo "  The repository is still at ${INSTALL_PATH}; delete it with:  rm -rf ${INSTALL_PATH}"
    if grep -RqsE '_SA_LEDS_INIT_ALL' "${CONFIG_DIR}" --include='*.cfg' 2>/dev/null; then
        echo ""
        echo "  ⚠  Your toolchanger config still calls _SA_LEDS_INIT_ALL (a line you added"
        echo "     for the LEDs). Remove it, or every tool change will error:"
        grep -RlsE '_SA_LEDS_INIT_ALL' "${CONFIG_DIR}" --include='*.cfg' | sed 's/^/       /'
    fi
    exit 0
    ;;
esac

if [ "$EUID" -eq 0 ]; then echo "[ERROR] Do not run as root."; exit 1; fi

# ── Preflight: refuse anything that could leave the printer worse off ───────
# Nothing above this line changes the printer. Everything is checked first.
say "Checking the printer before changing anything..."
[ -d "${KLIPPER_PATH}/klippy/extras" ] || stop "Klipper not found at ${KLIPPER_PATH}. Install Klipper first (KIAUH, MainsailOS)."
[ -d "${MOONRAKER_PATH}/moonraker/components" ] || stop "Moonraker not found at ${MOONRAKER_PATH}. Install Moonraker first."
[ -f "${CONFIG_DIR}/printer.cfg" ] || stop "no printer.cfg in ${CONFIG_DIR}. Set SA_CONFIG_DIR if your config lives elsewhere."
[ -f "${KLIPPER_PATH}/lib/kconfiglib/kconfiglib.py" ] || stop "Klipper's kconfiglib is missing (${KLIPPER_PATH}/lib/kconfiglib). Update Klipper."
command -v git >/dev/null || stop "git is not installed."
command -v curl >/dev/null || stop "curl is not installed (sudo apt install curl)."
PRE_STATE="$(print_state)"
if [ "$PRE_STATE" = "printing" ] || [ "$PRE_STATE" = "paused" ]; then
    stop "a print is ${PRE_STATE}. Install when the printer is idle."
fi
PRE_KLIPPY="$(klippy_state)"
say "Klipper is '${PRE_KLIPPY}' before the install."
avail_kb="$(df -Pk "${HOME}" | awk 'NR==2 {print $4}')"
[ "${avail_kb:-0}" -gt 51200 ] || stop "less than 50 MB free in ${HOME}."

# ── Restore point ───────────────────────────────────────────────────────────
# Exact copies of every file of yours this installer may edit, taken before
# any of them is touched. `install.sh --restore` puts them back byte for byte.
# Kept from the FIRST install: re-running the installer does not replace the
# copies of your untouched originals with already-edited ones.
RP="$(state_get restore_point)"
if [ -z "$RP" ] || [ ! -d "$RP" ]; then
    RP="${RESTORE_ROOT}/$(date +%Y-%m-%d-%H%M%S)"
    mkdir -p "${RP}/files"
    : > "${RP}/edited.list"
    for f in "${CONFIG_DIR}/printer.cfg" "${MRCONF}" "${KSCONF}" "${KS_PATH}/screen.py"; do
        [ -f "$f" ] || continue
        mkdir -p "${RP}/files$(dirname "$f")"
        cp -a "$f" "${RP}/files${f}"
        echo "$f" >> "${RP}/edited.list"
    done
    git -C "${KS_PATH}" rev-parse HEAD > "${RP}/ks_head" 2>/dev/null || rm -f "${RP}/ks_head"
    # The versions the printer ran at install time -- what a bug
    # report needs, and what docs/INSTALL.md lists as confirmed.
    {
        echo "klipper:       $(git -C "${KLIPPER_PATH}" describe --tags --always 2>/dev/null)"
        echo "moonraker:     $(git -C "${MOONRAKER_PATH}" describe --tags --always 2>/dev/null)"
        echo "klipperscreen: $(git -C "${KS_PATH}" describe --tags --always 2>/dev/null)"
        echo "mainsail:      $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "${MAINSAIL_PATH}/release_info.json" 2>/dev/null)"
        echo "autoloader:    $(git -C "${INSTALL_PATH}" describe --tags --always 2>/dev/null)"
    } > "${RP}/versions.txt"
    state_set restore_point "\"${RP}\""
    state_set installed_at "\"$(date -Iseconds)\""
    say "Restore point: ${RP}"
else
    say "Restore point from the first install kept: ${RP}"
fi

# ── Pull latest ──────────────────────────────────────────────────────────────
# Fast-forward only, and never fatal: a checkout someone has edited, or a
# printer with no internet, installs what it already has rather than stopping.
PRE_HEAD="$(git -C "${INSTALL_PATH}" rev-parse HEAD 2>/dev/null || true)"
if [ "${SA_SKIP_PULL:-0}" = "1" ]; then
    say "Skipping git pull (SA_SKIP_PULL=1)."
else
    say "Fetching the latest version..."
    if pull_out="$(git -C "${INSTALL_PATH}" pull --ff-only 2>&1)"; then
        echo "${pull_out}" | sed 's/^/  /'
    else
        echo "${pull_out}" | sed 's/^/  /'
        say "Could not update the repository; installing the version already here."
    fi
fi

# ── menuconfig ───────────────────────────────────────────────────────────────
# Answers live with the user's config, not in the repo, so a re-run starts from
# what they chose last time and an update cannot overwrite them.
SA_ANSWERS="${CONFIG_DIR}/autoloader/.autoloader-config"
mkdir -p "${CONFIG_DIR}/autoloader"

SA_RUN_MENU=1
[ "${SA_NO_MENU:-}" = "1" ] && SA_RUN_MENU=0
[ -t 0 ] || SA_RUN_MENU=0

# Whether the user has answered before. Must be read BEFORE detect.py, which
# creates the file to hold its pre-filled answers -- after that, "the file
# exists" no longer means "someone chose these".
SA_HAD_ANSWERS=0
[ -f "${SA_ANSWERS}" ] && SA_HAD_ANSWERS=1

# Read the printer and pre-fill what can be read, so the menu is mostly
# confirming rather than typing. Never fatal: a printer it cannot read still
# gets a working menu, just with fewer answers filled in.
python3 "${INSTALL_PATH}/installer/detect.py"     --config-dir "${CONFIG_DIR}" --answers "${SA_ANSWERS}" || true

# The board's address for an unattended install: SA_MCU_UUID=1a2b3c4d5e6f
# (CAN) or SA_MCU_SERIAL=/dev/serial/by-id/... (USB). Same as typing it in
# the menu; the menu still opens on it when there is a terminal.
sa_set_answer() {   # sa_set_answer KEY VALUE
    local tmp
    tmp="$(mktemp)"
    grep -v "^CONFIG_$1=" "${SA_ANSWERS}" > "${tmp}" 2>/dev/null || true
    echo "CONFIG_$1=\"$2\"" >> "${tmp}"
    cat "${tmp}" > "${SA_ANSWERS}"
    rm -f "${tmp}"
}
if [ -n "${SA_MCU_UUID:-}" ]; then
    case "${SA_MCU_UUID}" in
        *[!0-9a-fA-F]*|"") stop "SA_MCU_UUID must be the board's hex UUID, like 1a2b3c4d5e6f (got '${SA_MCU_UUID}')." ;;
    esac
    sa_set_answer MCU_UUID "${SA_MCU_UUID}"
    say "Board address from SA_MCU_UUID: ${SA_MCU_UUID}"
fi
if [ -n "${SA_MCU_SERIAL:-}" ]; then
    sa_set_answer MCU_SERIAL "${SA_MCU_SERIAL}"
    say "Board address from SA_MCU_SERIAL: ${SA_MCU_SERIAL}"
fi

if [ "${SA_RUN_MENU}" = "1" ]; then
    echo ""
    echo "[INSTALL] Opening setup. This is the same menu Klipper uses to build"
    echo "          firmware, so it should look familiar."
    echo ""
    echo "            up / down     move                 Enter or Space  open / toggle"
    echo "            left or Esc   go back a level      ?               explain this line"
    echo "            /             search               Q               save and quit"
    echo ""
    printf "          Press Enter to start..."
    read -r _ || true
    srctree="${INSTALL_PATH}" KCONFIG_CONFIG="${SA_ANSWERS}" python3 "${KLIPPER_PATH}/lib/kconfiglib/menuconfig.py" "${INSTALL_PATH}/installer/Kconfig" || {
            echo "[INSTALL] Setup cancelled — nothing was changed." >&2
            exit 1
        }
else
    if [ "${SA_HAD_ANSWERS}" = "0" ]; then
        echo "[INSTALL] No terminal for the setup menu — using the defaults,"
        echo "          plus what was detected above. Re-run this from an"
        echo "          interactive shell to change them, or edit"
        echo "          ${SA_ANSWERS} by hand."
    else
        echo "[INSTALL] Using your saved answers in ${SA_ANSWERS}"
    fi
    # Complete the file: every answer it holds kept, every question it does
    # not answer filled in with the menu's default. detect.py has already
    # created it, so this runs whether or not it existed before. Generation
    # would not need it (kconfiglib applies defaults when it loads), but every
    # grep in this script reads an unanswered question as "no". The menu
    # writes a complete file on save, so both paths leave the same file behind.
    srctree="${INSTALL_PATH}" python3 -c "
import sys; sys.path.insert(0, '${KLIPPER_PATH}/lib/kconfiglib')
import kconfiglib
kc = kconfiglib.Kconfig('${INSTALL_PATH}/installer/Kconfig', warn=False)
kc.load_config('${SA_ANSWERS}')
kc.write_config('${SA_ANSWERS}')
" >/dev/null
fi

# Generation happens inside post_update.sh (below), which every update runs
# too, so the install and the update build the config exactly the same way.
#
# The hard stop: detect.py only warns while the menu is open, and an
# unbootable combination stays selectable, so --check refuses it here.
if ! python3 "${INSTALL_PATH}/installer/detect.py" --check --config-dir "${CONFIG_DIR}" --answers "${SA_ANSWERS}"; then
    exit 1   # detect.py has said why, and that nothing was changed
fi

# A file of the same name from another add-on would be silently replaced by
# our symlink -- and that add-on broken. Checked after the pull, so a file
# the update just added is checked too.
for src in "${INSTALL_PATH}"/klipper/extras/*.py "${INSTALL_PATH}/moonraker/sa_moonraker.py"; do
    case "$src" in
        */sa_moonraker.py) dst="${MOONRAKER_PATH}/moonraker/components/sa_moonraker.py" ;;
        *)                 dst="${KLIPPER_PATH}/klippy/extras/$(basename "$src")" ;;
    esac
    [ -e "$dst" ] || [ -L "$dst" ] || continue
    is_ours "$dst" && continue
    stop "${dst} already exists and is not this project's. Another add-on uses that name, and installing would replace it."
done

# ── From here on the printer changes. Any failure undoes this run. ──────────
# A snapshot of exactly what this run may change: your three config files,
# KlipperScreen's screen.py and the autoloader's own config directory. If
# anything below fails, the EXIT trap puts every one of them back and takes
# out what this run added -- so a failed install leaves the printer as it was,
# not half-installed.
WAS_INSTALLED=0
[ -L "${KLIPPER_PATH}/klippy/extras/autoloader.py" ] && WAS_INSTALLED=1
SNAP="${RESTORE_ROOT}/last-run"
rm -rf "${SNAP}"
mkdir -p "${SNAP}/files"
: > "${SNAP}/edited.list"
for f in "${CONFIG_DIR}/printer.cfg" "${MRCONF}" "${KSCONF}" "${KS_PATH}/screen.py"; do
    [ -f "$f" ] || continue
    mkdir -p "${SNAP}/files$(dirname "$f")"
    cp -a "$f" "${SNAP}/files${f}"
    echo "$f" >> "${SNAP}/edited.list"
done
if [ -d "${CONFIG_DIR}/autoloader" ]; then cp -a "${CONFIG_DIR}/autoloader" "${SNAP}/autoloader-config"; fi

rollback() {
    echo ""
    echo "[INSTALL] Putting the printer back the way it was before this run..."
    if [ "${WAS_INSTALLED}" = "0" ]; then
        local answers
        answers="$(mktemp)"
        cp -a "${SA_ANSWERS}" "${answers}" 2>/dev/null || true
        remove_ours
        # Keep the menu answers, so a second try starts from them.
        mkdir -p "${CONFIG_DIR}/autoloader"
        [ -s "${answers}" ] && cp -a "${answers}" "${SA_ANSWERS}"
        rm -f "${answers}"
    else
        if [ -d "${SNAP}/autoloader-config" ]; then cp -a "${SNAP}/autoloader-config/." "${CONFIG_DIR}/autoloader/"; fi
        # An upgrade: the code goes back to what was running too. --keep
        # refuses rather than overwrite a file you edited in the checkout.
        if [ -n "${PRE_HEAD}" ] && [ "$(git -C "${INSTALL_PATH}" rev-parse HEAD 2>/dev/null)" != "${PRE_HEAD}" ]; then
            git -C "${INSTALL_PATH}" reset -q --keep "${PRE_HEAD}" \
                && echo "  the autoloader is back at the version it was (${PRE_HEAD:0:7})"
        fi
    fi
    restore_files "${SNAP}" quiet
}
on_exit() {
    local rc=$?
    if [ "$rc" != "0" ] && [ "${CHANGED}" = "1" ] && [ "${ROLLED_BACK:-0}" = "0" ]; then
        ROLLED_BACK=1
        rollback || true
        echo ""
        echo "[INSTALL] Rolled back: your config files are as they were before this run."
        echo "          The reason it stopped is above. Nothing needs restarting."
    fi
}
trap on_exit EXIT
CHANGED=1

say "Linking the Klipper extras and the Moonraker component..."
for src in "${INSTALL_PATH}"/klipper/extras/*.py; do
    ln -sfn "$src" "${KLIPPER_PATH}/klippy/extras/$(basename "$src")"
done
ln -sfn "${INSTALL_PATH}/moonraker/sa_moonraker.py" "${MOONRAKER_PATH}/moonraker/components/sa_moonraker.py"

say "Running post_update.sh (copies the screens and builds your config)..."
SA_REPO="${INSTALL_PATH}" SA_CONFIG="${CONFIG_DIR}" SA_KS_PATH="${KS_PATH}" \
    bash "${INSTALL_PATH}/post_update.sh"

# ── KlipperScreen's own add-on loader ──────────────────────────────────────
# Current KlipperScreen (upstream PR #1770) has its own startup hook, gated
# behind `enable_addons` in [main], default False, because it runs code
# KlipperScreen did not write.
#
# ASKED, never assumed. Turning it on means "run this project's Python inside
# KlipperScreen at boot", a decision upstream leaves to the operator. A no
# costs only that the touchscreen will not follow a guide opened in Mainsail
# until an autoloader panel has been opened once; everything else works.
#
# SA_KS_ADDONS=yes|no answers it unattended. No terminal means NO -- a piped
# install must never quietly enable third-party code execution.
KS_CONF="${CONFIG_DIR}/KlipperScreen.conf"
# The answer IS the exit code, and 1 and 2 are answers, not failures. Called
# bare under `set -e`, either one would end the install here;
# `|| KS_ADDON_STATE=$?` keeps set -e from seeing it.
KS_ADDON_STATE=0
bash "${INSTALL_PATH}/scripts/ks_addons_state.sh" "${KS_PATH}" "${KS_CONF}" \
    || KS_ADDON_STATE=$?

if [ "${KS_ADDON_STATE}" = "1" ]; then
    echo ""
    echo "[INSTALL] KlipperScreen has its own add-on loader, and it is OFF."
    echo ""
    echo "          Turning it on lets sa_autoloader run at KlipperScreen"
    echo "          startup, so the touchscreen follows a calibration guide"
    echo "          opened in Mainsail without you opening a panel first."
    echo ""
    echo "          It also means KlipperScreen runs this project's Python at"
    echo "          boot. That is why KlipperScreen ships it off by default,"
    echo "          and why this asks rather than setting it for you."
    echo ""
    echo "          Everything else works without it."
    echo ""
    case "${SA_KS_ADDONS:-}" in
        yes|y) KS_ANS="y"; echo "          SA_KS_ADDONS=yes" ;;
        no|n)  KS_ANS="n"; echo "          SA_KS_ADDONS=no" ;;
        "")
            if [ -t 0 ]; then
                printf "          Enable KlipperScreen add-ons? [y/N]: "
                read -r KS_ANS
            else
                KS_ANS="n"
                echo "          (not a terminal — leaving it off; set SA_KS_ADDONS to choose)"
            fi
            ;;
        *)
            echo "[ERROR] SA_KS_ADDONS must be yes or no (got '${SA_KS_ADDONS}')." >&2
            exit 1
            ;;
    esac

    case "${KS_ANS}" in
        y|Y)
            # Written the way KlipperScreen reads it: below its auto-generated
            # block, every line without the `#~#` prefix is dropped, so a plain
            # `[main] enable_addons: True` appended to the file enables nothing.
            # ks_addons_flag.py places it where KlipperScreen will read it.
            printf "          "
            python3 "${INSTALL_PATH}/scripts/ks_addons_flag.py" "${KS_CONF}" set
            state_set enable_addons_set true   # so uninstall turns it back off
            echo "          enabled — restart KlipperScreen for it to take effect"
            ;;
        *)
            echo "          left off. sa_autoloader will not run at startup."
            echo "          Turn it on later in Settings > Enable Add-ons, or add"
            echo "          'enable_addons: True' under [main] in KlipperScreen.conf."
            ;;
    esac
elif [ "${KS_ADDON_STATE}" = "0" ]; then
    echo "[INSTALL] KlipperScreen add-ons already enabled."
fi

# ── user.cfg ─────────────────────────────────────────────────────────────────
# The file the user edits. Not in the repo, so no update can reach it, and
# autoloader.cfg includes it last so anything here overrides parameters.cfg.
#
# Re-running this installer must never quietly discard it: a user who moved
# tuned values here to protect them from post_update.sh would lose exactly the
# thing they were protecting.
USER_CFG="${CONFIG_DIR}/autoloader/user.cfg"
mkdir -p "${CONFIG_DIR}/autoloader"

# ── put back what an uninstall set aside ─────────────────────────────────────
# Uninstall keeps calibration, settings and the LED config in
# ~/autoloader-config-backup-*, and a reinstall puts them back. Restored
# automatically rather than offered: variables.cfg is a measurement of the
# machine, which has not changed between an uninstall and the reinstall that
# follows it, and it is trivially undone (delete the file and recalibrate)
# whereas losing it costs hours of calibration.
#
# Only ever fills in what is MISSING. Anything already present wins, so this
# cannot overwrite a config the user has just built deliberately.
SA_BACKUP="$(ls -d "${HOME}"/autoloader-config-backup-* 2>/dev/null | tail -1)"
if [ -n "${SA_BACKUP}" ] && [ -d "${SA_BACKUP}" ]; then
    SA_RESTORED=""
    if [ -f "${SA_BACKUP}/variables.cfg" ] && \
       [ ! -f "${CONFIG_DIR}/autoloader/variables.cfg" ]; then
        cp -a "${SA_BACKUP}/variables.cfg" "${CONFIG_DIR}/autoloader/"
        SA_RESTORED="${SA_RESTORED} variables.cfg"
    fi
    if [ -f "${SA_BACKUP}/user.cfg" ] && [ ! -f "${USER_CFG}" ]; then
        cp -a "${SA_BACKUP}/user.cfg" "${USER_CFG}"
        SA_RESTORED="${SA_RESTORED} user.cfg"
    fi
    if [ -d "${SA_BACKUP}/leds" ] && \
       [ -z "$(ls -A "${CONFIG_DIR}/autoloader/leds" 2>/dev/null)" ]; then
        mkdir -p "${CONFIG_DIR}/autoloader/leds"
        cp -a "${SA_BACKUP}/leds/." "${CONFIG_DIR}/autoloader/leds/" 2>/dev/null
        SA_RESTORED="${SA_RESTORED} leds/"
    fi
    if [ -n "${SA_RESTORED}" ]; then
        echo "[INSTALL] Put back from your last uninstall:${SA_RESTORED}"
        echo "          (calibration and settings — the originals are still in"
        echo "           ${SA_BACKUP})"
        if [ -f "${CONFIG_DIR}/autoloader/variables.cfg" ]; then
            echo "          $(grep -c '=' "${CONFIG_DIR}/autoloader/variables.cfg" 2>/dev/null) calibrated value(s) restored."
        fi
    fi
fi

sa_write_user_cfg() {
    cat > "$1" <<'USEREOF'
# Autoloader: your settings
#
# This file is yours. No update ever writes to it, and it is read last, so a
# value here overrides the same value in parameters.cfg or macros.cfg.
#
# To change a setting, copy its line from parameters.cfg to here, under the
# same section header, then FIRMWARE_RESTART:
#
#   [autoloader]
#   feed_speed: 45
#   load_park_x: 150
#
# The touchscreen's CONFIG page and SA_SET_CONFIG change some settings at
# once, and write the same lines here.
#
# Calibration results are not kept here: the calibration guide saves them in
# variables.cfg.

# >>> SA-BLOCK: leds
# ── Toolhead status LEDs, off by default ─────────────────────────────────────
# Nothing in the autoloader needs them. Read docs/LEDS.md first. The
# installer's LED question sets them up for you; by hand:
#
#   1. cp ~/printer_data/config/autoloader/examples/leds_core.cfg ~/printer_data/config/autoloader/leds/
#   2. In that copy, set the chain names and LED indexes in _sa_led_vars to
#      match your toolheads. The values shipped are only an example.
#   3. Uncomment the include below, then restart Klipper.
#
# examples/leds_status.cfg adds STATUS_* macros that the stock Voron
# stealthburner_leds.cfg also defines, and two macros with one name stop
# Klipper from starting. Copy it into leds/ only if this finds nothing:
#
#   grep -rli --exclude-dir=autoloader "gcode_macro status_ready" ~/printer_data/config/
#
#[include leds/*.cfg]
# <<< SA-BLOCK: leds
USEREOF
}

if [ ! -f "${USER_CFG}" ]; then
    echo "[INSTALL] Creating ${USER_CFG}"
    sa_write_user_cfg "${USER_CFG}"
else
    echo ""
    echo "[INSTALL] ${USER_CFG} already exists."
    echo "          It may hold settings that override parameters.cfg."
    if grep -qE '^[[:space:]]*canbus_uuid' "${USER_CFG}" 2>/dev/null; then
        echo ""
        echo "          NOTE: it contains a canbus_uuid. If that is the only"
        echo "          place your board's UUID is written, overwriting will"
        echo "          stop Klipper starting until you put it back. A backup"
        echo "          is taken either way."
    fi
    echo ""
    echo "            k) Keep it as it is                      (default, safe)"
    echo "            u) Upgrade — append only blocks it is missing, change nothing else"
    echo "            o) Overwrite — back the current one up first"
    echo ""
    # SA_USER_CFG=keep|upgrade|overwrite answers this without a prompt, for an
    # unattended install. Otherwise ask, and when there is no terminal to ask
    # at, default to Keep -- a piped or scripted run must never destroy
    # settings by falling through a prompt nobody was there to answer.
    case "${SA_USER_CFG:-}" in
        keep|k)      SA_CHOICE="k"; echo "          SA_USER_CFG=keep" ;;
        upgrade|u)   SA_CHOICE="u"; echo "          SA_USER_CFG=upgrade" ;;
        overwrite|o) SA_CHOICE="o"; echo "          SA_USER_CFG=overwrite" ;;
        "")
            if [ -t 0 ]; then
                printf "          Choice [k/u/o]: "
                read -r SA_CHOICE
            else
                SA_CHOICE="k"
                echo "          (not a terminal — keeping it; set SA_USER_CFG to choose)"
            fi
            ;;
        *)
            echo "[ERROR] SA_USER_CFG must be keep, upgrade or overwrite (got '${SA_USER_CFG}')." >&2
            exit 1
            ;;
    esac

    case "${SA_CHOICE}" in
        o|O)
            # .bkp: the suffix Mainsail's "Hide backup files" hides.
            SA_BAK="${USER_CFG}.$(date +%Y-%m-%d-%H%M%S).bkp"
            cp -a "${USER_CFG}" "${SA_BAK}"
            sa_write_user_cfg "${USER_CFG}"
            echo "[INSTALL] Overwrote it. Your previous file: ${SA_BAK}"
            ;;
        u|U)
            SA_TMP="$(mktemp)"
            sa_write_user_cfg "${SA_TMP}"
            SA_ADDED=0
            # Each template section is fenced by a stable marker. Append only
            # the ones this file has never seen; never remove, never reorder,
            # never touch a line the user wrote.
            for blk in $(grep -oE '^# >>> SA-BLOCK: [a-z0-9_]+' "${SA_TMP}" | awk '{print $4}'); do
                if ! grep -q "^# >>> SA-BLOCK: ${blk}\$" "${USER_CFG}"; then
                    {
                        echo ""
                        echo "# ── added by install.sh on $(date +%Y-%m-%d) ──"
                        sed -n "/^# >>> SA-BLOCK: ${blk}\$/,/^# <<< SA-BLOCK: ${blk}\$/p" "${SA_TMP}"
                    } >> "${USER_CFG}"
                    echo "[INSTALL]   appended new block: ${blk}"
                    SA_ADDED=$((SA_ADDED + 1))
                fi
            done
            rm -f "${SA_TMP}"
            [ "${SA_ADDED}" = "0" ] && echo "[INSTALL]   already up to date — nothing appended."
            ;;
        *)
            echo "[INSTALL] Keeping it unchanged."
            ;;
    esac
fi

# ── LEDs ─────────────────────────────────────────────────────────────────────
# The example is split in two on purpose. leds_core.cfg is entirely namespaced
# and cannot collide with anything; leds_status.cfg holds the ten STATUS_*
# macros that share names with the stock stealthburner_leds.cfg. Copying only
# core is what makes "keep my existing LEDs" actually safe -- warning about the
# collision but then installing the colliding macros anyway would be worse than
# not offering the option.
sa_answer() {
    # grep + cut, deliberately not a sed regex: a BRE with quotes and a capture
    # group loses its backreference through this many layers of quoting, and
    # a sed substitution with an empty replacement still matches and prints,
    # so the failure is silent and blanks the very settings it should fill in.
    grep -m1 "^CONFIG_$1=" "${SA_ANSWERS}" 2>/dev/null |
        cut -d= -f2- |
        sed 's/^"//; s/"$//'
}

SA_LED_MODE="none"
if grep -q '^CONFIG_LEDS_FULL=y' "${SA_ANSWERS}" 2>/dev/null; then
    SA_LED_MODE="full"
elif grep -q '^CONFIG_LEDS_FILAMENT_ONLY=y' "${SA_ANSWERS}" 2>/dev/null; then
    SA_LED_MODE="core"
fi

if [ "${SA_LED_MODE}" != "none" ]; then
    SA_LED_DIR="${CONFIG_DIR}/autoloader/leds"
    SA_EX="${CONFIG_DIR}/autoloader/examples"
    mkdir -p "${SA_LED_DIR}"

    # The copy that holds _sa_led_vars. leds.cfg is the single file older
    # installs copied; it is used when there is no leds_core.cfg beside it.
    SA_LED_CFG="${SA_LED_DIR}/leds_core.cfg"
    if [ ! -f "${SA_LED_CFG}" ] && [ -f "${SA_LED_DIR}/leds.cfg" ]; then
        SA_LED_CFG="${SA_LED_DIR}/leds.cfg"
    fi
    if [ -f "${SA_LED_CFG}" ]; then
        echo "[INSTALL] Keeping your existing LED config: ${SA_LED_CFG}"
    else
        cp "${SA_EX}/leds_core.cfg" "${SA_LED_CFG}"
        echo "[INSTALL] Installed LED config: leds_core.cfg"
    fi

    # The four LED answers go into _sa_led_vars in that copy: the one place
    # every LED macro and sa_led_animator read them from. detect.py started
    # the menu from this same file, so a line changes only when its answer
    # was changed in the menu.
    for pair in \
            "led_prefix:LED_CHAIN_PREFIX" \
            "led_suffix:LED_CHAIN_SUFFIX" \
            "logo_idx:LED_LOGO_INDEX" \
            "nozzle_idx:LED_NOZZLE_INDEXES"; do
        var="${pair%%:*}"; key="${pair##*:}"
        # Unanswered is skipped; empty is an answer (a chain with no suffix).
        grep -q "^CONFIG_${key}=" "${SA_ANSWERS}" 2>/dev/null || continue
        val=$(sa_answer "${key}")
        case "${var}" in
            *_idx) allowed='0-9, ' ;;
            *)     allowed='A-Za-z0-9_.-' ;;
        esac
        case "${val}" in
            *[!${allowed}]*)
                echo "[INSTALL]   ${key} \"${val}\" has characters a chain name or LED index cannot; ${var} left as it is."
                continue ;;
        esac
        if [ -z "${val}" ] && [ "${var%_idx}" != "${var}" ]; then
            echo "[INSTALL]   ${key} is empty; ${var} left as it is."
            continue
        fi
        if ! grep -q "^variable_${var}:" "${SA_LED_CFG}"; then
            echo "[INSTALL]   ${SA_LED_CFG} has no variable_${var} line; add it to _sa_led_vars by hand."
            continue
        fi
        line="variable_${var}: \"${val}\""
        if ! grep -qxF "${line}" "${SA_LED_CFG}"; then
            sed -i "s|^variable_${var}:.*|${line}|" "${SA_LED_CFG}"
            echo "[INSTALL]   _sa_led_vars ${line}"
        fi
    done

    # Not beside a copy that already defines the STATUS_* macros (the single
    # leds.cfg did): the same command twice stops Klipper from starting.
    if [ "${SA_LED_MODE}" = "full" ] && [ ! -f "${SA_LED_DIR}/leds_status.cfg" ]; then
        if grep -qi '^\[gcode_macro status_ready\]' "${SA_LED_CFG}"; then
            echo "[INSTALL] ${SA_LED_CFG} already has the STATUS_* macros; leds_status.cfg not added."
        else
            cp "${SA_EX}/leds_status.cfg" "${SA_LED_DIR}/"
            echo "[INSTALL] Installed LED config: leds_status.cfg (STATUS_* macros)"
        fi
    fi

    if [ -f "${USER_CFG}" ]; then
        sed -i 's|^#\[include leds/\*\.cfg\]|[include leds/*.cfg]|' "${USER_CFG}"
    fi
    echo "[INSTALL] LEDs enabled. To check which LED is which index, run"
    echo "          _SA_LED_TEST_TOOL TOOL=0 — see docs/LEDS.md."
fi

# ── printer.cfg include ──────────────────────────────────────────────────────
# Between two marker lines, above Klipper's SAVE_CONFIG block (Klipper rewrites
# everything below that line, so an include there would vanish on the next
# save). Uninstall takes out exactly these lines and nothing else.
#
# NOT added while the board's address is still CHANGE_ME. Klipper refuses to
# start on an MCU it cannot reach -- the whole printer, not just the
# autoloader. Without the include the printer starts exactly as before, and
# running the installer again once the address is known adds it.
PCFG="${CONFIG_DIR}/printer.cfg"
PCFG_PENDING=""
if grep -qE '^(canbus_uuid|serial):.*CHANGE_ME' "${CONFIG_DIR}/autoloader/hardware.cfg" 2>/dev/null \
        && ! grep -qE '^[[:space:]]*(canbus_uuid|serial):' "${CONFIG_DIR}/autoloader/user.cfg" 2>/dev/null; then
    PCFG_PENDING="address"
elif ! grep -q '^CONFIG_WRITE_PRINTER_CFG_INCLUDE=y' "${SA_ANSWERS}" 2>/dev/null; then
    PCFG_PENDING="you said no"
fi
if grep -qE '^[[:space:]]*\[include autoloader/autoloader\.cfg\]' "${PCFG}"; then
    say "printer.cfg already includes the autoloader."
elif [ -z "${PCFG_PENDING}" ]; then
    conf_edit add "${PCFG}" include "${PCFG_INCLUDE}" --before '^#\*# <-+ SAVE_CONFIG -+>' >/dev/null
    say "Added ${PCFG_INCLUDE} to printer.cfg"
fi

# ── Moonraker: the component, and the Update button ─────────────────────────
# One marked block in moonraker.conf. [sa_moonraker] loads the component that
# serves the panels and keeps the installed files in step after each update.
# [update_manager autoloader] is the Update button in Mainsail/Fluidd. Either
# is left out when your config already has it.
# Our own block comes out first, so what is left is what YOU have.
[ -f "${MRCONF}" ] && { conf_edit has "${MRCONF}" moonraker && conf_edit remove "${MRCONF}" moonraker >/dev/null || true; }
MR_BLOCK=""
mr_has() { grep -RqsE "^\[$1\]" "${CONFIG_DIR}" --include='*.conf'; }
mr_has 'sa_moonraker' || MR_BLOCK="[sa_moonraker]
"
if grep -qE '^# CONFIG_REGISTER_UPDATE_MANAGER is not set|^CONFIG_REGISTER_UPDATE_MANAGER=n' "${SA_ANSWERS}" 2>/dev/null; then
    say "Not adding the Update Manager entry (you said no)."
    mr_has 'update_manager autoloader' && \
        say "  (an [update_manager autoloader] section is already in your Moonraker config; it was left alone)"
elif ! mr_has 'update_manager autoloader'; then
    MR_BLOCK="${MR_BLOCK}
[update_manager autoloader]
type: git_repo
path: ${INSTALL_PATH}
origin: $(git -C "${INSTALL_PATH}" remote get-url origin 2>/dev/null || echo https://github.com/Cstm3DBldr/autoloader.git)
primary_branch: main
managed_services: klipper moonraker
"
fi
if [ -f "${MRCONF}" ] && [ -n "${MR_BLOCK}" ]; then
    conf_edit add "${MRCONF}" moonraker "${MR_BLOCK}" >/dev/null
    say "Added the autoloader's section(s) to moonraker.conf"
elif [ ! -f "${MRCONF}" ]; then
    say "No moonraker.conf at ${MRCONF}; add [sa_moonraker] to your Moonraker config yourself."
fi
# An update-manager file older versions wrote; Moonraker never reads it.
rm -f "${HOME}/.moonraker/config/update_manager/autoloader.ini"

# ── KlipperScreen menu ───────────────────────────────────────────────────────
# KlipperScreen reads only KlipperScreen.conf, so the shipped menu file needs
# an include -- placed above KlipperScreen's own auto-generated block, which it
# rewrites and below which it drops anything it did not write.
if [ -f "${KSCONF}" ]; then
    if grep -qE '^\[menu __main autoloader\]|^\[include sa_klipperscreen\.conf\]' "${KSCONF}"; then
        say "KlipperScreen already has the Autoloader menu."
    else
        conf_edit add "${KSCONF}" klipperscreen "[include sa_klipperscreen.conf]" \
            --before '^#~# --- Do not edit below this line' >/dev/null
        say "Added the Autoloader menu to KlipperScreen.conf"
    fi
elif [ -d "${KS_PATH}" ]; then
    say "No KlipperScreen.conf at ${KSCONF}; add  [include sa_klipperscreen.conf]  to yours."
fi

# ── Mainsail panel ───────────────────────────────────────────────────────────
# A runtime plugin: one file Mainsail loads, registered in Moonraker's
# database. Only where the Mainsail build knows about custom panels; an older
# one is left exactly as it was, and the touchscreen does everything anyway.
if ms_out="$(MS_PLUGIN install)"; then
    say "${ms_out} (reload Mainsail to see it)."
else
    case $? in
        2) say "This Mainsail has no custom-panel support; skipping the web panel." ;;
        *) say "Web panel not installed: ${ms_out}" ;;
    esac
fi

# ── Restart and check ────────────────────────────────────────────────────────
# Through Moonraker, so no sudo password is needed. Never while a heater is on
# or a nozzle is hot: a toolhead board shuts itself down when Klipper goes
# away under a live heater, and then needs a FIRMWARE_RESTART.
#
# Then the check that makes this safe to run on a working printer: if Klipper
# was running before the install and will not start after it, the install is
# undone and Klipper restarted on the config it had -- the printer is left as
# it was, with the reason on screen.
RESTARTED=0
if [ "${SA_SKIP_RESTART:-0}" = "1" ]; then
    say "Not restarting (SA_SKIP_RESTART=1)."
elif ! grep -q '^CONFIG_RESTART_SERVICES=y' "${SA_ANSWERS}" 2>/dev/null; then
    say "Not restarting (you said no). Restart Klipper, Moonraker and KlipperScreen when ready."
elif [ "${PRE_KLIPPY}" = "ready" ] && ! why="$(python3 "${INSTALL_PATH}/scripts/can_restart.py" 2>&1)"; then
    say "Not restarting: ${why}"
    say "  Restart Klipper, Moonraker and KlipperScreen once it has cooled."
else
    # Klipper first, and checked before anything else restarts, so the check
    # runs against a Moonraker that is up the whole time.
    say "Restarting Klipper (up to two minutes)..."
    restart_service klipper
    if [ "${PRE_KLIPPY}" = "ready" ] && ! klippy_left_ready 15; then
        say "Klipper did not restart (Moonraker refused the request)."
        say "  Restart Klipper, Moonraker and KlipperScreen yourself to load the autoloader."
    else
        RESTARTED=1
        POST_KLIPPY="$(wait_klippy 120)"
        if [ "${POST_KLIPPY}" = "ready" ]; then
            # Only claim the autoloader when printer.cfg includes it. Without
            # the include (no board address yet, or the user said no) Klipper
            # is running exactly the config it had.
            if grep -qE '^[[:space:]]*\[include autoloader/autoloader\.cfg\]' "${PCFG}"; then
                say "Klipper is running with the autoloader."
            else
                say "Klipper restarted and is ready, on your config as it was:"
                say "  the autoloader loads once printer.cfg includes it (see below)."
            fi
        elif [ "${PRE_KLIPPY}" = "ready" ]; then
            why="$(klippy_message)"
            echo ""
            echo "Klipper was running before the install and is '${POST_KLIPPY}' after it:"
            echo "${why}" | sed 's/^/    /'
            ROLLED_BACK=1
            rollback
            restart_service klipper
            klippy_left_ready 15 >/dev/null || true
            echo ""
            echo "[INSTALL] Undone, and Klipper restarted on your original config: it is '$(wait_klippy 120)'."
            echo "          Nothing of the autoloader is installed. Please open an issue with"
            echo "          the message above: https://github.com/Cstm3DBldr/autoloader/issues"
            exit 1
        else
            say "Klipper is '${POST_KLIPPY}'. It was '${PRE_KLIPPY}' before the install too:"
            why="$(klippy_message)"
            [ -n "${why}" ] && echo "${why}" | sed 's/^/    /'
        fi
        say "Restarting Moonraker and KlipperScreen..."
        restart_service moonraker
        sleep 5
        for i in $(seq 1 30); do
            curl -s -m 3 "${MOONRAKER_URL}/server/info" >/dev/null 2>&1 && break
            sleep 2
        done
        restart_service KlipperScreen
    fi
fi

# Done: from here a failure is a message, not a reason to undo the install.
CHANGED=0
state_set installed_rev "\"$(git -C "${INSTALL_PATH}" rev-parse HEAD 2>/dev/null)\""

echo
echo "✓ Install complete."
echo "  • Undo it any time:            ${INSTALL_PATH}/install.sh --uninstall"
echo "  • Printer will not start?      ${INSTALL_PATH}/install.sh --restore"
echo "  • Your original files are in   ${RP}"
if [ "${RESTARTED}" = "0" ]; then
    echo "  • Restart Klipper, Moonraker and KlipperScreen to load it."
fi
if [ "${PCFG_PENDING}" = "you said no" ]; then
    echo "  • Add this line to printer.cfg, above any #*# lines, then restart Klipper:"
    echo "        ${PCFG_INCLUDE}"
fi

# ── toolchange LED hook: printed, never written ──────────────────────────────
# As the menu's help text promises, this PRINTS the line rather than editing
# the toolchanger config: on a klipper-toolchanger-easy install that file is a
# symlink into that project's git checkout, and editing it would break their
# next update. The question only exists when LEDs are on (Kconfig: depends on
# !LEDS_NONE), which is also the only case where the macro it calls exists.
if grep -q '^CONFIG_ADD_TOOLCHANGE_LED_HOOK=y' "${SA_ANSWERS}" 2>/dev/null; then
    # -R, not -r: the toolchanger config is often a symlink into another
    # project's checkout, and -r does not follow symlinks it meets.
    SA_TC_CFG=$(grep -RlE '^\[toolchanger\]' "${CONFIG_DIR}" --include='*.cfg' 2>/dev/null \
        | head -1 || true)
    if [ -n "${SA_TC_CFG}" ] && grep -q '_SA_LEDS_INIT_ALL' "${SA_TC_CFG}" 2>/dev/null; then
        echo "  • Toolchange LED hook already present in ${SA_TC_CFG}"
    else
        echo "  • For the LEDs to follow toolchanges, add this as the LAST line of"
        echo "    after_change_gcode in your [toolchanger] section"
        if [ -n "${SA_TC_CFG}" ]; then
            echo "    (found in ${SA_TC_CFG}):"
        else
            echo "    (no [toolchanger] section found under ${CONFIG_DIR}):"
        fi
        echo "        _SA_LEDS_INIT_ALL ACTIVE={tool.tool_number}"
        echo "    Indent it to match the lines above it, then restart Klipper."
    fi
fi

# ── the board's address, if it is not known yet ─────────────────────────────
# The include was held back above, so the printer runs exactly as before.
# Checks the GENERATED file, not the answers: detect.py only writes MCU_UUID
# when it found one, so on a first install CHANGE_ME arrives from the Kconfig
# default at generate time, and the file is what Klipper would read.
if [ "${PCFG_PENDING}" = "address" ]; then
    echo ""
    echo "  ⚠  ONE STEP LEFT: the autoloader board's address is not set yet."
    echo "     Your printer runs exactly as before until it is; printer.cfg was"
    echo "     not changed."
    echo ""
    if grep -qE '^canbus_uuid:' "${CONFIG_DIR}/autoloader/hardware.cfg" 2>/dev/null; then
        echo "       1. Power the printer off and on (a running board does not answer)."
        echo "       2. Run:  ~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0"
        echo "       3. It prints a line like  canbus_uuid=1a2b3c4d5e6f  for each board"
        echo "          that is not in your config yet."
    else
        echo "       1. Unplug the autoloader board's USB cable and run:  ls /dev/serial/by-id/"
        echo "       2. Plug it back in and run the same command again."
        echo "       3. The new line is the board: /dev/serial/by-id/<that line>"
    fi
    echo "       4. Run the installer again:  ${INSTALL_PATH}/install.sh"
    echo "          It keeps your answers. Enter the address under"
    echo "          \"2. The autoloader board\" and it adds the printer.cfg line."
    echo ""
fi
