#!/usr/bin/env bash
# Deadlock Post-Match Diagnostics + Heroic RADV + cgroup v2 dmem Launch Wrapper
# (100% online-safe, zero game hooks, automatic safe fallbacks)
#
# What this wrapper does before exec'ing Steam's %command%:
#   1. Selects our confirmatory-verified Heroic Mesa RADV ICD (Clang 23 ThinLTO +
#      Warm-PGO + -march=znver3 + per-pool layout refcount cache + hoisted template loop)
#      via VK_DRIVER_FILES unless DEADLOCK_USE_STOCK_RADV=1 or ICD missing.
#   2. Joins `/sys/fs/cgroup/user.slice/user-1000.slice/deadlock-qos.slice` if delegated
#      by `apply-round6-heroic-system.sh` (activating dmem.min VRAM + memory.min RAM QoS).
#   3. Spawns deadlock_diag.py --watch (--c2-guard-us 15) cleanly in the background.

set -euo pipefail
[[ $# -gt 0 ]] || { echo "Usage: $0 <command...>" >&2; exit 2; }

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HEROIC_ICD="${DEADLOCK_HEROIC_ICD:-$SCRIPT_DIR/heroic_builds/radv_heroic/radeon_icd.deadlock.json}"
if [[ "${DEADLOCK_USE_STOCK_RADV:-0}" != "1" && -z "${VK_DRIVER_FILES:-}" && -r "$HEROIC_ICD" ]]; then
    export VK_DRIVER_FILES="$HEROIC_ICD"
fi

# Spawn diagnostics daemon BEFORE joining deadlock-qos.slice so Python stays outside Deadlock's QoS slice
(
    for fd_path in "/proc/${BASHPID}/fd"/*; do
        fd="${fd_path##*/}"
        if [[ "$fd" =~ ^[0-9]+$ ]] && (( fd >= 3 )); then
            eval "exec ${fd}>&-" 2>/dev/null || true
        fi
    done
    exec env -u LD_PRELOAD nohup /usr/bin/python3 "$SCRIPT_DIR/deadlock_diag.py" \
        --watch --c2-guard-us 15 --quiet </dev/null >/dev/null 2>&1
) &

# Migrate Deadlock's launch shell (and its exec'd child tree) into top-level deadlock-qos.slice
if [[ -x /usr/local/bin/deadlock-join-qos ]]; then
    sudo -n /usr/local/bin/deadlock-join-qos "$$" 2>/dev/null || true
fi

exec "$@"
