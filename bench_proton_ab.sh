#!/usr/bin/env bash
set -euo pipefail

LABEL="${1:-baseline}"
INSPECT_MXCSR="${2:-0}"

if [[ ! "$LABEL" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "ERROR: Invalid LABEL '$LABEL' (must match ^[A-Za-z0-9._-]+$)" >&2
    exit 2
fi

PROTON="$HOME/.local/share/Steam/compatibilitytools.d/GE-Proton11-11-deadlock/proton"
GAME_EXE="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/bin/win64/deadlock.exe"
REPLAY="replays/154798950"
OUT_DIR="$HOME/deadlock-perf-mods/bench_logs/ab_${LABEL}"
rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"

export STEAM_COMPAT_DATA_PATH="$HOME/.local/share/Steam/steamapps/compatdata/1422450"
export STEAM_COMPAT_CLIENT_INSTALL_PATH="$HOME/.local/share/Steam"
export SteamAppId="1422450"
export SteamGameId="1422450"
export LD_PRELOAD=""
export DISABLE_VK_LAYER_VALVE_steam_overlay_1=1
export PROTON_USE_XALIA=0
export MESA_SHADER_CACHE_MAX_SIZE=12G
export PROTON_ENABLE_WAYLAND=1
export WINE_QPC_TSC_UNORDERED=1

# Automated zero-keypress MangoHud CSV logging (starts at 22s, logs 25s of timedemo frames)
export MANGOHUD=1
export MANGOHUD_CONFIG="no_display,output_folder=${OUT_DIR},autostart_log=22,log_duration=25,log_interval=0"

echo "==> [${LABEL}] Launching Deadlock +timedemo ${REPLAY} (uncapped, MangoHud CSV 22s..47s)..."
"$PROTON" run "$GAME_EXE" -vulkan -nojoy -novid -windowed -w 1920 -h 1080 +exec autoexec +fps_max 0 +timedemo "$REPLAY" >"$OUT_DIR/launch.log" 2>&1 &
LAUNCHER_PID=$!

is_deadlock_prefix_pid() {
    local p="/proc/$1"
    grep -q 'compatdata/1422450' "$p/environ" 2>/dev/null && return 0
    [[ "$(readlink "$p/cwd" 2>/dev/null || true)" == *"compatdata/1422450"* ]] && return 0
    return 1
}

cleanup() {
    for p in /proc/[0-9]*; do
        local pid="${p#/proc/}"
        if is_deadlock_prefix_pid "$pid" && grep -q 'engine2\.dll' "$p/maps" 2>/dev/null; then
            kill -TERM "$pid" 2>/dev/null || true
        fi
    done
    sleep 2
    for p in /proc/[0-9]*; do
        local pid="${p#/proc/}"
        if is_deadlock_prefix_pid "$pid" && grep -q 'engine2\.dll' "$p/maps" 2>/dev/null; then
            kill -KILL "$pid" 2>/dev/null || true
        fi
    done
    kill "$LAUNCHER_PID" 2>/dev/null || true
}
trap cleanup EXIT

DL_PID=""
for i in $(seq 1 60); do
    for p in /proc/[0-9]*; do
        pid="${p#/proc/}"
        if is_deadlock_prefix_pid "$pid" && grep -q 'client\.dll' "$p/maps" 2>/dev/null; then
            DL_PID="$pid"
            break 2
        fi
    done
    sleep 1
done

if [[ -z "$DL_PID" ]]; then
    echo "ERROR: deadlock.exe failed to start!"
    exit 1
fi
echo "  [${LABEL}] Found deadlock.exe PID=$DL_PID"

# Wait until t=22s after process launch so MangoHud log + perf align cleanly on steady-state timedemo
sleep 22
echo "  [${LABEL}] Recording 20s perf cycles:u on PID=$DL_PID (aligned inside MangoHud log window)..."
perf record -e cycles:u -F 999 -p "$DL_PID" -o "$OUT_DIR/perf.data" -- sleep 20 >/dev/null 2>&1 || true

# Wait 6s more so MangoHud finishes flushing its 25s CSV
sleep 6

if [[ "$INSPECT_MXCSR" == "1" ]]; then
    echo "  [${LABEL}] Probing live MXCSR across MainThrd & VKRenderThread (post-benchmark)..."
    # Find VKRenderThread and MainThrd TIDs
    VKR_TID="$(ps -L -p "$DL_PID" -o tid=,comm= 2>/dev/null | awk '$2=="VKRenderThread"{print $1; exit}' || true)"
    MAIN_TID="$(ps -L -p "$DL_PID" -o tid=,comm= 2>/dev/null | awk '$2=="MainThrd"{print $1; exit}' || true)"
    echo "  MainThrd TID=${MAIN_TID:-n/a}, VKRenderThread TID=${VKR_TID:-n/a}" | tee "$OUT_DIR/mxcsr.txt"
    ptrace_scope="$(cat /proc/sys/kernel/yama/ptrace_scope 2>/dev/null || echo 0)"
    if [[ "$ptrace_scope" != "0" ]]; then
        echo "  WARNING: /proc/sys/kernel/yama/ptrace_scope=${ptrace_scope}; gdb attach may fail without ptrace_scope=0 or CAP_SYS_PTRACE." | tee -a "$OUT_DIR/mxcsr.txt" >&2
    fi
    gdb_out=""
    if gdb_out="$(gdb -batch -p "$DL_PID" \
        -ex "set pagination off" \
        -ex "info threads" \
        -ex "thread apply all info reg mxcsr" 2>&1)"; then
        printf '%s\n' "$gdb_out" | awk '/Thread |mxcsr|VKRender|MainThrd/{print; if(++n==45) exit}' | tee -a "$OUT_DIR/mxcsr.txt"
    else
        echo "  WARNING: gdb MXCSR probe failed (see $OUT_DIR/mxcsr.txt):" >&2
        printf '%s\n' "$gdb_out" | awk 'NR<=20' | tee -a "$OUT_DIR/mxcsr.txt" >&2
    fi
fi

perf report -i "$OUT_DIR/perf.data" --stdio --no-children --sort comm,dso,symbol --percent-limit 0.2 > "$OUT_DIR/perf_top.txt" 2>&1 || true
echo "==> [${LABEL}] Done! CSV files:"
ls -lh "$OUT_DIR"/*.csv 2>/dev/null || echo "  (no CSV written)"
