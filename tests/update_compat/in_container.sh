#!/bin/bash
# Runs INSIDE the test container (see run.ps1 / run.sh, which start it).
#
#   /repo     the autoloader working tree, read-only (the candidate under test)
#   /cache    a docker volume: upstream clones, venvs, MCU dictionaries
#   /results  where every log and the summary land (bind-mounted to the PC)
#
# Usage: in_container.sh [stage ...]      default: all
#   setup      clone/fetch upstream, check out every pinned version
#   dicts      compile MCU firmware for each pinned version, keep klipper.dict
#   klipper    run the Klipper scenarios (scenarios.json)
#   moonraker  start each Moonraker against a running Klipper, hit our endpoints
#   ks         drive the autoloader KlipperScreen panels under Xvfb
#   scripts    patch_klipperscreen.sh / ks_addons_state.sh on both KlipperScreens
#   all        every stage, in that order
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
source <(sed 's/\r$//' "$HERE/versions.env")

CACHE=/cache
SRC=$CACHE/src
WT=$CACHE/wt
DICTS=$CACHE/dicts
VENVS=$CACHE/venv
WORK=/work
RESULTS=${RESULTS:-/results}
JOBS=$(nproc)

mkdir -p "$SRC" "$WT" "$DICTS" "$VENVS" "$WORK" "$RESULTS"

log() { printf '\n=== %s\n' "$*"; }
die() { printf '\nFATAL: %s\n' "$*" >&2; exit 1; }

# ── sources ──────────────────────────────────────────────────────────────────
clone_or_fetch() {   # name url
    local d="$SRC/$1"
    if [ -d "$d/.git" ] || [ -f "$d/HEAD" ]; then
        git -C "$d" fetch -q --tags origin || die "fetch $1"
    else
        git clone -q --no-checkout "$2" "$d" || die "clone $1"
    fi
}

worktree() {   # repo rev -> prints path
    local repo="$1" rev="$2" d="$WT/$1-${2:0:12}"
    if [ ! -d "$d" ]; then
        git -C "$SRC/$repo" worktree add -q --detach "$d" "$rev" >/dev/null 2>&1 \
            || die "worktree $repo $rev"
    fi
    echo "$d"
}

stage_setup() {
    log "setup: upstream sources"
    git config --global advice.detachedHead false
    git config --global core.autocrlf false
    clone_or_fetch klipper "$KLIPPER_URL"
    clone_or_fetch klipper-toolchanger "$TOOLCHANGER_URL"
    clone_or_fetch moonraker "$MOONRAKER_URL"
    clone_or_fetch KlipperScreen "$KS_URL"
    clone_or_fetch autoloader-origin https://github.com/Cstm3DBldr/autoloader.git
    for r in "$KLIPPER_CURRENT" "$KLIPPER_TARGET" "$KLIPPER_MASTER" \
             "$FW_MCU" "$FW_ET0_3" "$FW_ET4_5" "$FW_AUTOLOADER"; do
        worktree klipper "$r" >/dev/null
    done
    for r in "$TOOLCHANGER_CURRENT" "$TOOLCHANGER_TARGET"; do worktree klipper-toolchanger "$r" >/dev/null; done
    for r in "$MOONRAKER_CURRENT" "$MOONRAKER_TARGET"; do worktree moonraker "$r" >/dev/null; done
    for r in "$KS_CURRENT" "$KS_TARGET"; do worktree KlipperScreen "$r" >/dev/null; done

    prepare_trees
}

prepare_trees() {
    log "autoloader trees"
    # Baseline = what the Voron runs now (origin/printer-dev); candidate = the
    # mounted working tree. Both copied with LF endings: the PC checkout is
    # CRLF, which bash and some parsers do not forgive.
    rm -rf "$WORK/autoloader-candidate" "$WORK/autoloader-baseline"
    rsync -a --exclude .git --exclude tests/update_compat/.cache \
          --exclude tests/update_compat/results --exclude node_modules \
          /repo/ "$WORK/autoloader-candidate/"
    git -C "$SRC/autoloader-origin" archive origin/printer-dev \
        | (mkdir -p "$WORK/autoloader-baseline" && tar -x -C "$WORK/autoloader-baseline")
    git -C "$SRC/autoloader-origin" rev-parse origin/printer-dev > "$WORK/autoloader-baseline/.rev"
    for t in candidate baseline; do
        grep -rlI $'\r' "$WORK/autoloader-$t" 2>/dev/null | xargs -r sed -i 's/\r$//'
    done
    echo "baseline = origin/printer-dev $(cat "$WORK/autoloader-baseline/.rev")"
}

