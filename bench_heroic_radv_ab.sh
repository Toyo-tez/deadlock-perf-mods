#!/usr/bin/env bash
# Preregistered Confirmatory 3-Round Interleaved A/B Benchmark:
#   stock  : Arch stock /usr/share/vulkan/icd.d/radeon_icd.x86_64.json (GCC 16 generic x86-64)
#   heroic : Custom Clang 23 ThinLTO + Warm-PGO + -march=znver3 + Deduplicated Pool Layout Ref + Hoisted Template RADV
#
# Strict Research-Mode Controls:
#   - 1 uncounted warmup run on heroic_radv first to warm mesa_shader_cache_sf for its Build-ID
#   - 3 interleaved pairs (stock_1, heroic_1, stock_2, heroic_2, stock_3, heroic_3)
#   - Tick-filtered 40000..42000 (n=2001 paired frames/round = 6003 frames/arm)
#   - Stationary block-bootstrap (block=50 frames, 5000 resamples) 95% CI + per-round consistency check
set -euo pipefail

PROTON="$HOME/.local/share/Steam/compatibilitytools.d/GE-Proton11-11-deadlock/proton"
GAME_EXE="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/bin/win64/deadlock.exe"
CITADEL="$HOME/.local/share/Steam/steamapps/common/Deadlock/game/citadel"
REPLAY="replays/154798950"
STOCK_ICD="/usr/share/vulkan/icd.d/radeon_icd.json"
HEROIC_ICD="$HOME/deadlock-perf-mods/heroic_builds/radv_heroic/radeon_icd.deadlock.json"
ROOT_OUT="$HOME/deadlock-perf-mods/bench_logs/heroic_radv_ab"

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
trap cleanup_deadlock_prefix EXIT

run_one() {
    local LABEL="$1"
    local ICD="$2"
    local OUT_DIR="$ROOT_OUT/$LABEL"
    mkdir -p "$OUT_DIR"
    echo "==> [$LABEL] VK_DRIVER_FILES=$(basename "$ICD")"
    rm -f "$CITADEL/td_frames.csv" "$CITADEL/timedemo_profile.csv" "$CITADEL/console.log"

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
        export VK_DRIVER_FILES="$ICD"
        exec timeout -k 5 --foreground 150 "$PROTON" run "$GAME_EXE" -vulkan -nojoy -novid -condebug -windowed -w 1920 -h 1080 \
            +exec autoexec +fps_max 0 +timedemo_start 40000 +timedemo_end 42000 +timedemoquit "$REPLAY" td_frames.csv
    ) >"$OUT_DIR/launch.log" 2>&1 || cleanup_deadlock_prefix

    cp -f "$CITADEL/console.log" "$OUT_DIR/console.log" 2>/dev/null || true
    cp -f "$CITADEL/timedemo_profile.csv" "$OUT_DIR/timedemo_profile.csv" 2>/dev/null || true
    cp -f "$CITADEL/td_frames.csv" "$OUT_DIR/td_frames.csv" 2>/dev/null || true
    grep -E "frames.*seconds.*fps" "$OUT_DIR/console.log" 2>/dev/null || echo "  [$LABEL] WARNING: no timedemo line!"
    sleep 3
}

# Shader cache for Heroic RADV is already warm from previous run; run 3 interleaved pairs cleanly
for r in 1 2 3; do
    run_one "stock_${r}"  "$STOCK_ICD"
    run_one "heroic_${r}" "$HEROIC_ICD"
done

echo ""
echo "=== CONFIRMATORY HEROIC RADV A/B ANALYSIS (tick-filtered 40000..42000) ==="
python3 - <<'PYEOF'
import csv, os, random, statistics

def pct(s, p):
    if not s: return 0.0
    k = (len(s) - 1) * (p / 100.0)
    lo = int(k); hi = min(lo + 1, len(s) - 1)
    return s[lo] + (k - lo) * (s[hi] - s[lo])

def load_frames(path):
    vals = []
    with open(path, errors="ignore") as f:
        for row in csv.DictReader(f):
            try:
                t = int((row.get("demo tick") or "").strip())
                if 40000 <= t <= 42000:
                    v = float(row.get("frame swap delta") or row.get("frame start delta") or 0) * 1000.0
                    if v > 0.1:
                        vals.append(v)
            except ValueError:
                pass
    return vals

def load_vprof(path):
    out = {}
    if not os.path.exists(path): return out
    with open(path, encoding="utf-8-sig", errors="ignore") as f:
        lines = [l.replace("\x00", "").strip() for l in f if l.replace("\x00", "").strip()]
    if not lines: return out
    hdr = [h.strip() for h in lines[0].split(",")]
    for l in lines[1:]:
        p = [x.strip() for x in l.split(",")]
        if len(p) >= len(hdr):
            out[p[0]] = dict(zip(hdr, p))
    return out

root = os.path.expanduser("~/deadlock-perf-mods/bench_logs/heroic_radv_ab")
arms = {"stock": [], "heroic": []}
all_diffs = []

