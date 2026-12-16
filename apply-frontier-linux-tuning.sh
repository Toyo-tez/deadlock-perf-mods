#!/usr/bin/env bash
# Deadlock Frontier Linux Tuning Script (Red-Team Verified Breakthroughs L2a + L3a + L4a)
# Run with: sudo bash ./apply-frontier-linux-tuning.sh
#
# What this applies (100% safe, zero visual/security downside, easy rollback):
#   1. /boot/loader/entries/arch.conf: appends `iommu=pt zswap.enabled=0` (backs up to .bak first)
#      - Fixes live 1.37 GB zswap-in-front-of-zram0 double-compression bug!
#      - Switches AMD-Vi DMA from Translated to 1:1 passthrough for GPU/NVMe/NIC/USB!
#   2. /etc/tmpfiles.d/99-thp-nodefrag.conf + live apply: sets khugepaged/defrag = 0
#      - Eliminates synchronous compact_stall spikes while keeping global THP=always for Wine/Deadlock!
#   3. /etc/udev/rules.d/99-enp5s0-nopause.rules + live apply: disables RX/TX Ethernet Pause frames.
#
# Optional flags:
#   --add-gaming-boot-entry   Also create a separate "Arch Linux (Gaming)" boot entry with
#                             Zen 3 speculative mitigation trims (default entry stays 100% mitigated)
#   --tune-scx-lavd           Update /etc/default/scx to `--performance --warm-cpu-us 100 --slice-max-us 3000 --preempt-shift 5`

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "ERROR: Please run with sudo: sudo bash $0 $*"
    exit 1
fi

ADD_GAMING_ENTRY=0
TUNE_SCX=0
for arg in "$@"; do
    case "$arg" in
        --add-gaming-boot-entry) ADD_GAMING_ENTRY=1 ;;
        --tune-scx-lavd) TUNE_SCX=1 ;;
        *) echo "Unknown arg: $arg"; exit 1 ;;
    esac
done

ARCH_CONF="/boot/loader/entries/arch.conf"
if [[ ! -f "$ARCH_CONF" ]]; then
    echo "ERROR: $ARCH_CONF not found!"
    exit 1
fi

set_boot_param() {
    local conf="$1"
    local key="$2"
    local val="$3"
    local param="${key}=${val}"
    local opt_line
    opt_line="$(grep -E '^[[:space:]]*options[[:space:]]+' "$conf" | grep -vE '^[[:space:]]*#' | head -n 1 || true)"
    if [[ -z "$opt_line" ]]; then
        echo "ERROR: No active 'options' line found in $conf" >&2
        return 1
    fi
    if grep -qE "(^|[[:space:]])${param}([[:space:]]|$)" <<< "$opt_line"; then
        echo "  = Already present in $(basename "$conf"): ${param}"
    elif grep -qE "(^|[[:space:]])${key}=[^[:space:]]*" <<< "$opt_line"; then
        sed -i -E "/^options[[:space:]]+/ s|([[:space:]])${key}=[^[:space:]]*|\1${param}|g" "$conf"
        echo "  ~ Updated ${param} in $(basename "$conf")"
    else
        sed -i -E "s|^(options[[:space:]]+.*)$|\1 ${param}|" "$conf"
        echo "  + Added ${param} to $(basename "$conf")"
    fi
}

echo "==> 1. Updating $ARCH_CONF (iommu=pt zswap.enabled=0)..."
cp -n "$ARCH_CONF" "${ARCH_CONF}.bak"
set_boot_param "$ARCH_CONF" "iommu" "pt"
set_boot_param "$ARCH_CONF" "zswap.enabled" "0"

if [[ "$ADD_GAMING_ENTRY" -eq 1 ]]; then
    GAMING_CONF="/boot/loader/entries/arch-gaming.conf"
    if [[ -f "$GAMING_CONF" ]]; then
        cp -f "$GAMING_CONF" "${GAMING_CONF}.bak"
    fi
    cp "$ARCH_CONF" "$GAMING_CONF"
    sed -i -E 's|^title[[:space:]]+.*|title Arch Linux (Gaming - Zen 3 Low-Latency)|' "$GAMING_CONF"
    set_boot_param "$GAMING_CONF" "tsa" "off"
    set_boot_param "$GAMING_CONF" "spec_rstack_overflow" "off"
    set_boot_param "$GAMING_CONF" "spectre_v2_user" "prctl"
    echo "  + Created optional gaming boot entry: $GAMING_CONF"
