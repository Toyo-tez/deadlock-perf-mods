#!/usr/bin/env python3
"""
Deadlock Performance Mod — Post-Match Diagnostics & Stutter Telemetry Logger

100% online-safe (strictly read-only OS/sysfs/procfs + console.log observer;
never injects into or reads game process memory).

Captures structured snapshots at launch baseline, after EVERY match transition
(detected via `citadel/console.log` map/disconnect events AND/OR `account_*.stats`
mtime bumps), on SIGUSR1, and at exit — writing human-readable
`.log` reports + machine-readable `.jsonl` records to:
    ~/deadlock-perf-mods/diag_logs/

Usage:
    # Single immediate snapshot (works whether Deadlock is running or not):
    python3 ~/deadlock-perf-mods/deadlock_diag.py --once

    # Watch an active or launching Deadlock session until it exits:
    python3 ~/deadlock-perf-mods/deadlock_diag.py --watch

    # Or wrap in Steam Launch Options via deadlock-diag-wrap.sh:
    ... gamemoderun ~/deadlock-perf-mods/deadlock-diag-wrap.sh %command% -vulkan -nojoy -condebug +exec autoexec
"""

from __future__ import annotations

import argparse
import collections
import fcntl
import glob
import json
import os
import re
import resource
import signal
import struct
import subprocess
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

MOD_DIR = os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
DIAG_DIR = os.path.join(MOD_DIR, "diag_logs")
CITADEL_DIR = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
GAMEINFO_PATH = os.path.join(CITADEL_DIR, "gameinfo.gi")
CONSOLE_LOG_PATH = os.path.join(CITADEL_DIR, "console.log")
ADDONS_DIR = os.path.join(CITADEL_DIR, "addons")

VMSTAT_KEYS = (
    "allocstall_normal",
    "allocstall_movable",
    "pgsteal_direct",
    "pgscan_direct",
    "compact_stall",
    "compact_fail",
    "compact_success",
    "thp_fault_alloc",
    "thp_fault_fallback",
    "thp_deferred_split_page",
    "pswpin",
    "pswpout",
    "kswapd_low_wmark_hit_quickly",
    "workingset_refault_file",
    "workingset_refault_anon",
    "pgmajfault",
)

MATCH_START_PATTERNS = (
    re.compile(r"Created physics for (dl_midtown|street_test|new_player_basics|dl_streets)"),
    re.compile(r"Host activate:\s+(?:Playing Demo|Connect|Map)"),
)
MATCH_END_PATTERNS = (
    re.compile(r"Created physics for dl_hideout"),
    re.compile(r"HostStateRequest::Start\(HSR_IDLE\)"),
    re.compile(r"CNetworkClientService::Disconnect|CL:\s+Disconnecting"),
    re.compile(r"\[Client\]\s+Disconnect(?:ing|ed) from server:"),
    re.compile(r"Host activate:\s+Idle"),
)

DEADLOCK_COMPAT_MARKER = "compatdata/1422450"


def _close_inherited_fds() -> None:
    """Close any inherited file descriptors >= 3 (e.g. Steam reaper pipes)."""
    try:
        fds = [int(x) for x in os.listdir("/proc/self/fd") if x.isdigit() and int(x) >= 3]
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
    except OSError:
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        max_fd = min(soft if soft > 0 else 1024, 65536)
        os.closerange(3, max_fd)