# ── venvs ────────────────────────────────────────────────────────────────────
venv_for() {   # name requirements-file [more requirements files] -> venv path
    local name="$1" req="$2"; shift 2
    local key; key="$(cat "$req" "$@" 2>/dev/null | sha1sum | cut -c1-10)"
    local v="$VENVS/$name-$key"
    if [ ! -x "$v/bin/python" ]; then
        python3 -m venv ${VENV_FLAGS:-} "$v" >/dev/null || die "venv $name"
        "$v/bin/pip" install -q --upgrade "pip<24.1" "setuptools<70" wheel >/dev/null 2>&1
        for r in "$req" "$@"; do
            "$v/bin/pip" install -q -r "$r" >> "$v.pip.log" 2>&1 \
                || { tail -20 "$v.pip.log"; rm -rf "$v"; die "pip install -r $r for $name"; }
        done
    fi
    echo "$v"
}

# ── MCU dictionaries ─────────────────────────────────────────────────────────
build_dict() {   # rev profile -> prints dict path
    local rev="$1" prof="$2" out="$DICTS/${1:0:12}-$2.dict"
    if [ ! -s "$out" ]; then
        local d; d="$(worktree klipper "$rev")"
        ( cd "$d" && make -s clean >/dev/null 2>&1; rm -f .config
          cp "$HERE/mcu/$prof.config" .config
          make -s olddefconfig >/dev/null 2>&1
          make -s -j"$JOBS" > "$DICTS/${1:0:12}-$2.build.log" 2>&1 ) \
            || { tail -30 "$DICTS/${1:0:12}-$2.build.log"; die "firmware build $rev $prof"; }
        cp "$d/out/klipper.dict" "$out"
        cp "$d/.config" "$DICTS/${1:0:12}-$2.config"
    fi
    echo "$out"
}

stage_dicts() {
    log "dicts: firmware as flashed on the Voron"
    build_dict "$FW_MCU" manta_m8p_h723
    build_dict "$FW_ET0_3" ebb36_g0b1
    build_dict "$FW_ET4_5" ebb36_g0b1
    build_dict "$FW_AUTOLOADER" mmb_can_g0b1
    for rev in "$KLIPPER_TARGET" "$KLIPPER_MASTER"; do
        log "dicts: firmware reflashed to ${rev:0:12}"
        for p in manta_m8p_h723 ebb36_g0b1 mmb_can_g0b1; do build_dict "$rev" "$p"; done
    done
    python3 "$HERE/lib/dict_summary.py" "$DICTS"/*.dict | tee "$RESULTS/dicts.txt"
}

# ── stages that live in Python ───────────────────────────────────────────────
need_trees()      { [ -d "$WORK/autoloader-candidate" ] || prepare_trees; }
stage_klipper()   { need_trees; python3 "$HERE/lib/scenarios.py" klipper "$@"; }
stage_moonraker() { need_trees; python3 "$HERE/lib/scenarios.py" moonraker "$@"; }
stage_ks()        { need_trees; python3 "$HERE/lib/scenarios.py" ks "$@"; }
stage_scripts()   { need_trees; python3 "$HERE/lib/scenarios.py" scripts; }
# Behaviour scenarios on the software the Voron runs now (lib/sim.py).
stage_sim()       { need_trees; python3 "$HERE/lib/sim.py" "$@"; }

export -f worktree venv_for build_dict die log
export HERE CACHE SRC WT DICTS VENVS WORK RESULTS JOBS
export KLIPPER_CURRENT KLIPPER_TARGET KLIPPER_MASTER FW_MCU FW_ET0_3 FW_ET4_5 FW_AUTOLOADER
export TOOLCHANGER_CURRENT TOOLCHANGER_TARGET MOONRAKER_CURRENT MOONRAKER_TARGET KS_CURRENT KS_TARGET

stages=("$@"); [ ${#stages[@]} -eq 0 ] && stages=(all)
rc=0
for s in "${stages[@]}"; do
    case "$s" in
        all) stage_setup && stage_dicts && { stage_klipper; r1=$?; stage_moonraker; r2=$?;
             stage_ks; r3=$?; stage_scripts; r4=$?; rc=$((r1|r2|r3|r4)); } ;;
        setup|dicts|scripts) "stage_$s" || rc=1 ;;
        klipper|moonraker|ks|sim) "stage_$s" || rc=1 ;;
        klipper:*|moonraker:*|ks:*|sim:*) "stage_${s%%:*}" "${s#*:}" || rc=1 ;;
        *) die "unknown stage $s" ;;
    esac
done
# The tables cover every result on disk, so a partial run still yields the
# full picture from the runs before it.
python3 "$HERE/lib/summary.py" "$RESULTS" > /dev/null || true
echo
echo "Summary: tests/update_compat/results/summary.md   (exit $rc)"
exit $rc
