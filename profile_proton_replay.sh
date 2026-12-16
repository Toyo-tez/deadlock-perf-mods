#!/usr/bin/env bash
set -euo pipefail

PROTON="$HOME/.local/share/Steam/compatibilitytools.d/GE-Proton11-11-deadlock/proton"
GAME_EXE="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/bin/win64/deadlock.exe"
REPLAY="replays/154798950"
OUT_DIR="$HOME/deadlock-perf-mods/perf_profile"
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

echo "==> Launching Deadlock replay ($REPLAY) uncapped (+timedemo) under GE-Proton11-11-deadlock..."
"$PROTON" run "$GAME_EXE" -vulkan -nojoy -novid -condebug -windowed -w 1920 -h 1080 +exec autoexec +fps_max 0 +timedemo "$REPLAY" >"$OUT_DIR/launch.log" 2>&1 &
LAUNCHER_PID=$!

is_deadlock_prefix_pid() {
    local p="/proc/$1"
    grep -q 'compatdata/1422450' "$p/environ" 2>/dev/null && return 0
    [[ "$(readlink "$p/cwd" 2>/dev/null || true)" == *"compatdata/1422450"* ]] && return 0
    return 1
}

cleanup() {
    echo "==> Cleaning up Deadlock replay processes..."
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

find_real_dl_pid() {
    for p in /proc/[0-9]*; do
        local pid="${p#/proc/}"
        if is_deadlock_prefix_pid "$pid" && grep -q 'client\.dll' "$p/maps" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

find_deadlock_wineserver_pid() {
    local all_ws=()
    local p pid
    for p in /proc/[0-9]*; do
        pid="${p#/proc/}"
        if [[ "$(cat "$p/comm" 2>/dev/null || true)" == "wineserver" ]]; then
            if is_deadlock_prefix_pid "$pid"; then
                echo "$pid"
                return 0
            fi
            all_ws+=("$pid")
        fi
    done
    if [[ "${#all_ws[@]}" -eq 1 ]]; then
        echo "${all_ws[0]}"
        return 0
    fi
    return 1
}

DL_PID=""
for i in $(seq 1 60); do
    DL_PID=$(find_real_dl_pid || true)
    if [[ -n "$DL_PID" ]]; then
        echo "  Found REAL deadlock.exe (with client.dll mapped!) PID=$DL_PID (comm=$(cat /proc/$DL_PID/comm 2>/dev/null)) at t=${i}s"
        break
    fi
    sleep 1
done

if [[ -z "$DL_PID" ]]; then
    echo "ERROR: real deadlock.exe with client.dll did not start within 60s!"
    tail -n 40 "$OUT_DIR/launch.log"
    exit 1
fi

# Give it 25s AFTER client.dll loads to finish loading dl_midtown and enter active replay rendering
echo "==> Waiting 25s for dl_midtown map load + timedemo steady-state..."
sleep 25

if ! kill -0 "$DL_PID" 2>/dev/null; then
    echo "ERROR: deadlock.exe exited early!"
    tail -n 40 "$OUT_DIR/launch.log"
    exit 1
fi

WS_PID=$(find_deadlock_wineserver_pid || true)
echo "  Active PIDs: deadlock.exe=$DL_PID, wineserver=${WS_PID:-none}"

# Verify /dev/ntsync fd (use awk instead of head to avoid SIGPIPE under set -o pipefail)
echo "==> Checking /dev/ntsync usage:" | tee "$OUT_DIR/ntsync_check.txt"
ntsync_lines="$(ls -l "/proc/$DL_PID/fd" 2>/dev/null | awk '/[Nn][Tt][Ss][Yy][Nn][Cc]/{print; if(++n==5) exit}' || true)"
if [[ -n "$ntsync_lines" ]]; then
    printf '%s\n' "$ntsync_lines" | tee -a "$OUT_DIR/ntsync_check.txt"
else
    echo "  (no ntsync fd in deadlock.exe)" | tee -a "$OUT_DIR/ntsync_check.txt"
fi
if [[ -n "$WS_PID" ]]; then
    echo "  wineserver ntsync fds: $(ls -l "/proc/$WS_PID/fd" 2>/dev/null | grep -ci ntsync || true)" | tee -a "$OUT_DIR/ntsync_check.txt"
fi

# Snapshot /proc/<pid>/stat before profiling
cat /proc/$DL_PID/stat > "$OUT_DIR/dl_stat_before.txt"
[[ -n "$WS_PID" ]] && cat /proc/$WS_PID/stat > "$OUT_DIR/ws_stat_before.txt" || true

PIDS="$DL_PID"
[[ -n "$WS_PID" ]] && PIDS="$DL_PID,$WS_PID"

echo "==> Recording 20s hardware cycles:u profile on PIDs $PIDS..."
perf record -e cycles:u -F 999 -p "$PIDS" -o "$OUT_DIR/perf.data" -- sleep 20 2>&1 | tee "$OUT_DIR/perf_record.log"

# Snapshot /proc/<pid>/stat after profiling
cat /proc/$DL_PID/stat > "$OUT_DIR/dl_stat_after.txt" 2>/dev/null || true
[[ -n "$WS_PID" ]] && cat /proc/$WS_PID/stat > "$OUT_DIR/ws_stat_after.txt" 2>/dev/null || true

# Snapshot per-thread CPU usage & full maps of deadlock.exe
ps -L -p "$DL_PID" -o tid,pcpu,stat,comm --sort=-pcpu 2>/dev/null | awk 'NR<=30' > "$OUT_DIR/threads.txt" || true
cat /proc/$DL_PID/maps > "$OUT_DIR/dl_maps.txt" 2>/dev/null || true

echo "==> Profiling complete! Generating reports..."
perf report -i "$OUT_DIR/perf.data" --stdio --no-children --sort dso --percent-limit 0.05 > "$OUT_DIR/report_dso.txt" 2>&1 || true
perf report -i "$OUT_DIR/perf.data" --stdio --no-children --sort dso,symbol --percent-limit 0.15 > "$OUT_DIR/report_symbols.txt" 2>&1 || true
perf script -i "$OUT_DIR/perf.data" -F comm,pid,tid,ip,sym,dso > "$OUT_DIR/perf_samples.txt" 2>&1 || true
echo "==> Done!"