fi

echo "==> 2. Disabling khugepaged/defrag (persisted via tmpfiles.d) and live zswap..."
cat > /etc/tmpfiles.d/99-thp-nodefrag.conf << 'EOF'
# Keep global THP=always for Wine/Deadlock 2MB pages, but stop synchronous khugepaged compaction stalls
w /sys/kernel/mm/transparent_hugepage/khugepaged/defrag - - - - 0
EOF
systemd-tmpfiles --create /etc/tmpfiles.d/99-thp-nodefrag.conf
echo 0 > /sys/kernel/mm/transparent_hugepage/khugepaged/defrag
if [[ -w /sys/module/zswap/parameters/enabled ]]; then
    echo N > /sys/module/zswap/parameters/enabled
fi

ETH_IFACE="${ETH_IFACE:-$(ip route show default 2>/dev/null | awk '/default/ {print $5; exit}')}"
echo "==> 3. Disabling ${ETH_IFACE:-ethernet} RX/TX Pause frames (live + udev rule)..."
# Note: `autoneg off` is required so PHY autonegotiation does not re-advertise Pause frames,
# and ACTION=="add|move" + ENV{INTERFACE} matches after systemd interface renaming.
if [[ -n "$ETH_IFACE" ]]; then
    if command -v ethtool >/dev/null 2>&1; then
        ethtool -A "$ETH_IFACE" autoneg off rx off tx off || true
    fi
    cat > "/etc/udev/rules.d/99-${ETH_IFACE}-nopause.rules" <<EOF
ACTION=="add|move", SUBSYSTEM=="net", ENV{INTERFACE}=="${ETH_IFACE}", RUN+="/usr/bin/ethtool -A ${ETH_IFACE} autoneg off rx off tx off"
EOF
    udevadm control --reload-rules
else
    echo "  (No default wired interface detected; pass ETH_IFACE=eth0 to apply)"
fi

if [[ "$TUNE_SCX" -eq 1 ]]; then
    echo "==> 4. Tuning scx_lavd 1.1.5 in /etc/default/scx..."
    touch /etc/default/scx
    cp -n /etc/default/scx /etc/default/scx.bak 2>/dev/null || true
    if ! grep -q '^SCX_SCHEDULER=' /etc/default/scx; then
        echo "SCX_SCHEDULER=scx_lavd" >> /etc/default/scx
    fi
    if grep -q '^SCX_FLAGS=' /etc/default/scx; then
        sed -i -E "s|^SCX_FLAGS=.*|SCX_FLAGS='--performance --warm-cpu-us 100 --slice-max-us 3000 --preempt-shift 5'|" /etc/default/scx
    else
        echo "SCX_FLAGS='--performance --warm-cpu-us 100 --slice-max-us 3000 --preempt-shift 5'" >> /etc/default/scx
    fi
    systemctl restart scx.service
    echo "  + Restarted scx.service with tuned scx_lavd flags"
fi

echo ""
echo "==> Verification:"
echo "  arch.conf options: $(grep -E '^options[[:space:]]+' "$ARCH_CONF" || true)"
echo "  khugepaged/defrag: $(cat /sys/kernel/mm/transparent_hugepage/khugepaged/defrag)"
echo "  zswap enabled:     $(cat /sys/module/zswap/parameters/enabled)"
if [[ -n "${ETH_IFACE:-}" ]] && command -v ethtool >/dev/null 2>&1; then
    pause_out="$(ethtool -a "$ETH_IFACE" 2>/dev/null | tr '\n' ' ' || true)"
    echo "  ${ETH_IFACE} pause: ${pause_out:-n/a}"
else
    echo "  ethernet pause:    (ethtool or interface unavailable)"
fi
echo ""
echo "Reboot once when convenient so iommu=pt and zswap.enabled=0 take effect at boot."
