#!/usr/bin/env bash
# Deadlock Round 6 — Multi-Auditor Verified Heroic System, Kernel & cgroup v2 dmem Tuning
# (Post-Audit Hardened v2: top-level systemd deadlock-qos.slice, validated deadlock-join-qos
#  helper, hierarchical Hyprland MemoryLow drop-ins, stdlib-only LACT updater, bootctl hint)
#
# Run with: sudo bash ./apply-round6-heroic-system.sh [options]
#
# Default (100% safe, reversible, zero-breakage):
#   1. Creates optional gaming boot entry /boot/loader/entries/arch-gaming.conf
#      (spectre_v2_user=prctl tsa=off spec_rstack_overflow=off vmscape=off init_on_alloc=0)
#      Default /boot/loader/entries/arch.conf stays 100% untouched!
#   2. Enables Zen 3 hardware-coalesced mTHP (32kB/64kB/128kB = inherit) via tmpfiles.d + live.
#   3. Creates top-level systemd slice `/etc/systemd/system/deadlock-qos.slice`
#      (direct child of root cgroup -> zero parent clamping of dmem.min / memory.min!)
#      with MemoryMin=8G, MemoryLow=12G, dmem.min=6.4GiB, dmem.low=7.0GiB on RX 6650 XT,
#      plus strictly-validated `/usr/local/bin/deadlock-join-qos` + sudoers rule so
#      deadlock-diag-wrap.sh can migrate Deadlock without EACCES, AND hierarchical
#      MemoryLow=512M drop-ins for user.slice / user-1000.slice / session-.scope (Hyprland).
#   4. Comments out `/etc/gamemode.ini` `pin_cores=0-11` conflict (backs up first).
#   5. Moves B450 chipset xHCI IRQ 41 (103M+ IRQs) off CPU 2 (prefcore=181) to CPU 0 (prefcore=166).
#   6. Installs `/usr/local/bin/scx_source2` + `/etc/systemd/system/scx-source2.service` (disabled by default).
#
# Optional flags:
#   --enable-scx-source2   Switch active sched_ext scheduler from scx.service (scx_lavd) to scx-source2.service
#   --allow-perf           Set kernel.perf_event_paranoid = 0 for unprivileged callgraph/kernel profiling
#   --apply-lact-gpu       Apply conservative RX 6650 XT LACT profile (-40mV UV, MCLK 1175MHz) + restart lactd
#   --check-ram            Print dmidecode DDR4 DIMM speed/channels/timings

set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
    echo "ERROR: Please run with sudo: sudo bash $0 $*"
    exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-$(id -un 1000 2>/dev/null || echo "$USER")}"
TARGET_UID="$(id -u "$TARGET_USER")"

ENABLE_SCX_S2=0
ALLOW_PERF=0
APPLY_LACT=0
CHECK_RAM=0
GPU_PCI="${DEADLOCK_GPU_PCI:-}"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --enable-scx-source2) ENABLE_SCX_S2=1; shift ;;
        --allow-perf)         ALLOW_PERF=1; shift ;;
        --apply-lact-gpu)     APPLY_LACT=1; shift ;;
        --check-ram)          CHECK_RAM=1; shift ;;
        --gpu-pci)            GPU_PCI="$2"; shift 2 ;;
        *) echo "Unknown arg: $1"; exit 1 ;;
    esac
done

# Auto-detect primary discrete DRM GPU PCI address and VRAM size
if [[ -z "$GPU_PCI" ]]; then
    for card in /sys/class/drm/card[0-9]*/device; do
        [[ -r "$card/mem_info_vram_total" && -r "$card/uevent" ]] || continue
        vram="$(cat "$card/mem_info_vram_total" 2>/dev/null || echo 0)"
        if (( vram >= 2147483648 )); then
            GPU_PCI="$(awk -F= '/^PCI_SLOT_NAME=/{print $2}' "$card/uevent")"
            GPU_VRAM_BYTES="$vram"
            break
        fi
    done
