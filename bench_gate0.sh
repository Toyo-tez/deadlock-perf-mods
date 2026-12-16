#!/usr/bin/env bash
# Gate #0 Empirical Telemetry & Exploratory Sweep for Deadlock Heroic Optimization
# Measures:
#   1. 10 Hz AMDGPU + CPU sysfs telemetry (gpu_busy_percent, mem_busy, sclk, mclk, power_w, vram, gtt, cpu_mhz)
#      during deterministic +timedemoquit ticks 40000..42000 (resolving GPU vs CPU bottleneck!)
#   2. perf record --call-graph dwarf,8192 on deadlock.exe (identifying exact __memcmp_avx2_movbe caller in RADV
#      and exact winevulkan call mix!)
#   3. Exploratory sweeps: base_clean, no_qollock (pak04_dir.vpk temporarily moved), -threads 6 / 8 / 10
set -euo pipefail

PROTON="$HOME/.local/share/Steam/compatibilitytools.d/GE-Proton11-11-deadlock/proton"
GAME_EXE="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/bin/win64/deadlock.exe"
CITADEL="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/citadel"
ADDONS="$CITADEL/addons"
QOL_VPK="$ADDONS/pak04_dir.vpk"
QOL_TMP="$ADDONS/.pak04_dir.vpk.gate0_disabled"
REPLAY="replays/154798950"
ROOT_OUT="$HOME/deadlock-perf-mods/bench_logs/gate0"
rm -rf "$ROOT_OUT"
mkdir -p "$ROOT_OUT"

cleanup_deadlock_prefix() {
    for p in /proc/[0-9]*; do
        if grep -q 'compatdata/1422450' "$p/environ" 2>/dev/null && grep -q 'engine2\.dll' "$p/maps" 2>/dev/null; then
            kill -TERM "${p#/proc/}" 2>/dev/null || true
        fi
    done
    sleep 2
    for p in /proc/[0-9]*; do
        if grep -q 'compatdata/1422450' "$p/environ" 2>/dev/null && grep -q 'engine2\.dll' "$p/maps" 2>/dev/null; then
            kill -KILL "${p#/proc/}" 2>/dev/null || true
        fi
    done
}

restore_all() {
    if [[ -f "$QOL_TMP" && ! -f "$QOL_VPK" ]]; then
        mv "$QOL_TMP" "$QOL_VPK"
    fi
    cleanup_deadlock_prefix
}
trap restore_all EXIT

start_sysfs_logger() {
    local out_csv="$1"
    python3 - "$out_csv" </dev/null >/dev/null 2>&1 <<'PYEOF' &
import glob, os, sys, time

out_csv = sys.argv[1]
drm = "/sys/class/drm/card1/device"
hwmon = sorted(glob.glob(f"{drm}/hwmon/hwmon*"))[0]

def read_int(path, default=0):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except Exception:
        return default

def read_active_mhz(path):
    try:
        with open(path) as f:
            for line in f:
                if "*" in line:
                    for tok in line.split():
                        if tok.lower().endswith("mhz"):
                            return int(tok[:-3])
    except Exception:
        pass
    return 0

def read_cpu_avg_mhz():
    vals = []
    for i in range(12):
        v = read_int(f"/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_cur_freq", 0)
        if v > 0:
            vals.append(v / 1000.0)
    return sum(vals) / len(vals) if vals else 0.0

with open(out_csv, "w") as f:
    f.write("t_sec,gpu_busy,mem_busy,sclk_mhz,mclk_mhz,power_w,vram_mib,gtt_mib,edge_c,cpu_avg_mhz\n")
    t0 = time.monotonic()
    while True:
        t = time.monotonic() - t0
        gpu_busy = read_int(f"{drm}/gpu_busy_percent")
        mem_busy = read_int(f"{drm}/mem_busy_percent")
        sclk = read_active_mhz(f"{drm}/pp_dpm_sclk")
        mclk = read_active_mhz(f"{drm}/pp_dpm_mclk")
        pwr = read_int(f"{hwmon}/power1_average") / 1e6
        vram = read_int(f"{drm}/mem_info_vram_used") / (1024 * 1024)
        gtt = read_int(f"{drm}/mem_info_gtt_used") / (1024 * 1024)
        edge = read_int(f"{hwmon}/temp1_input") / 1000.0
        cmhz = read_cpu_avg_mhz()
        f.write(f"{t:.2f},{gpu_busy},{mem_busy},{sclk},{mclk},{pwr:.2f},{vram:.1f},{gtt:.1f},{edge:.1f},{cmhz:.1f}\n")
        f.flush()
        time.sleep(0.1)
PYEOF
    echo $!
}

