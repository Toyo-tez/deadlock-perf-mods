#!/usr/bin/env bash
# Arch Linux System Cleanup & Gaming Latency Tuning Script
# Run with: sudo bash ./apply-arch-system-cleanup.sh
# Optional extra flags:
#   --disable-unused-daemons   Also disable disconnected VPNs/unused daemons (piavpn, mullvad, php-fpm, urserver, avahi, bluetooth)
#   --fix-fstab                Also apply noatime on / and fmask=0077,dmask=0077 on /boot (creates /etc/fstab.bak first)

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "ERROR: Please run with sudo: sudo bash $0 $*"
    exit 1
fi

DISABLE_UNUSED=0
FIX_FSTAB=0
for arg in "$@"; do
    case "$arg" in
        --disable-unused-daemons) DISABLE_UNUSED=1 ;;
        --fix-fstab) FIX_FSTAB=1 ;;
        *) echo "Unknown arg: $arg"; exit 1 ;;
    esac
done

echo "==> 1. Disabling 100% broken/stale system units (uwsgi@searxng, emperor.uwsgi, root waybar.service)..."
for u in uwsgi@searxng.service emperor.uwsgi.service emperor.uwsgi.socket waybar.service; do
    systemctl disable --now "$u" 2>/dev/null || true
done
systemctl reset-failed || true

echo "==> 2. Enabling weekly NVMe TRIM (fstrim.timer)..."
systemctl enable --now fstrim.timer

echo "==> 3. Installing /etc/modules-load.d/bbr.conf and /etc/sysctl.d/99-gaming-latency.conf..."
cat > /etc/modules-load.d/bbr.conf << 'EOF'
tcp_bbr
EOF
modprobe tcp_bbr || true

cat > /etc/sysctl.d/99-gaming-latency.conf << 'EOF'
# Arch Gaming Latency & NVMe/zram Smoothness (32 GB RAM + Samsung 970 EVO Plus + zram0)
vm.dirty_bytes = 268435456
vm.dirty_background_bytes = 67108864
vm.compaction_proactiveness = 0
vm.watermark_scale_factor = 125
vm.page-cluster = 0
vm.swappiness = 10
kernel.sched_autogroup_enabled = 0
kernel.split_lock_mitigate = 0
kernel.nmi_watchdog = 0
net.core.default_qdisc = fq_codel
net.ipv4.tcp_congestion_control = bbr
net.core.netdev_max_backlog = 4096
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
EOF
sysctl -p /etc/sysctl.d/99-gaming-latency.conf >/dev/null
if ! sysctl --system >/dev/null 2>&1; then
    echo "  WARN: sysctl --system reported an unrelated invalid key in another /etc/sysctl.d/ file (99-gaming-latency.conf applied cleanly)." >&2
fi

if [[ "$DISABLE_UNUSED" -eq 1 ]]; then
    echo "==> 4. Disabling disconnected/redundant background daemons (re-enable anytime via systemctl start)..."
    for u in piavpn.service mullvad-daemon.service mullvad-early-boot-blocking.service php-fpm.service urserver.service avahi-daemon.service avahi-daemon.socket bluetooth.service; do
        systemctl disable --now "$u" 2>/dev/null || true
    done
    # Only remove duplicate unused dunst when swaync is confirmed installed alongside it
    if pacman -Qi swaync >/dev/null 2>&1 && pacman -Qi dunst >/dev/null 2>&1; then
        pacman -Rns --noconfirm dunst || true
    fi
fi

if [[ "$FIX_FSTAB" -eq 1 ]]; then
    echo "==> 5. Updating /etc/fstab (backup -> /etc/fstab.bak): noatime on /, fmask=0077/dmask=0077 on /boot..."
    cp -n /etc/fstab /etc/fstab.bak
    sed -i -E '/^[[:space:]]*#/! s|([[:space:]]+/[[:space:]]+[^[:space:]]+[[:space:]]+[^[:space:]]*)\brelatime\b|\1noatime|g' /etc/fstab
    sed -i -E '/^[[:space:]]*#/! { /[[:space:]]+\/boot[[:space:]]+vfat[[:space:]]+/ { s/\bfmask=0022\b/fmask=0077/g; s/\bdmask=0022\b/dmask=0077/g; } }' /etc/fstab
    systemctl daemon-reload
fi

echo "==> Done! Active sysctl verification:"
sysctl vm.dirty_bytes vm.dirty_background_bytes vm.watermark_scale_factor vm.page-cluster vm.compaction_proactiveness vm.swappiness kernel.sched_autogroup_enabled kernel.split_lock_mitigate kernel.nmi_watchdog net.ipv4.tcp_congestion_control
echo "==> Failed system units:"
failed_units="$(systemctl --failed --no-legend || true)"
echo "${failed_units:-  (none)}"