fi
GPU_PCI="${GPU_PCI:-0000:09:00.0}"
if [[ -z "${GPU_VRAM_BYTES:-}" ]]; then
    GPU_VRAM_BYTES="$(cat "/sys/bus/pci/devices/${GPU_PCI}/mem_info_vram_total" 2>/dev/null || echo 8589934592)"
fi
DMEM_MIN_BYTES=$(( GPU_VRAM_BYTES * 80 / 100 ))
DMEM_LOW_BYTES=$(( GPU_VRAM_BYTES * 875 / 1000 ))

ARCH_CONF="/boot/loader/entries/arch.conf"
GAMING_CONF="/boot/loader/entries/arch-gaming.conf"

set_boot_param() {
    local conf="$1" key="$2" val="$3"
    local param="${key}=${val}"
    local opt_line
    opt_line="$(grep -E '^[[:space:]]*options[[:space:]]+' "$conf" | grep -vE '^[[:space:]]*#' | head -n 1 || true)"
    if [[ -z "$opt_line" ]]; then
        echo "ERROR: No active 'options' line in $conf" >&2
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

echo "==> 1. Creating/updating optional Zen 3 gaming boot entry ($GAMING_CONF)..."
if [[ -f "$ARCH_CONF" ]]; then
    [[ -f "$GAMING_CONF" ]] && cp -f "$GAMING_CONF" "${GAMING_CONF}.bak"
    cp "$ARCH_CONF" "$GAMING_CONF"
    sed -i -E 's|^title[[:space:]]+.*|title Arch Linux (Gaming - Zen 3 Heroic)|' "$GAMING_CONF"
    set_boot_param "$GAMING_CONF" "spectre_v2_user" "prctl"
    set_boot_param "$GAMING_CONF" "tsa" "off"
    set_boot_param "$GAMING_CONF" "spec_rstack_overflow" "off"
    set_boot_param "$GAMING_CONF" "vmscape" "off"
    set_boot_param "$GAMING_CONF" "init_on_alloc" "0"
    echo "  Default $ARCH_CONF left untouched."
    echo "  NOTE: /boot/loader/loader.conf has timeout 0 — to test on next boot without changing default, run:"
    echo "        sudo bootctl set-oneshot arch-gaming.conf"
fi

echo "==> 2. Enabling Zen 3 hardware-coalesced mTHP (32kB/64kB/128kB = inherit)..."
cat > /etc/tmpfiles.d/99-zen3-mthp.conf <<'EOF'
# AMD Zen 3 (Family 19h) supports transparent 16KB/32KB hardware PTE coalescing.
# When 2MB buddy blocks (order-9) are exhausted, falling back to 32/64/128KB folios
# prevents dropping straight to 4KB pages and slashes page-fault & LRU reclaim overhead.
w /sys/kernel/mm/transparent_hugepage/hugepages-32kB/enabled - - - - inherit
w /sys/kernel/mm/transparent_hugepage/hugepages-64kB/enabled - - - - inherit
w /sys/kernel/mm/transparent_hugepage/hugepages-128kB/enabled - - - - inherit
EOF
systemd-tmpfiles --create /etc/tmpfiles.d/99-zen3-mthp.conf
for sz in 32kB 64kB 128kB; do
    f="/sys/kernel/mm/transparent_hugepage/hugepages-${sz}/enabled"
    [[ -w "$f" ]] && echo inherit > "$f"
    echo "  hugepages-${sz}: $(cat "$f" 2>/dev/null || echo N/A)"
done

echo "==> 3. Configuring top-level systemd deadlock-qos.slice (dmem + memory QoS) & Hyprland MemoryLow..."
# Top-level slice directly under /sys/fs/cgroup/deadlock-qos.slice:
# - Root cgroup already delegates dmem + memory and has no parent clamping min/low to 0
# - Systemd manages the slice cleanly without clobbering user.slice subtree_control
cat > /etc/systemd/system/deadlock-qos.slice <<'EOF'
[Unit]
Description=Deadlock Protected VRAM (dmem) and RAM (memory) QoS Slice

[Slice]
MemoryAccounting=yes
MemoryMin=8G
MemoryLow=12G
EOF

cat > /usr/local/bin/deadlock-dmem-setup.sh <<EOF
#!/usr/bin/env bash
set -euo pipefail
DL_CG="/sys/fs/cgroup/deadlock-qos.slice"
GPU_RES="drm/${GPU_PCI}/vram"

if [[ ! -d "\$DL_CG" ]]; then
    mkdir -p "\$DL_CG"
fi
for ctrl in dmem memory; do
    if ! grep -qw "\$ctrl" /sys/fs/cgroup/cgroup.subtree_control 2>/dev/null; then
        echo "+\$ctrl" > /sys/fs/cgroup/cgroup.subtree_control 2>/dev/null || true
    fi
done

if [[ -w "\$DL_CG/dmem.min" ]]; then
    echo "\$GPU_RES ${DMEM_MIN_BYTES}" > "\$DL_CG/dmem.min"
    echo "\$GPU_RES ${DMEM_LOW_BYTES}" > "\$DL_CG/dmem.low"
fi
EOF
chmod 0755 /usr/local/bin/deadlock-dmem-setup.sh

cat > /etc/systemd/system/deadlock-dmem-qos.service <<'EOF'
[Unit]
Description=Apply Linux 7.3.8 cgroup v2 dmem VRAM QoS floors to deadlock-qos.slice
After=deadlock-qos.slice
Wants=deadlock-qos.slice

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/deadlock-dmem-setup.sh

[Install]
WantedBy=multi-user.target
EOF

# Strictly-validated helper so unprivileged deadlock-diag-wrap.sh can join deadlock-qos.slice
# (Linux cgroup v2 forbids unprivileged cross-slice migration without common-ancestor write perms)
cat > /usr/local/bin/deadlock-join-qos <<EOF
#!/usr/bin/env bash
set -euo pipefail
PID="\${1:-}"
[[ "\$PID" =~ ^[0-9]+$ ]] || { echo "Invalid PID" >&2; exit 2; }
[[ -d "/proc/\$PID" ]] || { echo "No such PID: \$PID" >&2; exit 1; }
OWNER_UID="\$(stat -c %u "/proc/\$PID" 2>/dev/null || echo -1)"
[[ "\$OWNER_UID" == "${TARGET_UID}" ]] || { echo "Refusing to move PID owned by UID \$OWNER_UID" >&2; exit 1; }
DL_CG="/sys/fs/cgroup/deadlock-qos.slice"
if [[ ! -d "\$DL_CG" ]]; then
    systemctl start deadlock-qos.slice deadlock-dmem-qos.service >/dev/null 2>&1 || true
fi
[[ -w "\$DL_CG/cgroup.procs" ]] || exit 1
echo "\$PID" > "\$DL_CG/cgroup.procs"
EOF
chmod 0755 /usr/local/bin/deadlock-join-qos
chown root:root /usr/local/bin/deadlock-join-qos

SUDOERS_TMP="$(mktemp)"
cat > "$SUDOERS_TMP" <<EOF
# Allow ${TARGET_USER} to move its own UID-${TARGET_UID} Deadlock launch process into deadlock-qos.slice
${TARGET_USER} ALL=(root) NOPASSWD: /usr/local/bin/deadlock-join-qos [0-9]*
EOF
chmod 0440 "$SUDOERS_TMP"
visudo -cf "$SUDOERS_TMP"
mv "$SUDOERS_TMP" /etc/sudoers.d/99-deadlock-join-qos
chown root:root /etc/sudoers.d/99-deadlock-join-qos

# Hierarchical systemd drop-ins so desktop session MemoryLow=512M actually propagates
for unit in user.slice "user-${TARGET_UID}.slice" session-.scope; do
    mkdir -p "/etc/systemd/system/${unit}.d"
    cat > "/etc/systemd/system/${unit}.d/99-hyprland-memlow.conf" <<'EOF'
[Slice]
MemoryLow=512M
EOF
    if [[ "$unit" == "session-.scope" ]]; then
        sed -i 's/^\[Slice\]/[Scope]/' "/etc/systemd/system/${unit}.d/99-hyprland-memlow.conf"
    fi
done

systemctl daemon-reload
systemctl enable --now deadlock-qos.slice deadlock-dmem-qos.service
systemctl set-property user.slice MemoryLow=512M 2>/dev/null || true
systemctl set-property "user-${TARGET_UID}.slice" MemoryLow=512M 2>/dev/null || true

echo "  Verified /sys/fs/cgroup/deadlock-qos.slice:"
echo "    dmem.min  : $(cat /sys/fs/cgroup/deadlock-qos.slice/dmem.min 2>/dev/null || echo N/A)"
echo "    dmem.low  : $(cat /sys/fs/cgroup/deadlock-qos.slice/dmem.low 2>/dev/null || echo N/A)"
echo "    memory.min: $(cat /sys/fs/cgroup/deadlock-qos.slice/memory.min 2>/dev/null || echo N/A)"
echo "    memory.low: $(cat /sys/fs/cgroup/deadlock-qos.slice/memory.low 2>/dev/null || echo N/A)"

echo "==> 4. Removing /etc/gamemode.ini pin_cores=0-11 conflict..."
if [[ -f /etc/gamemode.ini ]]; then
    cp --update=none /etc/gamemode.ini /etc/gamemode.ini.bak-round6 2>/dev/null || true
    if grep -qE '^[[:space:]]*pin_cores=' /etc/gamemode.ini; then
        sed -i -E 's|^([[:space:]]*pin_cores=.*)|; [round6-disabled: conflicted with scx/cpuset] \1|' /etc/gamemode.ini
        echo "  + Commented out pin_cores in /etc/gamemode.ini"
    else
        echo "  = pin_cores already disabled in /etc/gamemode.ini"
    fi
fi

echo "==> 5. Isolating B450 chipset xHCI IRQ 41 off CPU 2 (prefcore=181) to CPU 0 (prefcore=166)..."
cat > /usr/local/bin/deadlock-irq-pin.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
IRQ_XHCI=$(awk '/0000:02:00\.0.*xhci_hcd/ {gsub(":", "", $1); print $1; exit}' /proc/interrupts || true)
if [[ -n "$IRQ_XHCI" && -w "/proc/irq/$IRQ_XHCI/smp_affinity_list" ]]; then
    echo 0 > "/proc/irq/$IRQ_XHCI/smp_affinity_list" || true
    echo "  Pinned xhci_hcd (02:00.0) IRQ $IRQ_XHCI -> CPU $(cat /proc/irq/$IRQ_XHCI/smp_affinity_list)"
fi
EOF
chmod 0755 /usr/local/bin/deadlock-irq-pin.sh
/usr/local/bin/deadlock-irq-pin.sh

cat > /etc/systemd/system/deadlock-irq-pin.service <<'EOF'
[Unit]
Description=Pin B450 chipset xHCI IRQ off Zen 3 preferred cores
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/deadlock-irq-pin.sh

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable deadlock-irq-pin.service

echo "==> 6. Installing scx_source2 binary & systemd unit (if compiled)..."
SCX_BIN="${SCRIPT_DIR}/heroic_builds/scx_source2/scx_source2"
if [[ -x "$SCX_BIN" ]]; then
    install -m 0755 "$SCX_BIN" /usr/local/bin/scx_source2
    cat > /etc/systemd/system/scx-source2.service <<'EOF'
[Unit]
Description=scx_source2 Zen 3 Deadlock/Source 2 sched_ext BPF Scheduler
ConditionPathIsDirectory=/sys/kernel/sched_ext
Conflicts=scx.service
After=multi-user.target

[Service]
Type=simple
ExecStart=/usr/local/bin/scx_source2 --quiet
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    echo "  + Installed /usr/local/bin/scx_source2 and scx-source2.service"
    if [[ "$ENABLE_SCX_S2" -eq 1 ]]; then
        systemctl stop scx.service 2>/dev/null || true
        systemctl disable scx.service 2>/dev/null || true
        systemctl enable --now scx-source2.service
        echo "  + Switched active sched_ext scheduler to scx_source2 ($(cat /sys/kernel/sched_ext/root/ops 2>/dev/null))"
    fi
else
    echo "  (scx_source2 binary not built yet at $SCX_BIN — build it first, then re-run)"
fi

if [[ "$ALLOW_PERF" -eq 1 ]]; then
    echo "==> 7. Setting kernel.perf_event_paranoid = 0..."
    echo "kernel.perf_event_paranoid = 0" > /etc/sysctl.d/99-perf-unpriv.conf
    sysctl -w kernel.perf_event_paranoid=0
fi

if [[ "$APPLY_LACT" -eq 1 ]]; then
    echo "==> 8. Applying conservative RX 6650 XT LACT OD settings (-40mV UV, MCLK 1175MHz, stdlib YAML)..."
    cp --update=none /etc/lact/config.yaml /etc/lact/config.yaml.bak-round6 2>/dev/null || true
    python3 - <<'PYEOF'
import os, re, tempfile

p = "/etc/lact/config.yaml"
gpu_key = "1002:73EF-1462:5027-0000:09:00.0:"
with open(p, "r", encoding="utf-8") as f:
    lines = f.readlines()

# Find the GPU block and update/insert clocks_configuration without clobbering sibling keys
gpu_idx = next((i for i, l in enumerate(lines) if l.strip() == gpu_key), -1)
if gpu_idx == -1:
    raise RuntimeError(f"Could not find GPU section {gpu_key} in {p}")
gpu_indent = len(lines[gpu_idx]) - len(lines[gpu_idx].lstrip(" "))
child_indent = gpu_indent + 2
leaf_indent = child_indent + 2

# Find end of GPU block
end_idx = len(lines)
for i in range(gpu_idx + 1, len(lines)):
    s = lines[i].strip()
    if s and not s.startswith("#"):
        ind = len(lines[i]) - len(lines[i].lstrip(" "))
        if ind <= gpu_indent:
            end_idx = i
            break

# Look for existing clocks_configuration inside GPU block
cc_idx = -1
for i in range(gpu_idx + 1, end_idx):
    if lines[i].strip() == "clocks_configuration:":
        cc_idx = i
        break

if cc_idx != -1:
    cc_end = end_idx
    for i in range(cc_idx + 1, end_idx):
        s = lines[i].strip()
        if s and not s.startswith("#"):
            ind = len(lines[i]) - len(lines[i].lstrip(" "))
            if ind <= child_indent:
                cc_end = i
                break
    block = lines[cc_idx + 1 : cc_end]
    def upsert(blk, key, val):
        for j, bl in enumerate(blk):
            if re.match(rf"^\s*{re.escape(key)}\s*:", bl):
                blk[j] = " " * leaf_indent + f"{key}: {val}\n"
                return
        blk.append(" " * leaf_indent + f"{key}: {val}\n")
    upsert(block, "voltage_offset", -40)
    upsert(block, "max_memory_clock", 1175)
    lines[cc_idx + 1 : cc_end] = block
else:
    insert = [
        " " * child_indent + "clocks_configuration:\n",
        " " * leaf_indent + "voltage_offset: -40\n",
        " " * leaf_indent + "max_memory_clock: 1175\n",
    ]
    lines[end_idx:end_idx] = insert

fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".lact.")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.writelines(lines)
os.chmod(tmp, 0o644)
os.replace(tmp, p)
print("  Updated /etc/lact/config.yaml (-40mV UV, MCLK 1175MHz)")
PYEOF
    systemctl restart lactd.service
fi

if [[ "$CHECK_RAM" -eq 1 ]]; then
    echo "==> 9. DDR4 Memory Hardware Audit (dmidecode):"
    dmidecode -t memory | grep -E 'Size:|Speed:|Configured Memory Speed:|Type:|Locator:|Part Number:' | grep -v 'No Module Installed' || true
fi

echo ""
echo "==> Round 6 System Tuning Complete!"
echo "    1. To test the Zen 3 gaming kernel entry on next boot: sudo bootctl set-oneshot arch-gaming.conf"
echo "    2. Physically move Corsair Scimitar mouse into a rear CPU-direct USB 3.0 port (Bus 003/004) if still on Bus 001."