find_real_dl_pid() {
    for p in /proc/[0-9]*; do
        local pid="${p#/proc/}"
        if grep -q 'compatdata/1422450' "$p/environ" 2>/dev/null && grep -q 'client\.dll' "$p/maps" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
    done
    return 1
}

run_one() {
    local LABEL="$1"
    local EXTRA_ARGS="$2"
    local DO_PERF="${3:-0}"
    local OUT_DIR="$ROOT_OUT/$LABEL"
    mkdir -p "$OUT_DIR"
    echo "==> [Gate0] Running $LABEL (args='$EXTRA_ARGS', perf=$DO_PERF)..."

    rm -f "$CITADEL/td_frames.csv" "$CITADEL/timedemo_profile.csv" "$CITADEL/console.log"
    local LOGGER_PID
    LOGGER_PID=$(start_sysfs_logger "$OUT_DIR/sysfs.csv")

    (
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
        # shellcheck disable=SC2086
        exec timeout -k 5 --foreground 120 "$PROTON" run "$GAME_EXE" -vulkan -nojoy -novid -condebug -windowed -w 1920 -h 1080 \
            $EXTRA_ARGS +exec autoexec +fps_max 0 +timedemo_start 40000 +timedemo_end 42000 +timedemoquit "$REPLAY" td_frames.csv
    ) >"$OUT_DIR/launch.log" 2>&1 &
    local RUN_PID=$!

    if [[ "$DO_PERF" -eq 1 ]]; then
        local DL_PID=""
        for _ in $(seq 1 50); do
            DL_PID=$(find_real_dl_pid || true)
            if [[ -n "$DL_PID" ]]; then
                echo "  Found deadlock.exe PID=$DL_PID; waiting 12s for timedemo window then recording 12s dwarf callgraph..."
                sleep 12
                if kill -0 "$DL_PID" 2>/dev/null; then
                    perf record -e cycles:u -F 499 --call-graph dwarf,8192 -p "$DL_PID" -o "$OUT_DIR/perf.data" -- sleep 12 \
                        >"$OUT_DIR/perf_record.log" 2>&1 || true
                fi
                break
            fi
            kill -0 "$RUN_PID" 2>/dev/null || break
            sleep 1
        done
    fi

    wait "$RUN_PID" || cleanup_deadlock_prefix
    kill "$LOGGER_PID" 2>/dev/null || true
    wait "$LOGGER_PID" 2>/dev/null || true

    cp -f "$CITADEL/console.log" "$OUT_DIR/console.log" 2>/dev/null || true
    cp -f "$CITADEL/timedemo_profile.csv" "$OUT_DIR/timedemo_profile.csv" 2>/dev/null || true
    cp -f "$CITADEL/td_frames.csv" "$OUT_DIR/td_frames.csv" 2>/dev/null || true

    if [[ -f "$OUT_DIR/perf.data" ]]; then
        perf report -i "$OUT_DIR/perf.data" --stdio --call-graph fractal,0.5,caller --dso=libc.so.6,libvulkan_radeon.so,winevulkan.so,ntdll.so \
            --percent-limit 0.1 > "$OUT_DIR/perf_callgraph.txt" 2>&1 || true
    fi

    grep -E "frames.*seconds.*fps" "$OUT_DIR/console.log" 2>/dev/null || echo "  [$LABEL] WARNING: no timedemo line"
    sleep 3
}

# 1. Baseline clean (no perf overhead)
run_one "base_clean" "" 0

# 2. QoLLock OFF test (safely moved and restored)
if [[ -f "$QOL_VPK" ]]; then
    mv "$QOL_VPK" "$QOL_TMP"
    run_one "no_qollock" "" 0
    mv "$QOL_TMP" "$QOL_VPK"
fi

