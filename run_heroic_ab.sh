#!/usr/bin/env bash
# Deterministic Tick-Locked Source 2 +timedemoquit Interleaved A/B Benchmark (H1 & H4a)
#   - base : Current Stutter-Fixed + Mod 2 v3 + Mod 5 v3 baseline
#   - h1   : +r_vulkan_sw_cmd_lists 0 (direct native Vulkan command buffers)
#   - h4a  : radv_prefer_2d_swizzle_for_3d_storage=true (Mesa RADV 3D-storage 2D swizzle)
#
# Uses engine2.dll native tick-locked window (40000..42000 = 1999 identical frames) with zero overlay overhead.
# Captures exact per-frame stats CSV + VProf lite breakdown + console summary across 3 interleaved rounds.
set -euo pipefail

PROTON="$HOME/.local/share/Steam/compatibilitytools.d/GE-Proton11-11-deadlock/proton"
GAME_EXE="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/bin/win64/deadlock.exe"
CITADEL="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/citadel"
REPLAY="replays/154798950"
ROOT_OUT="$HOME/deadlock-perf-mods/bench_logs/heroic_ab_v2"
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

run_one() {
    local LABEL="$1"
    local EXTRA_ENV="$2"
    local EXTRA_ARGS="$3"
    local OUT_DIR="${ROOT_OUT}/${LABEL}"
    mkdir -p "$OUT_DIR"

    rm -f "$CITADEL/console.log" "$CITADEL/timedemo_profile.csv" "$CITADEL/td_frames.csv"
    echo "==> [${LABEL}] Running tick-locked timedemo 40000..42000 (env='${EXTRA_ENV}', args='${EXTRA_ARGS}')..."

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
        # Explicitly pin H4a off by default so ~/.drirc cannot contaminate base/h1 runs
        export radv_prefer_2d_swizzle_for_3d_storage=false
        if [[ -n "$EXTRA_ENV" ]]; then
            # shellcheck disable=SC2086
            export $EXTRA_ENV
        fi
        # shellcheck disable=SC2086
        exec timeout -k 5 --foreground 120 "$PROTON" run "$GAME_EXE" -vulkan -nojoy -novid -condebug -windowed -w 1920 -h 1080 \
            +exec autoexec +fps_max 0 $EXTRA_ARGS +timedemo_start 40000 +timedemo_end 42000 +timedemoquit "$REPLAY" td_frames.csv
    ) >"$OUT_DIR/launch.log" 2>&1 || cleanup_deadlock_prefix

    cp -f "$CITADEL/console.log" "$OUT_DIR/console.log" 2>/dev/null || true
    cp -f "$CITADEL/timedemo_profile.csv" "$OUT_DIR/timedemo_profile.csv" 2>/dev/null || true
    cp -f "$CITADEL/td_frames.csv" "$OUT_DIR/td_frames.csv" 2>/dev/null || true
    grep -E "frames.*seconds.*fps" "$OUT_DIR/console.log" 2>/dev/null || echo "  [${LABEL}] WARNING: no timedemo line!"
    sleep 3
}

for round in 1 2 3; do
    run_one "base_${round}" "radv_prefer_2d_swizzle_for_3d_storage=false" ""
    run_one "h1_${round}"   "radv_prefer_2d_swizzle_for_3d_storage=false" "+r_vulkan_sw_cmd_lists 0"
    run_one "h4a_${round}"  "radv_prefer_2d_swizzle_for_3d_storage=true" ""
done

echo ""
echo "=== DETERMINISTIC TIMEDEMO A/B SUMMARY (tick-filtered 40000..42000) ==="
/usr/bin/python3 - << 'PYEOF'
import csv, os, re, statistics

def percentile(sorted_vals, p):
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * (p / 100.0)
    lo = int(k)
    hi = min(lo + 1, n - 1)
    return sorted_vals[lo] + (k - lo) * (sorted_vals[hi] - sorted_vals[lo])

root = os.path.expanduser("~/deadlock-perf-mods/bench_logs/heroic_ab_v2")
groups = {"base": [], "h1": [], "h4a": []}

for g in ("base", "h1", "h4a"):
    print(f"\n--- {g.upper()} ---")
    for r in (1, 2, 3):
        d = os.path.join(root, f"{g}_{r}")
        con_path = os.path.join(d, "console.log")
        con = open(con_path, errors="ignore").read() if os.path.exists(con_path) else ""
        m = re.search(
            r"(\d+) frames\s+([\d.]+) seconds\s+([\d.]+) fps \(([\d.]+) ms/f\)\s+([\d.]+) fps variability, P5/50/95 frame time ([\d.]+)/([\d.]+)/([\d.]+) ms",
            con,
        )
        fps = float(m.group(3)) if m else 0.0
        ms = float(m.group(4)) if m else 0.0
        p50 = float(m.group(7)) if m else 0.0
        p95 = float(m.group(8)) if m else 0.0
        if fps <= 0.0:
            print(f"  {g}_{r}: FAILED (missing timedemo summary in console.log; excluded from group means)")
            continue
        extra = ""
        fp = os.path.join(d, "td_frames.csv")
        p99 = p999 = low1 = 0.0
        if os.path.exists(fp):
            deltas = []
            with open(fp, encoding="utf-8", errors="ignore") as f:
                rdr = csv.DictReader(f)
                for row in rdr:
                    tick_raw = (row.get("demo tick") or "").strip()
                    if not tick_raw:
                        continue
                    try:
                        tick = int(tick_raw)
                    except ValueError:
                        continue
                    if not (40000 <= tick <= 42000):
                        continue
                    v = row.get("frame swap delta") or row.get("frame start delta")
                    if v:
                        try:
                            fv = float(v) * 1000.0
                            if fv > 0.1:
                                deltas.append(fv)
                        except ValueError:
                            pass
            if deltas:
                s = sorted(deltas)
                p99 = percentile(s, 99.0)
                p999 = percentile(s, 99.9)
                low1 = 1000.0 / statistics.fmean(s[-max(1, int(len(s) * 0.01)):])
                extra = f" | n={len(s)} 1%low={low1:.2f} P99={p99:.2f}ms P99.9={p999:.2f}ms"
        groups[g].append((fps, ms, p50, p95, p99, p999, low1))
        print(f"  {g}_{r}: {fps:6.2f} FPS ({ms:5.2f} ms) P50={p50:4.1f}ms P95={p95:4.1f}ms{extra}")

print("\n=== GROUP MEANS (valid rounds only) ===")
b_fps = statistics.fmean(x[0] for x in groups["base"]) if groups["base"] else 0.0
for g in ("base", "h1", "h4a"):
    rows = groups[g]
    if not rows:
        print(f"  {g:4s}: ERROR - 0 valid rounds!")
        continue
    mfps = statistics.fmean(x[0] for x in rows)
    dfps = ((mfps - b_fps) / b_fps * 100.0) if b_fps else 0.0
    print(
        f"  {g:4s} (n={len(rows)}): AVG={mfps:6.2f} FPS ({dfps:+5.2f}%) | "
        f"ms={statistics.fmean(x[1] for x in rows):5.2f} | "
        f"P50={statistics.fmean(x[2] for x in rows):4.1f}ms | "
        f"P95={statistics.fmean(x[3] for x in rows):4.1f}ms | "
        f"P99={statistics.fmean(x[4] for x in rows):5.2f}ms | "
        f"P99.9={statistics.fmean(x[5] for x in rows):5.2f}ms | "
        f"1%low={statistics.fmean(x[6] for x in rows):5.2f}"
    )
PYEOF