def _is_deadlock_wineserver(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            if DEADLOCK_COMPAT_MARKER.encode() in f.read():
                return True
    except OSError:
        pass
    try:
        if DEADLOCK_COMPAT_MARKER in os.readlink(f"/proc/{pid}/cwd"):
            return True
    except OSError:
        pass
    return False


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _read_int(path: str, default: int = 0) -> int:
    s = _read_text(path).strip()
    try:
        return int(s)
    except ValueError:
        return default


def find_drm_amdgpu_card() -> Optional[str]:
    for d in sorted(glob.glob("/sys/class/drm/card*/device")):
        if os.path.isfile(os.path.join(d, "mem_info_vram_total")):
            return d
    return None


def read_gpu_stats(card_dir: Optional[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not card_dir:
        return out
    vram_tot = _read_int(os.path.join(card_dir, "mem_info_vram_total"))
    vram_used = _read_int(os.path.join(card_dir, "mem_info_vram_used"))
    vis_used = _read_int(os.path.join(card_dir, "mem_info_vis_vram_used"))
    gtt_tot = _read_int(os.path.join(card_dir, "mem_info_gtt_total"))
    gtt_used = _read_int(os.path.join(card_dir, "mem_info_gtt_used"))
    out["vram_total_mib"] = round(vram_tot / 1048576, 1)
    out["vram_used_mib"] = round(vram_used / 1048576, 1)
    out["vram_used_pct"] = round(100.0 * vram_used / vram_tot, 1) if vram_tot else 0.0
    out["vis_vram_used_mib"] = round(vis_used / 1048576, 1)
    out["gtt_total_mib"] = round(gtt_tot / 1048576, 1)
    out["gtt_used_mib"] = round(gtt_used / 1048576, 1)
    out["dpm_level"] = _read_text(os.path.join(card_dir, "power_dpm_force_performance_level")).strip()

    # GPU temps from hwmon
    for hm in sorted(glob.glob(os.path.join(card_dir, "hwmon/hwmon*"))):
        for idx in (1, 2, 3):
            lbl = _read_text(os.path.join(hm, f"temp{idx}_label")).strip().lower()
            val = _read_int(os.path.join(hm, f"temp{idx}_input"), -1)
            if lbl and val >= 0:
                out[f"temp_{lbl}_c"] = round(val / 1000.0, 1)
    return out


def read_meminfo() -> Dict[str, float]:
    wanted = {
        "MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached",
        "SwapTotal", "SwapFree", "GPUActive", "GPUReclaim",
        "DirectMap4k", "DirectMap2M", "DirectMap1G", "PageTables", "Slab",
    }
    res: Dict[str, float] = {}
    for line in _read_text("/proc/meminfo").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            k = parts[0].rstrip(":")
            if k in wanted:
                try:
                    res[k + "_mib"] = round(int(parts[1]) / 1024.0, 1)
                except ValueError:
                    pass
    return res


def read_vmstat() -> Dict[str, int]:
    res: Dict[str, int] = {}
    keyset = set(VMSTAT_KEYS)
    for line in _read_text("/proc/vmstat").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in keyset:
            try:
                res[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return res


def read_buddyinfo_normal() -> Dict[str, int]:
    for line in _read_text("/proc/buddyinfo").splitlines():
        if "zone   Normal" in line or "zone Normal" in line:
            nums = [int(x) for x in line.split()[4:]]
            return {f"order_{i}": nums[i] for i in range(len(nums))}
    return {}


def read_psi() -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for kind in ("memory", "io", "cpu"):
        txt = _read_text(f"/proc/pressure/{kind}")
        d: Dict[str, int] = {}
        for line in txt.splitlines():
            parts = line.split()
            if not parts:
                continue
            scope = parts[0]  # some / full
            for kv in parts[1:]:
                if kv.startswith("total="):
                    try:
                        d[f"{scope}_total_us"] = int(kv.split("=", 1)[1])
                    except ValueError:
                        pass
        if d:
            out[kind] = d
    return out


def read_zram0() -> Dict[str, Any]:
    raw = _read_text("/sys/block/zram0/mm_stat").split()
    if len(raw) < 5:
        return {}
    orig, compr, mem_used, _, mem_max = (int(raw[i]) for i in range(5))
    return {
        "orig_mib": round(orig / 1048576, 1),
        "compr_mib": round(compr / 1048576, 1),
        "mem_used_mib": round(mem_used / 1048576, 1),
        "mem_max_mib": round(mem_max / 1048576, 1),
        "ratio": round(orig / compr, 2) if compr > 0 else 0.0,
        "algo": _read_text("/sys/block/zram0/comp_algorithm").strip(),
    }


def read_vm_knobs() -> Dict[str, Any]:
    return {
        "watermark_scale_factor": _read_int("/proc/sys/vm/watermark_scale_factor"),
        "compaction_proactiveness": _read_int("/proc/sys/vm/compaction_proactiveness"),
        "swappiness": _read_int("/proc/sys/vm/swappiness"),
        "thp_enabled": _read_text("/sys/kernel/mm/transparent_hugepage/enabled").strip(),
        "thp_defrag": _read_text("/sys/kernel/mm/transparent_hugepage/defrag").strip(),
        "khugepaged_defrag": _read_int("/sys/kernel/mm/transparent_hugepage/khugepaged/defrag"),
        "scx_state": _read_text("/sys/kernel/sched_ext/state").strip() or "none",
        "scx_ops": _read_text("/sys/kernel/sched_ext/root/ops").strip() or "none",
    }


def read_hypr_monitors() -> List[Dict[str, Any]]:
    try:
        res = subprocess.run(
            ["hyprctl", "monitors", "-j"],
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            mons = json.loads(res.stdout)
            return [
                {
                    "name": m.get("name"),
                    "width": m.get("width"),
                    "height": m.get("height"),
                    "refreshRate": round(float(m.get("refreshRate", 0)), 2),
                    "vrr": m.get("vrr"),
                }
                for m in mons
            ]
    except Exception:
        pass
    return []


def _parse_proc_status(pid: int) -> Dict[str, Any]:
    txt = _read_text(f"/proc/{pid}/status")
    if not txt:
        return {}
    out: Dict[str, Any] = {"pid": pid}
    for line in txt.splitlines():
        if line.startswith("Name:"):
            out["name"] = line.split(":", 1)[1].strip()
        elif line.startswith(("VmRSS:", "VmSwap:", "VmSize:", "VmPeak:", "Threads:")):
            k, v = line.split(":", 1)
            toks = v.split()
            if toks:
                try:
                    val = int(toks[0])
                    if k == "Threads":
                        out["threads"] = val
                    else:
                        out[k.lower() + "_mib"] = round(val / 1024.0, 1)
                except ValueError:
                    pass
    return out


def _count_fds(pid: int) -> int:
    try:
        return len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        return -1


def _inspect_maps(pid: int) -> Dict[str, Any]:
    """Lightweight read of /proc/<pid>/maps (NOT smaps) to track VMA & renderD128 growth."""
    txt = _read_text(f"/proc/{pid}/maps")
    if not txt:
        return {}
    total_vmas = 0
    render_vmas = 0
    heap_bytes = 0
    for line in txt.splitlines():
        total_vmas += 1
        if "renderD128" in line:
            render_vmas += 1
        elif line.rstrip().endswith("[heap]"):
            rng = line.split(" ", 1)[0]
            try:
                lo, hi = rng.split("-")
                heap_bytes += int(hi, 16) - int(lo, 16)
            except ValueError:
                pass
    return {
        "total_vmas": total_vmas,
        "renderd128_vmas": render_vmas,
        "glibc_heap_mib": round(heap_bytes / 1048576, 1),
    }


def _scan_process_drm_vram() -> Tuple[Dict[str, float], Dict[str, float]]:
    """Sum unique DRM client VRAM & GTT MiB per process comm from /proc/*/fdinfo."""
    seen_clients: Dict[Tuple[int, str], Tuple[str, float, float]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        fdinfo_dir = f"/proc/{pid}/fdinfo"
        try:
            fds = os.listdir(fdinfo_dir)
        except OSError:
            continue
        comm = _read_text(f"/proc/{pid}/comm").strip() or entry
        for fd in fds:
            txt = _read_text(os.path.join(fdinfo_dir, fd))
            if "drm-memory-vram:" not in txt:
                continue
            cid = ""
            vram_kib = 0.0
            gtt_kib = 0.0
            for line in txt.splitlines():
                if line.startswith("drm-client-id:"):
                    cid = line.split(":", 1)[1].strip()
                elif line.startswith("drm-memory-vram:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        val = float(parts[1])
                        unit = parts[2] if len(parts) >= 3 else "KiB"
                        vram_kib = val * 1024.0 if unit == "MiB" else (val / 1024.0 if unit == "B" else val)
                elif line.startswith("drm-memory-gtt:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        val = float(parts[1])
                        unit = parts[2] if len(parts) >= 3 else "KiB"
                        gtt_kib = val * 1024.0 if unit == "MiB" else (val / 1024.0 if unit == "B" else val)
            key = (pid, cid or fd)
            if key not in seen_clients:
                seen_clients[key] = (comm, vram_kib / 1024.0, gtt_kib / 1024.0)

    by_comm_vram: Dict[str, float] = collections.defaultdict(float)
    by_comm_gtt: Dict[str, float] = collections.defaultdict(float)
    for comm, v, g in seen_clients.values():
        by_comm_vram[comm] += v
        by_comm_gtt[comm] += g
    return (
        {k: round(v, 1) for k, v in sorted(by_comm_vram.items(), key=lambda x: -x[1]) if v >= 10.0},
        {k: round(v, 1) for k, v in sorted(by_comm_gtt.items(), key=lambda x: -x[1]) if v >= 10.0},
    )


def find_target_pids() -> Dict[str, List[int]]:
    hits: Dict[str, List[int]] = {"deadlock": [], "wineserver": [], "hyprland": []}
    all_wineservers: List[int] = []
    scoped_wineservers: List[int] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        comm = _read_text(f"/proc/{pid}/comm").strip()
        if comm == "deadlock.exe":
            hits["deadlock"].append(pid)
        elif comm == "wineserver":
            all_wineservers.append(pid)
            if _is_deadlock_wineserver(pid):
                scoped_wineservers.append(pid)
        elif comm == "Hyprland":
            hits["hyprland"].append(pid)
        elif comm in ("MainThrd", "wine64-preloader"):
            cmd = _read_text(f"/proc/{pid}/cmdline")
            if "deadlock.exe" in cmd:
                hits["deadlock"].append(pid)
    if scoped_wineservers:
        hits["wineserver"] = scoped_wineservers
    elif len(all_wineservers) == 1:
        hits["wineserver"] = all_wineservers
    return hits


def scan_mod_health() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    gi = _read_text(GAMEINFO_PATH)
    if gi:
        m_unpause = re.search(r'"vulkan_unpause_workers_after_each_texture_deallocation"\s+"([^"]+)"', gi)
        m_budget = re.search(r'"r_texture_budget_threshold"\s+"([^"]+)"', gi)
        m_defrag = re.search(r'^\s*"?VulkanDefrag"?\s+"?(\d+)"?', gi, re.MULTILINE)
        out["vk_unpause_after_dealloc"] = m_unpause.group(1) if m_unpause else "default(false)"
        out["r_texture_budget_threshold"] = m_budget.group(1) if m_budget else "default(0.90)"
        out["vulkan_defrag"] = m_defrag.group(1) if m_defrag else "unset"
    large_addons = []
    if os.path.isdir(ADDONS_DIR):
        for fn in sorted(os.listdir(ADDONS_DIR)):
            if fn.endswith(".vpk"):
                sz = os.path.getsize(os.path.join(ADDONS_DIR, fn))
                if sz >= 100 * 1048576:
                    large_addons.append({"file": fn, "size_mib": round(sz / 1048576, 1)})
    out["large_addons_ge_100mib"] = large_addons

    # Boot-path health: a custom "Game citadel/..." entry without explicit
    # Mod/Write entries for citadel & core makes the engine resolve
    # LegacyUserSettingsPathID="MOD" to that custom path, so user_keys_default
    # is not found → fatal "unable to read default keybindings configuration".
    if gi:
        has_custom_game = bool(re.search(r"^[ \t]*Game[ \t]+citadel/(?!citadel\b|core\b)\S+", gi, re.MULTILINE))
        has_modwrite = all(
            re.search(rf"^[ \t]*{kind}[ \t]+{key}[ \t]*$", gi, re.MULTILINE)
            for kind, key in (("Mod", "citadel"), ("Write", "citadel"), ("Mod", "core"), ("Write", "core"))
        )
        out["boot_paths_ok"] = has_modwrite
        out["boot_paths_warning"] = (
            "custom Game search path without Mod/Write boot entries — user_keys_default crash risk"
            if (has_custom_game and not has_modwrite) else ""
        )

    return out


class ConsoleTailer:
    """Incrementally reads citadel/console.log to count engine warnings & detect match boundaries."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.inode: Optional[int] = None
        self.offset: int = 0
        self.in_match: bool = False
        self.reset_counters()
        self._seek_end()

    def reset_counters(self) -> None:
        self.counters: Dict[str, int] = {
            "vma_defrag_start": 0,
            "vma_defrag_break": 0,
            "error_texture": 0,
            "blocking_load": 0,
            "panorama_warn": 0,
            "gpu_mem_stats_lines": 0,
        }
        self.last_gpu_mem_excerpt: List[str] = []

    def _seek_end(self) -> None:
        try:
            st = os.stat(self.path)
            self.inode = st.st_ino
            self.offset = st.st_size
        except OSError:
            self.inode = None
            self.offset = 0

    def poll(self) -> List[str]:
        """Returns list of events detected: 'match_start', 'match_end'."""
        events: List[str] = []
        try:
            st = os.stat(self.path)
        except OSError:
            return events
        if self.inode != st.st_ino or st.st_size < self.offset:
            self.inode = st.st_ino
            self.offset = 0
        if st.st_size == self.offset:
            return events

        chunk_max = 4 * 1048576
        try:
            with open(self.path, "rb") as f:
                while self.offset < st.st_size:
                    f.seek(self.offset)
                    to_read = min(st.st_size - self.offset, chunk_max)
                    chunk = f.read(to_read)
                    if not chunk:
                        break
                    pos_after_read = self.offset + len(chunk)
                    reached_eof = len(chunk) < chunk_max or pos_after_read >= st.st_size
                    last_nl = chunk.rfind(b"\n")
                    if last_nl == -1:
                        if len(chunk) >= chunk_max:
                            # Pathological >4 MiB line without newline; consume to prevent stall.
                            complete = chunk
                            self.offset += len(chunk)
                        else:
                            # Trailing partial line at EOF; wait for newline on next poll.
                            break
                    else:
                        complete = chunk[: last_nl + 1]
                        self.offset += last_nl + 1

                    for line in complete.decode("utf-8", errors="ignore").splitlines():
                        if "VMA starting defragmentation" in line:
                            self.counters["vma_defrag_start"] += 1
                        elif "VMA breaking defragmentation" in line:
                            self.counters["vma_defrag_break"] += 1
                        elif "returning error texture" in line:
                            self.counters["error_texture"] += 1
                        elif "Performing blocking load" in line:
                            self.counters["blocking_load"] += 1
                        elif "[Panorama]" in line and "warning" in line.lower():
                            self.counters["panorama_warn"] += 1
                        elif any(k in line for k in ("Texture Pool", "GPU Memory", "VMA", "Fragmentation")):
                            self.counters["gpu_mem_stats_lines"] += 1
                            self.last_gpu_mem_excerpt.append(line.strip()[:160])
                            if len(self.last_gpu_mem_excerpt) > 12:
                                self.last_gpu_mem_excerpt.pop(0)

                        if not self.in_match and any(p.search(line) for p in MATCH_START_PATTERNS):
                            self.in_match = True
                            events.append("match_start")
                        elif self.in_match and any(p.search(line) for p in MATCH_END_PATTERNS):
                            self.in_match = False
                            events.append("match_end")

                    if reached_eof:
                        break
        except OSError:
            return events
        return events


def read_match_marker_mtimes() -> Dict[str, float]:
    """Fallback match-end detector (`account_*.stats`) even when -condebug is NOT enabled."""
    res: Dict[str, float] = {}
    for p in glob.glob(os.path.join(CITADEL_DIR, "account_*.stats")):
        try:
            res[os.path.basename(p)] = os.path.getmtime(p)
        except OSError:
            pass
    return res


def compute_deltas(prev: Optional[Dict[str, Any]], cur: Dict[str, Any]) -> Dict[str, Any]:
    if not prev:
        return {}
    d_vm: Dict[str, int] = {}
    p_vm = prev.get("vmstat", {})
    for k, v in cur.get("vmstat", {}).items():
        if k in p_vm:
            d_vm[k] = v - p_vm[k]
    d_psi: Dict[str, float] = {}
    for kind in ("memory", "io"):
        for scope in ("some_total_us", "full_total_us"):
            pv = prev.get("psi", {}).get(kind, {}).get(scope)
            cv = cur.get("psi", {}).get(kind, {}).get(scope)
            if pv is not None and cv is not None:
                d_psi[f"{kind}_{scope.replace('_total_us', '')}_ms"] = round((cv - pv) / 1000.0, 2)
    d_dl: Dict[str, Any] = {}
    p_dl = prev.get("deadlock") or {}
    c_dl = cur.get("deadlock") or {}
    for k in ("vmrss_mib", "vmswap_mib", "total_vmas", "renderd128_vmas", "glibc_heap_mib", "fds"):
        if k in p_dl and k in c_dl and isinstance(p_dl[k], (int, float)) and isinstance(c_dl[k], (int, float)):
            d_dl[k] = round(c_dl[k] - p_dl[k], 1) if isinstance(c_dl[k], float) else (c_dl[k] - p_dl[k])
    d_ws_fds = None
    if prev.get("wineserver") and cur.get("wineserver"):
        pf = prev["wineserver"].get("fds", -1)
        cf = cur["wineserver"].get("fds", -1)
        if pf >= 0 and cf >= 0:
            d_ws_fds = cf - pf
    return {
        "vmstat": d_vm,
        "psi_ms": d_psi,
        "deadlock": d_dl,
        "wineserver_fds": d_ws_fds,
    }


def classify_flags(snap: Dict[str, Any], delta_prev: Dict[str, Any]) -> List[str]:
    flags: List[str] = []
    gpu = snap.get("gpu", {})
    if gpu.get("vram_used_pct", 0) >= 85.0:
        flags.append(f"VRAM_PRESSURE({gpu['vram_used_mib']:.0f}/{gpu['vram_total_mib']:.0f}MiB={gpu['vram_used_pct']}%)")
    if gpu.get("gtt_used_mib", 0) >= 2048.0:
        flags.append(f"HIGH_GTT_SPILL({gpu['gtt_used_mib']:.0f}MiB)")

    dl = snap.get("deadlock") or {}
    if dl.get("vmswap_mib", 0) >= 100.0:
        flags.append(f"DEADLOCK_SWAPPED({dl['vmswap_mib']:.0f}MiB)")
    hy = snap.get("hyprland") or {}
    if hy.get("vmswap_mib", 0) >= 16.0:
        flags.append(f"HYPRLAND_SWAPPED({hy['vmswap_mib']:.0f}MiB)")

    dvm = delta_prev.get("vmstat", {})
    alloc_stalls = dvm.get("allocstall_normal", 0) + dvm.get("allocstall_movable", 0)
    if alloc_stalls >= 10:
        flags.append(f"DIRECT_RECLAIM_STALLS(+{alloc_stalls})")
    if dvm.get("compact_stall", 0) >= 10:
        flags.append(f"COMPACT_STALLS(+{dvm['compact_stall']})")
    dpsi = delta_prev.get("psi_ms", {})
    if dpsi.get("memory_full_ms", 0) >= 50.0:
        flags.append(f"PSI_MEM_FREEZE(+{dpsi['memory_full_ms']}ms)")

    ddl = delta_prev.get("deadlock", {})
    if ddl.get("renderd128_vmas", 0) >= 500:
        flags.append(f"RENDERD128_VMA_GROWTH(+{ddl['renderd128_vmas']})")
    if (delta_prev.get("wineserver_fds") or 0) >= 2000:
        flags.append(f"NTSYNC_FD_GROWTH(+{delta_prev['wineserver_fds']})")

    buddy = snap.get("buddy_normal", {})
    if buddy and buddy.get("order_9", 0) == 0 and buddy.get("order_10", 0) == 0:
        flags.append("NO_2MB_THP_BLOCKS_FREE")

    mons = snap.get("monitors", [])
    if any(m.get("name") == "HDMI-A-1" for m in mons):
        flags.append("DUAL_MONITOR_4K_HDMI_ACTIVE")

    mh = snap.get("mod_health", {})
    if mh.get("vk_unpause_after_dealloc") == "true":
        flags.append("INVERTED_VK_UNPAUSE_CONVAR")
    if mh.get("large_addons_ge_100mib"):
        names = ",".join(f"{a['file']}({a['size_mib']:.0f}M)" for a in mh["large_addons_ge_100mib"])
        flags.append(f"LARGE_ADDONS({names})")

    con = snap.get("console_window") or {}
    if con.get("vma_defrag_break", 0) > 0 or con.get("vma_defrag_start", 0) >= 3:
        flags.append(f"VMA_DEFRAG(start={con.get('vma_defrag_start',0)},break={con.get('vma_defrag_break',0)})")
    if con.get("error_texture", 0) >= 10:
        flags.append(f"ERROR_TEXTURES(+{con['error_texture']})")
    return flags


def capture_snapshot(
    label: str,
    match_idx: int,
    card_dir: Optional[str],
    tailer: Optional[ConsoleTailer],
    prev_snap: Optional[Dict[str, Any]],
    base_snap: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    pids = find_target_pids()
    dl_info: Optional[Dict[str, Any]] = None
    if pids["deadlock"]:
        dpid = max(pids["deadlock"], key=lambda p: _parse_proc_status(p).get("vmrss_mib", 0.0))
        parsed = _parse_proc_status(dpid)
        if parsed:
            parsed["fds"] = _count_fds(dpid)
            parsed.update(_inspect_maps(dpid))
            dl_info = parsed

    ws_info: Optional[Dict[str, Any]] = None
    if pids["wineserver"]:
        wpid = pids["wineserver"][0]
        parsed = _parse_proc_status(wpid)
        if parsed:
            parsed["fds"] = _count_fds(wpid)
            ws_info = parsed

    hy_info: Optional[Dict[str, Any]] = None
    if pids["hyprland"]:
        parsed = _parse_proc_status(pids["hyprland"][0])
        if parsed:
            hy_info = parsed

    vram_by_proc, gtt_by_proc = _scan_process_drm_vram()
    con_window = dict(tailer.counters) if tailer else {}
    con_excerpt = list(tailer.last_gpu_mem_excerpt) if tailer else []

    snap: Dict[str, Any] = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "epoch": round(time.time(), 2),
        "label": label,
        "match_index": match_idx,
        "gpu": read_gpu_stats(card_dir),
        "drm_vram_by_proc_mib": vram_by_proc,
        "drm_gtt_by_proc_mib": gtt_by_proc,
        "meminfo": read_meminfo(),
        "zram0": read_zram0(),
        "vmstat": read_vmstat(),
        "buddy_normal": read_buddyinfo_normal(),
        "psi": read_psi(),
        "vm_knobs": read_vm_knobs(),
        "monitors": read_hypr_monitors(),
        "deadlock": dl_info,
        "wineserver": ws_info,
        "hyprland": hy_info,
        "mod_health": scan_mod_health(),
        "console_window": con_window,
        "console_gpu_excerpt": con_excerpt,
    }
    snap["delta_prev"] = compute_deltas(prev_snap, snap)
    snap["delta_base"] = compute_deltas(base_snap, snap)
    snap["flags"] = classify_flags(snap, snap["delta_prev"])
    return snap


def format_snapshot_text(snap: Dict[str, Any]) -> str:
    lines: List[str] = []
    bar = "=" * 78
    lines.append(bar)
    lines.append(f"[{snap['ts']}] SNAPSHOT: {snap['label']} (match #{snap['match_index']})")
    lines.append(bar)

    g = snap.get("gpu", {})
    if g:
        temps = ", ".join(f"{k.replace('temp_','').replace('_c','')}={v}C" for k, v in g.items() if k.startswith("temp_"))
        lines.append(
            f"GPU   : VRAM {g.get('vram_used_mib',0):.1f}/{g.get('vram_total_mib',0):.1f} MiB "
            f"({g.get('vram_used_pct',0):.1f}%) | GTT {g.get('gtt_used_mib',0):.1f}/{g.get('gtt_total_mib',0):.1f} MiB | "
            f"DPM={g.get('dpm_level','?')} | {temps}"
        )
    vprocs = snap.get("drm_vram_by_proc_mib", {})
    if vprocs:
        top = ", ".join(f"{k}:{v:.0f}M" for k, v in list(vprocs.items())[:8])
        lines.append(f"VRAMs : {top}")

    dl = snap.get("deadlock")
    if dl:
        lines.append(
            f"DL    : pid={dl.get('pid','?')} RSS={dl.get('vmrss_mib',0):.1f} MiB | Swap={dl.get('vmswap_mib',0):.1f} MiB | "
            f"VMAs={dl.get('total_vmas',0)} (renderD128={dl.get('renderd128_vmas',0)}) | "
            f"glibc[heap]={dl.get('glibc_heap_mib',0):.1f} MiB | FDs={dl.get('fds',-1)} | Thr={dl.get('threads',0)}"
        )
    else:
        lines.append("DL    : (not running)")

    ws = snap.get("wineserver")
    hy = snap.get("hyprland")
    aux = []
    if ws:
        aux.append(f"wineserver(pid={ws.get('pid','?')}, FDs={ws.get('fds',-1)}, RSS={ws.get('vmrss_mib',0):.1f}M)")
    if hy:
        aux.append(f"Hyprland(RSS={hy.get('vmrss_mib',0):.1f}M, Swap={hy.get('vmswap_mib',0):.1f}M)")
    if aux:
        lines.append("AUX   : " + " | ".join(aux))

    mi = snap.get("meminfo", {})
    zr = snap.get("zram0", {})
    lines.append(
        f"RAM   : Avail={mi.get('MemAvailable_mib',0):.0f}/{mi.get('MemTotal_mib',0):.0f} MiB | "
        f"Free={mi.get('MemFree_mib',0):.0f} MiB | GPUActive={mi.get('GPUActive_mib',0):.0f}M | "
        f"GPUReclaim={mi.get('GPUReclaim_mib',0):.0f}M | DirectMap4k={mi.get('DirectMap4k_mib',0)/1024:.1f}GiB"
    )
    if zr:
        lines.append(
            f"ZRAM0 : orig={zr['orig_mib']:.0f}M -> compr={zr['compr_mib']:.0f}M "
            f"(used={zr['mem_used_mib']:.0f}M, peak={zr['mem_max_mib']:.0f}M, ratio={zr['ratio']}x)"
        )

    buddy = snap.get("buddy_normal", {})
    if buddy:
        hi = " ".join(f"o{i}={buddy.get(f'order_{i}',0)}" for i in range(6, 11))
        lines.append(f"BUDDY : Normal high-order free blocks: {hi} (o9=2MB THP, o10=4MB)")

    kn = snap.get("vm_knobs", {})
    mons = ", ".join(f"{m['name']}({m['width']}x{m['height']}@{m['refreshRate']},vrr={m['vrr']})" for m in snap.get("monitors", []))
    lines.append(
        f"KNOBS : wmark={kn.get('watermark_scale_factor')} compact_proact={kn.get('compaction_proactiveness')} "
        f"swappiness={kn.get('swappiness')} scx={kn.get('scx_ops')} | Monitors: {mons or 'n/a'}"
    )

    mh = snap.get("mod_health", {})
    lines.append(
        f"MOD   : vk_unpause={mh.get('vk_unpause_after_dealloc')} | "
        f"tex_budget={mh.get('r_texture_budget_threshold')} | VulkanDefrag={mh.get('vulkan_defrag')}"
    )
    if mh.get("boot_paths_warning"):
        lines.append(f"GIWARN: {mh['boot_paths_warning']}")

    dp = snap.get("delta_prev") or {}
    if dp.get("vmstat"):
        dv = dp["vmstat"]
        dpsi = dp.get("psi_ms", {})
        ddl = dp.get("deadlock", {})
        lines.append(
            f"DELTA : allocstall=+{dv.get('allocstall_normal',0)+dv.get('allocstall_movable',0)} "
            f"pgsteal_direct=+{dv.get('pgsteal_direct',0)} compact_stall=+{dv.get('compact_stall',0)} "
            f"thp_alloc/fb=+{dv.get('thp_fault_alloc',0)}/+{dv.get('thp_fault_fallback',0)} "
            f"pswpin/out=+{dv.get('pswpin',0)}/+{dv.get('pswpout',0)}"
        )
        psi_line = (
            f"PSI d : mem_some=+{dpsi.get('memory_some_ms',0)}ms mem_full=+{dpsi.get('memory_full_ms',0)}ms | "
            f"io_full=+{dpsi.get('io_full_ms',0)}ms"
        )
        if ddl:
            ws_fds = dp.get("wineserver_fds")
            ws_str = f"{ws_fds:+d}" if isinstance(ws_fds, int) else "n/a"
            psi_line += (
                f" | DL_d(RSS={ddl.get('vmrss_mib',0):+}M, "
                f"Swap={ddl.get('vmswap_mib',0):+}M, renderD128_VMA={ddl.get('renderd128_vmas',0):+}, "
                f"ws_fds={ws_str})"
            )
        lines.append(psi_line)

    ds = snap.get("delta_session") or {}
    ds_dl = ds.get("deadlock") or {}
    if ds_dl:
        ws_fds = ds.get("wineserver_fds")
        ws_str = f"{ws_fds:+d}" if isinstance(ws_fds, int) else "n/a"
        lines.append(
            f"SESS d: DL_init->last(RSS={ds_dl.get('vmrss_mib',0):+}M, "
            f"Swap={ds_dl.get('vmswap_mib',0):+}M, renderD128_VMA={ds_dl.get('renderd128_vmas',0):+}, "
            f"ws_fds={ws_str})"
        )

    con = snap.get("console_window") or {}
    if any(con.values()):
        lines.append(
            f"S2LOG : vma_defrag(start={con.get('vma_defrag_start',0)},break={con.get('vma_defrag_break',0)}) | "
            f"err_tex={con.get('error_texture',0)} | blocking_load={con.get('blocking_load',0)} | "
            f"panorama_warn={con.get('panorama_warn',0)}"
        )

    flags = snap.get("flags", [])
    lines.append("FLAGS : " + (" | ".join(flags) if flags else "CLEAN (no stutter triggers tripped)"))
    lines.append("")
    return "\n".join(lines)


def write_snapshot(log_path: str, jsonl_path: str, snap: Dict[str, Any], echo: bool = False) -> None:
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    txt = format_snapshot_text(snap)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(txt + "\n")
    with open(jsonl_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(snap, separators=(",", ":")) + "\n")
    if echo:
        print(txt, flush=True)


def run_watch(poll_sec: float, wait_start_sec: float, echo: bool, c2_guard_us: int = 0) -> None:
    _close_inherited_fds()
    os.makedirs(DIAG_DIR, exist_ok=True)

    lock_path = os.path.join(DIAG_DIR, ".watch.lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        return

    try:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(DIAG_DIR, f"session_{stamp}.log")
        jsonl_path = os.path.join(DIAG_DIR, f"session_{stamp}.jsonl")
        latest_link = os.path.join(DIAG_DIR, "latest.log")
        tmp_link = os.path.join(DIAG_DIR, f".latest.{os.getpid()}.tmp")
        try:
            if os.path.lexists(tmp_link):
                os.unlink(tmp_link)
            os.symlink(os.path.basename(log_path), tmp_link)
            os.replace(tmp_link, latest_link)
        except OSError:
            try:
                if os.path.lexists(tmp_link):
                    os.unlink(tmp_link)
            except OSError:
                pass

        card_dir = find_drm_amdgpu_card()
        tailer = ConsoleTailer(CONSOLE_LOG_PATH)
        marker_mtimes = read_match_marker_mtimes()

        def _join_qos_slice(pid: int) -> None:
            if not os.path.exists("/usr/local/bin/deadlock-join-qos"):
                return
            try:
                cg = _read_text(f"/proc/{pid}/cgroup")
                if "/deadlock-qos.slice" in cg:
                    return
                subprocess.run(
                    ["sudo", "-n", "/usr/local/bin/deadlock-join-qos", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                    check=False,
                )
            except Exception:
                pass

        def _migrate_early_proton_children() -> None:
            """Migrate Steam's reaper/pv-adverb/proton (spawned inside app-steam-app1422450-*.scope)
            into /deadlock-qos.slice BEFORE deadlock.exe allocates its VRAM/RAM."""
            for entry in os.listdir("/proc"):
                if not entry.isdigit():
                    continue
                pid = int(entry)
                cg = _read_text(f"/proc/{pid}/cgroup")
                if "app-steam-app1422450" in cg:
                    _join_qos_slice(pid)

        # Wait briefly for deadlock.exe if launched via wrapper (poll fast so we catch
        # Steam's app-steam-app1422450-*.scope before deadlock.exe initializes Vulkan!)
        t0 = time.time()
        base_snap = capture_snapshot("PRE_LAUNCH_BASELINE", 0, card_dir, tailer, None, None)
        write_snapshot(log_path, jsonl_path, base_snap, echo=echo)
        prev_snap = base_snap

        while not find_target_pids()["deadlock"] and (time.time() - t0) < wait_start_sec:
            _migrate_early_proton_children()
            time.sleep(0.2)

        dl_pids = find_target_pids()
        if not dl_pids["deadlock"]:
            return
        _join_qos_slice(dl_pids["deadlock"])
        if dl_pids.get("wineserver"):
            _join_qos_slice(dl_pids["wineserver"])

        # H8 (Red-Team verified): hold /dev/cpu_dma_latency open at 15us ONLY while Deadlock runs
        # (forbids 18us Zen 3 C2 entry while keeping C1 Boost headroom; zero idle desktop power cost)
        dma_fd = None
        if c2_guard_us > 0:
            try:
                dma_fd = os.open("/dev/cpu_dma_latency", os.O_WRONLY)
                os.write(dma_fd, struct.pack("<i", c2_guard_us))
            except OSError:
                dma_fd = None

        match_idx = 0
        manual_trigger = [False]
        stop_flag = [False]
        last_post_match_ts = 0.0
        init_snap: Optional[Dict[str, Any]] = None
        last_live_dl: Optional[Dict[str, Any]] = None
        last_live_ws: Optional[Dict[str, Any]] = None

        def _on_usr1(_sig, _frame):
            manual_trigger[0] = True

        def _on_term(_sig, _frame):
            stop_flag[0] = True

        signal.signal(signal.SIGUSR1, _on_usr1)
        signal.signal(signal.SIGTERM, _on_term)
        signal.signal(signal.SIGINT, _on_term)

        try:
            # Initial in-process snapshot once Deadlock has initialized (15s after PID appears)
            time.sleep(15.0)
            if find_target_pids()["deadlock"]:
                tailer.poll()
                init_snap = capture_snapshot("GAME_INIT", 0, card_dir, tailer, prev_snap, base_snap)
                if dma_fd is not None:
                    init_snap["c2_guard_us"] = c2_guard_us
                write_snapshot(log_path, jsonl_path, init_snap, echo=echo)
                prev_snap = init_snap
                if init_snap.get("deadlock"):
                    last_live_dl = init_snap["deadlock"]
                if init_snap.get("wineserver"):
                    last_live_ws = init_snap["wineserver"]
                tailer.reset_counters()
                marker_mtimes = read_match_marker_mtimes()

            while not stop_flag[0]:
                time.sleep(poll_sec)
                pids = find_target_pids()
                if not pids["deadlock"]:
                    break

                # Track latest live Deadlock & wineserver stats for SESSION_EXIT growth reporting
                dpid = max(pids["deadlock"], key=lambda p: _parse_proc_status(p).get("vmrss_mib", 0.0))
                live_dl = _parse_proc_status(dpid)
                if live_dl:
                    live_dl["fds"] = _count_fds(dpid)
                    live_dl.update(_inspect_maps(dpid))
                    last_live_dl = live_dl
                if pids["wineserver"]:
                    wpid = pids["wineserver"][0]
                    live_ws = _parse_proc_status(wpid)
                    if live_ws:
                        live_ws["fds"] = _count_fds(wpid)
                        last_live_ws = live_ws

                events = tailer.poll()
                now = time.time()

                # Fallback: account_*.stats updated (debounced 90s alongside match_end)
                new_mtimes = read_match_marker_mtimes()
                stats_bumped = any(
                    new_mtimes.get(k, 0) > marker_mtimes.get(k, 0)
                    for k in new_mtimes
                )
                marker_mtimes = new_mtimes

                if ("match_end" in events or stats_bumped) and (now - last_post_match_ts) >= 90.0:
                    match_idx += 1
                    # Wait 3s for post-match cleanup/eviction to settle
                    time.sleep(3.0)
                    tailer.poll()
                    tailer.in_match = False
                    last_post_match_ts = time.time()
                    marker_mtimes = read_match_marker_mtimes()
                    snap = capture_snapshot(f"POST_MATCH_{match_idx}", match_idx, card_dir, tailer, prev_snap, base_snap)
                    if dma_fd is not None:
                        snap["c2_guard_us"] = c2_guard_us
                    write_snapshot(log_path, jsonl_path, snap, echo=echo)
                    prev_snap = snap
                    if snap.get("deadlock"):
                        last_live_dl = snap["deadlock"]
                    if snap.get("wineserver"):
                        last_live_ws = snap["wineserver"]
                    tailer.reset_counters()
                elif manual_trigger[0]:
                    manual_trigger[0] = False
                    tailer.poll()
                    snap = capture_snapshot(f"MANUAL_SNAPSHOT_{match_idx}", match_idx, card_dir, tailer, prev_snap, base_snap)
                    if dma_fd is not None:
                        snap["c2_guard_us"] = c2_guard_us
                    write_snapshot(log_path, jsonl_path, snap, echo=echo)
                    prev_snap = snap
                    if snap.get("deadlock"):
                        last_live_dl = snap["deadlock"]
                    if snap.get("wineserver"):
                        last_live_ws = snap["wineserver"]
        finally:
            if dma_fd is not None:
                try:
                    os.close(dma_fd)
                except OSError:
                    pass

        tailer.poll()
        exit_snap = capture_snapshot("SESSION_EXIT", match_idx, card_dir, tailer, prev_snap, base_snap)
        if init_snap and last_live_dl:
            exit_snap["delta_session"] = compute_deltas(
                init_snap,
                {"deadlock": last_live_dl, "wineserver": last_live_ws},
            )
        write_snapshot(log_path, jsonl_path, exit_snap, echo=echo)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def main() -> None:
    ap = argparse.ArgumentParser(description="Deadlock Post-Match Stutter & VRAM/RAM/VM Diagnostics Logger")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Capture one immediate snapshot into diag_logs/ and print it")
    mode.add_argument("--watch", action="store_true", help="Watch a Deadlock session and log after every match")
    ap.add_argument("--poll-sec", type=float, default=5.0, help="Background poll interval in seconds (default: 5.0)")
    ap.add_argument("--wait-start-sec", type=float, default=120.0, help="Max seconds to wait for deadlock.exe launch")
    ap.add_argument("--c2-guard-us", type=int, default=0, help="Hold /dev/cpu_dma_latency at N us while Deadlock runs (e.g. 15)")
    ap.add_argument("--quiet", action="store_true", help="Write to diag_logs/ without printing to stdout")
    args = ap.parse_args()

    if args.once:
        os.makedirs(DIAG_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(DIAG_DIR, f"snapshot_{stamp}.log")
        jsonl_path = os.path.join(DIAG_DIR, f"snapshot_{stamp}.jsonl")
        card_dir = find_drm_amdgpu_card()
        snap = capture_snapshot("MANUAL_ONCE", 0, card_dir, None, None, None)
        write_snapshot(log_path, jsonl_path, snap, echo=(not args.quiet))
        if not args.quiet:
            print(f"Saved diagnostic snapshot to:\n  {log_path}\n  {jsonl_path}")
    else:
        run_watch(
            poll_sec=args.poll_sec,
            wait_start_sec=args.wait_start_sec,
            echo=(not args.quiet),
            c2_guard_us=args.c2_guard_us,
        )


if __name__ == "__main__":
    main()