# 3. Thread count sweep (-threads 6, 8, 10)
run_one "threads_6"  "-threads 6"  0
run_one "threads_8"  "-threads 8"  0
run_one "threads_10" "-threads 10" 0

# 4. Callgraph capture on baseline
run_one "base_callgraph" "" 1

echo ""
echo "=== GATE #0 SUMMARY ==="
python3 - <<'PYEOF'
import csv, os, re, statistics

def pct(s, p):
    if not s: return 0.0
    k = (len(s) - 1) * (p / 100.0)
    lo = int(k); hi = min(lo + 1, len(s) - 1)
    return s[lo] + (k - lo) * (s[hi] - s[lo])

root = os.path.expanduser("~/deadlock-perf-mods/bench_logs/gate0")
for label in ("base_clean", "no_qollock", "threads_6", "threads_8", "threads_10", "base_callgraph"):
    d = os.path.join(root, label)
    if not os.path.isdir(d): continue
    # td_frames tick-filtered 40000..42000
    deltas = []
    tf = os.path.join(d, "td_frames.csv")
    if os.path.exists(tf):
        with open(tf, errors="ignore") as f:
            for row in csv.DictReader(f):
                try:
                    tick = int((row.get("demo tick") or "").strip())
                    if 40000 <= tick <= 42000:
                        fv = float(row.get("frame swap delta") or row.get("frame start delta") or 0) * 1000.0
                        if fv > 0.1: deltas.append(fv)
                except ValueError:
                    pass
    # timedemo_profile key budgets
    budgets = {}
    tp = os.path.join(d, "timedemo_profile.csv")
    if os.path.exists(tp):
        with open(tp, errors="ignore") as f:
            for row in csv.DictReader(f):
                k = (row.get("BudgetGroup") or row.get("   BudgetGroup") or "").strip()
                if k in ("Client Rendering", "Frame Boundary", "Client Simulation", "PanoramaUI", "Javascript"):
                    # keys may have leading spaces
                    r2 = {kk.strip(): vv.strip() for kk, vv in row.items() if kk}
                    budgets[k] = (float(r2["ActiveAvg"]), float(r2["ActiveP99"]))
    # sysfs GPU/CPU during active GPU phase (gpu_busy >= 30)
    scsv = os.path.join(d, "sysfs.csv")
    gbusy, mbusy, sclk, mclk, pwr, vram, cmhz = [], [], [], [], [], [], []
    if os.path.exists(scsv):
        with open(scsv) as f:
            for row in csv.DictReader(f):
                gb = int(row["gpu_busy"])
                if gb >= 30:
                    gbusy.append(gb); mbusy.append(int(row["mem_busy"]))
                    sclk.append(int(row["sclk_mhz"])); mclk.append(int(row["mclk_mhz"]))
                    pwr.append(float(row["power_w"])); vram.append(float(row["vram_mib"]))
                    cmhz.append(float(row["cpu_avg_mhz"]))
    if deltas:
        s = sorted(deltas)
        mean_ms = statistics.fmean(s)
        fps = 1000.0 / mean_ms
        p50 = pct(s, 50); p95 = pct(s, 95); p99 = pct(s, 99); p999 = pct(s, 99.9)
        print(f"\n[{label}] n={len(s)} | AVG={fps:6.2f} FPS ({mean_ms:5.2f} ms) | P50={p50:5.2f} P95={p95:5.2f} P99={p99:5.2f} P99.9={p999:5.2f} ms")
    else:
        print(f"\n[{label}] NO VALID td_frames")
    if budgets:
        bstr = " | ".join(f"{k}={v[0]:.2f}(P99:{v[1]:.2f})" for k, v in budgets.items())
        print(f"  VProf: {bstr}")
    if gbusy:
        gs = sorted(gbusy)
        print(f"  GPU(n={len(gbusy)}): busy={statistics.fmean(gbusy):.1f}% (P50={pct(gs,50):.0f}%, P95={pct(gs,95):.0f}%) | mem_busy={statistics.fmean(mbusy):.1f}% | SCLK={statistics.fmean(sclk):.0f} MHz | MCLK={statistics.fmean(mclk):.0f} MHz | Pwr={statistics.fmean(pwr):.1f}W | VRAM={max(vram):.0f}M | CPU={statistics.fmean(cmhz):.0f} MHz")
PYEOF