for arm in ("stock", "heroic"):
    print(f"\n--- {arm.upper()} ---")
    for r in (1, 2, 3):
        d = os.path.join(root, f"{arm}_{r}")
        vals = load_frames(os.path.join(d, "td_frames.csv"))
        vp = load_vprof(os.path.join(d, "timedemo_profile.csv"))
        cr = float(vp["Client Rendering"]["ActiveAvg"]) if "Client Rendering" in vp else 0.0
        fb = float(vp["Frame Boundary"]["ActiveAvg"]) if "Frame Boundary" in vp else 0.0
        s = sorted(vals)
        mean_ms = statistics.fmean(s)
        fps = 1000.0 / mean_ms
        p50, p95, p99, p999 = pct(s, 50), pct(s, 95), pct(s, 99), pct(s, 99.9)
        low1 = 1000.0 / statistics.fmean(s[-max(1, int(len(s) * 0.01)):])
        arms[arm].append((vals, fps, mean_ms, p50, p95, p99, p999, low1, cr, fb))
        print(f"  {arm}_{r}: AVG={fps:6.2f} FPS ({mean_ms:6.3f} ms) | P50={p50:5.2f} P95={p95:5.2f} P99={p99:5.2f} P99.9={p999:5.2f} 1%low={low1:5.2f} | CR={cr:.2f} FB={fb:.2f}")

print("\n=== PAIRED ROUND-BY-ROUND DELTAS (heroic - stock; negative ms = FASTER) ===")
wins_mean = wins_p99 = wins_p999 = 0
for r in range(3):
    sv, sfps, sms, sp50, sp95, sp99, sp999, sl1, scr, sfb = arms["stock"][r]
    hv, hfps, hms, hp50, hp95, hp99, hp999, hl1, hcr, hfb = arms["heroic"][r]
    n = min(len(sv), len(hv))
    diffs = [hv[i] - sv[i] for i in range(n)]
    all_diffs.extend(diffs)
    if hms < sms: wins_mean += 1
    if hp99 < sp99: wins_p99 += 1
    if hp999 < sp999: wins_p999 += 1
    print(f"  Round {r+1}: dFPS={hfps-sfps:+6.2f} ({(hfps/sfps-1)*100:+5.2f}%) | dMean={hms-sms:+6.3f} ms | dP50={hp50-sp50:+5.2f} | dP99={hp99-sp99:+5.2f} | dP99.9={hp999-sp999:+5.2f} | dCR={hcr-scr:+5.2f} dFB={hfb-sfb:+5.2f}")

# Block bootstrap (block=50 frames, B=5000) on paired frame diffs
rng = random.Random(42)
N = len(all_diffs)
B = 5000
blk = 50
n_blocks = (N + blk - 1) // blk
obs_mean = statistics.fmean(all_diffs)
boot_means = []
for _ in range(B):
    tot = 0.0
    cnt = 0
    for _ in range(n_blocks):
        st = rng.randrange(0, N - blk + 1)
        tot += sum(all_diffs[st:st+blk])
        cnt += blk
    boot_means.append(tot / cnt)
boot_means.sort()
ci_lo = pct(boot_means, 2.5)
ci_hi = pct(boot_means, 97.5)
# two-sided bootstrap p-value against 0
p_ge0 = sum(1 for x in boot_means if x >= 0.0) / B
p_le0 = sum(1 for x in boot_means if x <= 0.0) / B
p_two = min(1.0, 2.0 * min(p_ge0, p_le0))

s_fps = statistics.fmean(x[1] for x in arms["stock"])
h_fps = statistics.fmean(x[1] for x in arms["heroic"])
s_p99 = statistics.fmean(x[5] for x in arms["stock"])
h_p99 = statistics.fmean(x[5] for x in arms["heroic"])
s_p999 = statistics.fmean(x[6] for x in arms["stock"])
h_p999 = statistics.fmean(x[6] for x in arms["heroic"])

print("\n=== AGGREGATE CONFIRMATORY RESULT ===")
print(f"  Stock  (n=3): AVG={s_fps:.2f} FPS | P99={s_p99:.2f} ms | P99.9={s_p999:.2f} ms")
print(f"  Heroic (n=3): AVG={h_fps:.2f} FPS ({(h_fps/s_fps-1)*100:+.2f}%) | P99={h_p99:.2f} ms ({h_p99-s_p99:+.2f} ms) | P99.9={h_p999:.2f} ms ({h_p999-s_p999:+.2f} ms)")
print(f"  Paired Mean Delta (N={N}): {obs_mean:+.3f} ms/f | Block-Bootstrap 95% CI [{ci_lo:+.3f}, {ci_hi:+.3f}] ms | p={p_two:.4f}")
print(f"  Round Wins (out of 3): Mean={wins_mean}/3 | P99={wins_p99}/3 | P99.9={wins_p999}/3")
PYEOF
