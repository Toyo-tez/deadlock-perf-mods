#!/usr/bin/env python3
"""
Deadlock Perf Patcher — Cross-Platform (Linux & Windows) Local Patcher GUI

Runs a loopback-only (127.0.0.1) web interface using only the Python 3 standard
library. Detects the host OS, CPU, GPU, kernel features, and installed tools so
unsupported actions are blocked before anything runs.

Usage:
    ./patcher_gui.py [--port 0] [--no-open]
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import queue
import re
import runpy
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

IS_FROZEN = bool(getattr(sys, "frozen", False))
REPO_DIR = (
    os.path.abspath(getattr(sys, "_MEIPASS"))
    if IS_FROZEN and hasattr(sys, "_MEIPASS")
    else os.path.dirname(os.path.abspath(__file__))
)
SYS_NAME = platform.system()
IS_LINUX = SYS_NAME == "Linux"
IS_WINDOWS = SYS_NAME == "Windows"


def _default_data_dir() -> str:
    env = os.environ.get("DEADLOCK_PERF_DATA_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if IS_FROZEN:
        if IS_WINDOWS:
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            return os.path.abspath(os.path.join(base, "deadlock-perf-mods"))
        xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.abspath(os.path.join(xdg, "deadlock-perf-mods"))
    return REPO_DIR


DATA_DIR = _default_data_dir()
CSRF_TOKEN = secrets.token_urlsafe(24)

# Allowlisted Source 2 VPK mod modules (order matches merge precedence)
MODULES: List[Dict[str, str]] = [
    {
        "id": "mod1",
        "name": "Mod 1 — Panorama HUD CSS",
        "script": "build_panorama_hud_mod.py",
        "vpk": "pak01_panorama_hud_perf_dir.vpk",
        "desc": "Strips Gaussian world-blur, decorative CSS loops, and HUD shadows while keeping functional lock-on & channel states.",
    },
    {
        "id": "mod2",
        "name": "Mod 2 — Lossless VRAM Texture Mip-Trim",
        "script": "build_vram_texture_mod.py",
        "vpk": "pak02_vram_texture_opt_dir.vpk",
        "desc": "Lossless mip-chain truncation across 2,184 textures (11.49 GB -> 1.92 GB, -83.3% VRAM weight) + flat 4x4 collapse.",
    },
    {
        "id": "mod3",
        "name": "Mod 3 — Particle AST Optimizer",
        "script": "build_particle_perf_mod.py",
        "vpk": "pak03_particle_perf_dir.vpk",
        "desc": "Prunes decorative particle leaves (ability telegraphs & ultimates protected) and coarsens marching-cubes blobs.",
    },
    {
        "id": "mod4",
        "name": "Mod 4 — Material Shader Combo Consolidator",
        "script": "build_material_perf_mod.py",
        "vpk": "pak04_material_perf_dir.vpk",
        "desc": "INSG byte-verified static shader combo consolidation (673 -> 612 pbr.vfx pipelines; heroes & objectives protected).",
    },
    {
        "id": "mod5",
        "name": "Mod 5 — Audio DSP & SteamAudio Trim",
        "script": "build_audio_perf_mod.py",
        "vpk": "pak05_audio_perf_dir.vpk",
        "desc": "Strips 775 dead DSP meter/debug nodes + 38 dead internal reverb ops; bypasses 2D UI HRTF.",
    },
    {
        "id": "mod6",
        "name": "Mod 6 — World Prop & Debris LOD",
        "script": "build_model_perf_mod.py",
        "vpk": "pak06_model_perf_dir.vpk",
        "desc": "Static world props & breakable debris LOD tuning only (0 heroes, 0 lane troopers, 0 neutral camps).",
    },
    {
        "id": "mod7",
        "name": "Mod 7 — Filmic HDR & Tight Neon Bloom",
        "script": "build_postprocess_mod.py",
        "vpk": "pak07_postprocess_filmic_dir.vpk",
        "desc": "Removes dark edge vignette, raises Hable white point to 8.5 (0.00 ms cost, no LUT color tint), tightens bloom.",
    },
    {
        "id": "mod9",
        "name": "Mod 9 — AnimGraph2 IK Trim",
        "script": "build_animgraph2_mod.py",
        "vpk": "pak09_animgraph2_ik_dir.vpk",
        "desc": "Short-circuits decorative NPC/foot IK & head LookAt while keeping hero weapon hand_L/R IK & watcher eyes.",
    },
    {
        "id": "mod10",
        "name": "Mod 10 — HUD 3D Particle Panel Strip",
        "script": "build_hud_3d_strip_mod.py",
        "vpk": "pak10_hud_3d_strip_dir.vpk",
        "desc": "Eliminates #HeroScenePanel shop 3D stutter and 7 decorative HUD 3D particle panels.",
    },
]
MODULE_BY_ID = {m["id"]: m for m in MODULES}

# Strict allowlist for --run-script internal frozen subprocess execution
ALLOWED_SCRIPTS = {m["script"] for m in MODULES} | {
    "apply_gameinfo.py",
    "optimize_grimoire_vpks.py",
    "merge_perf_vpk.py",
    "uninstall_mods.py",
    "deadlock_diag.py",
}


def python_script_argv(script_name: str, extra_args: Optional[List[str]] = None) -> List[str]:
    """Build subprocess argv that works both from plain Python and inside a PyInstaller frozen .exe."""
    args = list(extra_args or [])
    if IS_FROZEN:
        return [sys.executable, "--run-script", script_name, *args]
    return [sys.executable or "python3", os.path.join(REPO_DIR, script_name), *args]


def sync_runtime_files_to_data_dir() -> None:
    """When running from a read-only AppImage, sync helper scripts & buildable sources to writable DATA_DIR."""
    if not IS_LINUX or os.path.abspath(DATA_DIR) == os.path.abspath(REPO_DIR):
        return
    os.makedirs(DATA_DIR, exist_ok=True)
    for fn in ("deadlock-diag-wrap.sh", "deadlock_diag.py", "apply-round6-heroic-system.sh", "deadlock-gamemode.sh"):
        src = os.path.join(REPO_DIR, fn)
        dst = os.path.join(DATA_DIR, fn)
        if os.path.isfile(src):
            shutil.copy2(src, dst)
    for rel_dir in (os.path.join("heroic_builds", "scx_source2"), os.path.join("heroic_builds", "radv_patches")):
        src_d = os.path.join(REPO_DIR, rel_dir)
        dst_d = os.path.join(DATA_DIR, rel_dir)
        if os.path.isdir(src_d):
            os.makedirs(dst_d, exist_ok=True)
            for fn in os.listdir(src_d):
                sp = os.path.join(src_d, fn)
                dp = os.path.join(dst_d, fn)
                if os.path.isfile(sp):
                    shutil.copy2(sp, dp)


def discover_deadlock_citadel() -> List[str]:
    """Auto-discover Deadlock `game/citadel` directories across Steam libraries (Linux & Windows)."""
    found: List[str] = []
    seen = set()

    def add_if_valid(path: str) -> None:
        if not path:
            return
        norm = os.path.abspath(os.path.expanduser(path))
        key = norm.lower() if IS_WINDOWS else norm
        if key in seen:
            return
        if os.path.isfile(os.path.join(norm, "pak01_dir.vpk")) or os.path.isfile(os.path.join(norm, "gameinfo.gi")):
            seen.add(key)
            found.append(norm)

    env_dir = os.environ.get("DEADLOCK_CITADEL")
    if env_dir:
        add_if_valid(env_dir)

    steam_roots: List[str] = []
    if IS_WINDOWS:
        # Query Windows Registry for custom Steam install locations
        try:
            import winreg  # type: ignore

            for hive, subkey, valname in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ):
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, valname)
                        if isinstance(val, str) and val:
                            steam_roots.append(val)
                except OSError:
                    pass
        except ImportError:
            pass
        steam_roots.extend([
            r"C:\Program Files (x86)\Steam",
            r"C:\Program Files\Steam",
            r"D:\Steam",
            r"D:\SteamLibrary",
            r"E:\SteamLibrary",
        ])
    else:
        steam_roots.extend([
            "~/.local/share/Steam",
            "~/.steam/steam",
            "~/.steam/root",
            "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
        ])

    for root in steam_roots:
        r = os.path.expanduser(root)
        add_if_valid(os.path.join(r, "steamapps", "common", "Deadlock", "game", "citadel"))
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                with open(vdf, "r", encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lib = m.group(1).replace("\\\\", "\\")
                    add_if_valid(os.path.join(lib, "steamapps", "common", "Deadlock", "game", "citadel"))
            except OSError:
                pass

    return found


def find_s2v_cli() -> Optional[str]:
    names = ("Source2Viewer-CLI.exe", "Source2Viewer-CLI") if IS_WINDOWS else ("Source2Viewer-CLI",)
    cands: List[Optional[str]] = [shutil.which(n) for n in names]
    if IS_LINUX:
        cands.extend([
            os.path.expanduser("~/.local/bin/Source2Viewer-CLI"),
            "/usr/local/bin/Source2Viewer-CLI",
        ])
    for cand in cands:
        if cand and os.path.isfile(cand) and (IS_WINDOWS or os.access(cand, os.X_OK)):
            return cand
    return None


def is_deadlock_running() -> bool:
    try:
        if IS_LINUX:
            r = subprocess.run(
                ["pgrep", "-fi", r"(^|[/\\])deadlock\.exe(\s|$)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return r.returncode == 0
        if IS_WINDOWS:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq deadlock.exe", "/NH"],
                capture_output=True,
                text=True,
                creationflags=flags,
                check=False,
            )
            return "deadlock.exe" in (r.stdout or "").lower()
    except OSError:
        return False
    return False


def _read_first_line(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.readline().strip()
    except OSError:
        return ""


def detect_environment() -> Dict[str, Any]:
    """Inspect OS, distro, kernel, CPU/GPU vendors, and tools to gate every feature safely."""
    env: Dict[str, Any] = {
        "os": SYS_NAME,
        "os_label": f"{SYS_NAME} {platform.release()}",
        "arch": platform.machine(),
        "cpu_vendor": "Unknown",
        "gpu_vendors": [],
        "has_amd_gpu": False,
        "has_nvidia_gpu": False,
        "has_intel_gpu": False,
        "kernel_major": 0,
        "kernel_minor": 0,
        "has_sched_ext": False,
        "has_btf": False,
        "has_dmem_cgroup": False,
        "has_systemd": False,
        "has_systemd_boot_arch": False,
        "has_gamemode": False,
        "is_wayland": False,
        "is_hyprland": False,
        "tools": {},
    }

    if IS_WINDOWS:
        proc = (os.environ.get("PROCESSOR_IDENTIFIER") or "").lower()
        if "amd" in proc:
            env["cpu_vendor"] = "AMD"
        elif "intel" in proc:
            env["cpu_vendor"] = "Intel"
        env["os_label"] = f"Windows {platform.release()} ({platform.machine()})"
        return env

    if not IS_LINUX:
        return env

    # Distro name
    try:
        with open("/etc/os-release", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    env["os_label"] = line.split("=", 1)[1].strip().strip('"')
                    break
    except OSError:
        pass

    # Kernel version
    rel = platform.release()
    km = re.match(r"(\d+)\.(\d+)", rel)
    if km:
        env["kernel_major"] = int(km.group(1))
        env["kernel_minor"] = int(km.group(2))
    env["kernel_release"] = rel

    # CPU vendor
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("vendor_id"):
                    v = line.split(":", 1)[1].strip()
                    if "AMD" in v:
                        env["cpu_vendor"] = "AMD"
                    elif "Intel" in v:
                        env["cpu_vendor"] = "Intel"
                    else:
                        env["cpu_vendor"] = v
                    break
    except OSError:
        pass

    # GPU vendors from sysfs DRM
    vendor_map = {"0x1002": "AMD", "0x10de": "NVIDIA", "0x8086": "Intel"}
    vendors: List[str] = []
    drm_root = "/sys/class/drm"
    if os.path.isdir(drm_root):
        for name in sorted(os.listdir(drm_root)):
            if not re.match(r"^card\d+$", name):
                continue
            vid = _read_first_line(os.path.join(drm_root, name, "device", "vendor")).lower()
            vname = vendor_map.get(vid)
            if vname and vname not in vendors:
                vendors.append(vname)
    env["gpu_vendors"] = vendors
    env["has_amd_gpu"] = "AMD" in vendors
    env["has_nvidia_gpu"] = "NVIDIA" in vendors
    env["has_intel_gpu"] = "Intel" in vendors

    # Kernel / desktop capabilities
    env["has_sched_ext"] = os.path.isdir("/sys/kernel/sched_ext")
    env["has_btf"] = os.path.isfile("/sys/kernel/btf/vmlinux")
    ctrls = _read_first_line("/sys/fs/cgroup/cgroup.controllers")
    env["has_dmem_cgroup"] = "dmem" in ctrls.split()
    env["has_systemd"] = os.path.isdir("/run/systemd/system")
    env["has_systemd_boot_arch"] = os.path.isfile("/boot/loader/entries/arch.conf")
    env["has_gamemode"] = bool(shutil.which("gamemoderun"))
    env["is_wayland"] = bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland")
    env["is_hyprland"] = bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))

    # Toolchain probes
    has_libbpf = any(
        os.path.isfile(p)
        for p in ("/usr/include/bpf/libbpf.h", "/usr/local/include/bpf/libbpf.h")
    )
    env["tools"] = {
        "clang": bool(shutil.which("clang")),
        "lld": bool(shutil.which("lld") or shutil.which("ld.lld")),
        "bpftool": bool(shutil.which("bpftool")),
        "make": bool(shutil.which("make")),
        "meson": bool(shutil.which("meson")),
        "ninja": bool(shutil.which("ninja")),
        "pkexec": bool(shutil.which("pkexec")),
        "libbpf_dev": has_libbpf,
    }
    return env


def compute_capabilities(env: Dict[str, Any], scx_built: bool) -> Dict[str, Dict[str, Any]]:
    """Compute exact supported/reason flags for every Linux Stack action."""
    if not IS_LINUX:
        msg = f"Linux-only feature (running on {env['os']})."
        return {
            "build_scx": {"supported": False, "reason": msg},
            "build_radv": {"supported": False, "reason": msg},
            "apply_system": {"supported": False, "reason": msg, "can_enable_scx": False, "details": []},
            "diag_once": {"supported": False, "reason": msg},
        }

    tools = env["tools"]

    # 1. scx_source2
    scx_missing: List[str] = []
    if not env["has_sched_ext"]:
        scx_missing.append(f"kernel sched_ext (need Linux 6.12+ with CONFIG_SCHED_CLASS_EXT, have {env.get('kernel_release', '?')})")
    if not env["has_btf"]:
        scx_missing.append("/sys/kernel/btf/vmlinux (kernel BTF)")
    for tk, lbl in (("clang", "clang"), ("bpftool", "bpftool"), ("make", "make"), ("libbpf_dev", "libbpf headers")):
        if not tools.get(tk):
            scx_missing.append(lbl)
    build_scx = {
        "supported": len(scx_missing) == 0,
        "reason": "" if not scx_missing else "Missing: " + ", ".join(scx_missing),
    }

    # 2. Patched Mesa RADV
    radv_missing: List[str] = []
    if not env["has_amd_gpu"]:
        gtxt = ", ".join(env["gpu_vendors"]) if env["gpu_vendors"] else "none detected"
        radv_missing.append(f"AMD GPU required for Mesa RADV (detected: {gtxt})")
    for tk in ("clang", "lld", "meson", "ninja"):
        if not tools.get(tk):
            radv_missing.append(tk)
    build_radv = {
        "supported": len(radv_missing) == 0,
        "reason": "" if not radv_missing else "Unavailable: " + ", ".join(radv_missing),
    }

    # 3. System tuning (dmem QoS / mTHP / scx_source2 service)
    sys_missing: List[str] = []
    if not env["has_systemd"]:
        sys_missing.append("systemd required")
    if not tools.get("pkexec"):
        sys_missing.append("pkexec (polkit) not installed; run apply-round6-heroic-system.sh with sudo in a terminal")
    details: List[str] = []
    if env["has_dmem_cgroup"] and env["has_amd_gpu"]:
        details.append("VRAM dmem.min QoS: supported")
    else:
        details.append("VRAM dmem.min QoS: skipped (needs Linux 7.0+ dmem cgroup & AMD GPU; RAM memory.min still applies)")
    if env["has_systemd_boot_arch"]:
        details.append("Optional arch-gaming.conf boot entry: supported")
    else:
        details.append("Boot entry step: skipped (no /boot/loader/entries/arch.conf)")
    apply_system = {
        "supported": len(sys_missing) == 0,
        "reason": "" if not sys_missing else "Unavailable: " + "; ".join(sys_missing),
        "can_enable_scx": bool(env["has_sched_ext"] and scx_built),
        "details": details,
    }

    # 4. Diagnostics snapshot
    diag_once = {
        "supported": True,
        "reason": "" if env["has_amd_gpu"] else "Runs in generic RAM/CPU mode (AMDGPU VRAM counters require an AMD GPU).",
    }

    return {
        "build_scx": build_scx,
        "build_radv": build_radv,
        "apply_system": apply_system,
        "diag_once": diag_once,
    }


_PROFILE_MARKERS = (
    "// ==== Sony PVM Noir Retro-Potato Profile",
    "// ==== End Sony PVM Noir Retro-Potato Profile ====",
    "// ==== Uncapped High-FPS Readable Profile",
    "// ==== End Uncapped High-FPS Readable Profile ====",
)


def _has_profile_block(gi_txt: str) -> bool:
    """True if the managed ConVars profile block is present in gameinfo.gi."""
    return all(marker in gi_txt for marker in _PROFILE_MARKERS[:2])


def get_system_status(citadel_dir: str) -> Dict[str, Any]:
    env = detect_environment()
    citadel_valid = bool(
        citadel_dir
        and os.path.isdir(citadel_dir)
        and (
            os.path.isfile(os.path.join(citadel_dir, "pak01_dir.vpk"))
            or os.path.isfile(os.path.join(citadel_dir, "gameinfo.gi"))
        )
    )

    perf_dir = os.path.join(citadel_dir, "perf_mods") if citadel_valid else ""
    perf_vpk = os.path.join(perf_dir, "pak01_dir.vpk") if perf_dir else ""
    vpk_installed = os.path.isfile(perf_vpk)
    vpk_info = ""
    if vpk_installed:
        total_bytes = sum(
            os.path.getsize(os.path.join(perf_dir, fn))
            for fn in os.listdir(perf_dir)
            if fn.endswith(".vpk") and os.path.isfile(os.path.join(perf_dir, fn))
        )
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(perf_vpk)).strftime("%Y-%m-%d %H:%M")
        vpk_info = f"{total_bytes / (1024 * 1024):.1f} MiB ({mtime})"

    gameinfo_patched = False
    gameinfo_needs_repair = False
    gameinfo_partially_patched = False
    if citadel_valid:
        gi = os.path.join(citadel_dir, "gameinfo.gi")
        if os.path.isfile(gi):
            try:
                with open(gi, "r", encoding="utf-8", errors="ignore") as f:
                    gi_txt = f.read()
                has_our_patch = "citadel/perf_mods" in gi_txt
                has_profile = _has_profile_block(gi_txt)
                # The engine derives path IDs MOD / DEFAULT_WRITE_PATH from the
                # first "Game" entry; without explicit Mod/Write lines for
                # citadel & core, LegacyUserSettingsPathID="MOD" can't find
                # user_keys_default → fatal crash. A file that has our patch but
                # is missing any of these boot paths needs repair.
                boot_paths_ok = all(
                    re.search(rf"^[ \t]*{kind}[ \t]+{key}[ \t]*$", gi_txt, re.MULTILINE)
                    for kind, key in (("Mod", "citadel"), ("Write", "citadel"), ("Mod", "core"), ("Write", "core"))
                )
                # Three mutually-exclusive states for files carrying our
                # SearchPath, so older/stripped installs are never misread as
                # "Stock":
                #   Patched            — SearchPath + boot paths + profile block
                #   Partially patched  — SearchPath + boot paths, but profile
                #                        block missing (older build / stripped)
                #   Needs repair       — SearchPath present but boot paths
                #                        missing (fatal crash risk)
                gameinfo_patched = has_our_patch and boot_paths_ok and has_profile
                gameinfo_needs_repair = has_our_patch and not boot_paths_ok
                gameinfo_partially_patched = (
                    has_our_patch and boot_paths_ok and not has_profile
                )
            except OSError:
                pass

    s2v = find_s2v_cli()

    scx_built = False
    linux_info: Dict[str, Any] = {"supported": IS_LINUX}
    if IS_LINUX:
        scx_bin = os.path.join(DATA_DIR, "heroic_builds", "scx_source2", "scx_source2")
        scx_built = os.path.isfile(scx_bin) and os.access(scx_bin, os.X_OK)
        scx_ops = _read_first_line("/sys/kernel/sched_ext/root/ops")
        radv_icd = os.path.join(DATA_DIR, "heroic_builds", "radv_heroic", "radeon_icd.deadlock.json")
        radv_built = os.path.isfile(radv_icd)
        qos_dmem = _read_first_line("/sys/fs/cgroup/deadlock-qos.slice/dmem.min")
        qos_mem = _read_first_line("/sys/fs/cgroup/deadlock-qos.slice/memory.min")
        qos_active = bool(qos_dmem or (qos_mem and qos_mem != "0"))
        topo_preview = ""
        if scx_built:
            try:
                r = subprocess.run(
                    [scx_bin, "--print-topology"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                topo_preview = r.stdout.strip()
            except Exception:
                pass
        linux_info.update(
            {
                "scx_built": scx_built,
                "scx_ops": scx_ops or "none",
                "radv_built": radv_built,
                "qos_active": qos_active,
                "qos_dmem": qos_dmem,
                "topology": topo_preview,
            }
        )

    caps = compute_capabilities(env, scx_built)

    # Environment-appropriate Steam Launch Options
    if IS_WINDOWS:
        launch_opts = "-vulkan -nojoy +exec autoexec"
        launch_note = (
            "Windows native launch options. Use -dx11 instead of -vulkan if DX11 feels smoother on your GPU. "
            "No wrapper script is needed on Windows."
        )
    elif IS_LINUX:
        wrap_path = os.path.join(DATA_DIR, "deadlock-diag-wrap.sh")
        parts = [
            'LD_PRELOAD=""',
            "DISABLE_VK_LAYER_VALVE_steam_overlay_1=1",
            "PROTON_USE_XALIA=0",
            "MESA_SHADER_CACHE_MAX_SIZE=12G",
        ]
        if env["is_wayland"]:
            parts.append("PROTON_ENABLE_WAYLAND=1")
        parts.append("WINE_QPC_TSC_UNORDERED=1")
        if env["has_gamemode"]:
            parts.append("gamemoderun")
        parts.append(f'"{wrap_path}"')
        parts.append("%command% -vulkan -nojoy -condebug +exec autoexec")
        launch_opts = " ".join(parts)
        launch_note = (
            "Tailored to your Linux environment (Wayland & gamemoderun included only when detected). "
            "The wrapper activates patched RADV and /deadlock-qos.slice automatically if configured."
        )
    else:
        launch_opts = "-vulkan -nojoy +exec autoexec"
        launch_note = "Basic Deadlock launch options."

    return {
        "repo_dir": REPO_DIR,
        "data_dir": DATA_DIR,
        "env": env,
        "capabilities": caps,
        "citadel_dir": citadel_dir,
        "citadel_valid": citadel_valid,
        "discovered_dirs": discover_deadlock_citadel(),
        "deadlock_running": is_deadlock_running(),
        "vpk_installed": vpk_installed,
        "vpk_info": vpk_info,
        "gameinfo_patched": gameinfo_patched,
        "gameinfo_needs_repair": gameinfo_needs_repair,
        "gameinfo_partially_patched": gameinfo_partially_patched,
        "s2v_cli": s2v or "",
        "linux": linux_info,
        "launch_opts": launch_opts,
        "launch_note": launch_note,
        "modules": MODULES,
    }


class JobManager:
    """Single-flight background step runner with real-time SSE broadcasting."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._cancel = False
        self._proc: Optional[subprocess.Popen[str]] = None
        self._subscribers: List[queue.Queue[Dict[str, Any]]] = []
        self._history: List[Dict[str, Any]] = []
        self._state: Dict[str, Any] = {
            "running": False,
            "job_name": "",
            "step_idx": 0,
            "step_total": 0,
            "step_label": "",
            "status": "idle",
        }

    def subscribe(self) -> queue.Queue[Dict[str, Any]]:
        q: queue.Queue[Dict[str, Any]] = queue.Queue(maxsize=500)
        with self._lock:
            for ev in self._history[-120:]:
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    break
            q.put_nowait({"type": "state", **self._state})
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[Dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _emit(self, ev: Dict[str, Any]) -> None:
        with self._lock:
            if ev.get("type") == "log":
                self._history.append(ev)
                if len(self._history) > 600:
                    self._history = self._history[-400:]
            for q in list(self._subscribers):
                try:
                    q.put_nowait(ev)
                except queue.Full:
                    pass

    def start(
        self,
        job_name: str,
        steps: List[Tuple[str, List[str], Dict[str, str], str]],
        pre_hook: Optional[Any] = None,
    ) -> Tuple[bool, str]:
        with self._lock:
            if self._running:
                return False, "Another task is already running. Wait for it to finish or cancel it."
            self._running = True
            self._cancel = False
            self._history.clear()
            self._state = {
                "running": True,
                "job_name": job_name,
                "step_idx": 0,
                "step_total": len(steps),
                "step_label": "Starting...",
                "status": "running",
            }
        self._emit({"type": "clear"})
        self._emit({"type": "state", **self._state})
        t = threading.Thread(
            target=self._run_worker,
            args=(job_name, steps, pre_hook),
            daemon=True,
        )
        t.start()
        return True, "started"

    def cancel(self) -> Tuple[bool, str]:
        with self._lock:
            if not self._running:
                return False, "No task is currently running."
            self._cancel = True
            proc = self._proc
        self._emit({"type": "log", "level": "warn", "text": "==> Cancelling active task..."})
        if proc is not None:
            try:
                if IS_LINUX:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                else:
                    proc.terminate()
            except OSError:
                pass
        return True, "cancelling"

    def _run_worker(
        self,
        job_name: str,
        steps: List[Tuple[str, List[str], Dict[str, str], str]],
        pre_hook: Optional[Any],
    ) -> None:
        t0 = time.time()
        ok = True
        try:
            self._emit({"type": "log", "level": "head", "text": f"=== {job_name} ({len(steps)} step(s)) ==="})
            if pre_hook is not None:
                pre_hook(lambda msg: self._emit({"type": "log", "level": "info", "text": msg}))

            for idx, (label, argv, extra_env, cwd) in enumerate(steps, start=1):
                with self._lock:
                    if self._cancel:
                        ok = False
                        break
                    self._state.update({"step_idx": idx, "step_label": label})
                self._emit({"type": "state", **self._state})
                self._emit({"type": "log", "level": "head", "text": f"\n[{idx}/{len(steps)}] {label}"})

                env = os.environ.copy()
                env.update(extra_env)
                env["PYTHONUNBUFFERED"] = "1"

                popen_kwargs: Dict[str, Any] = {
                    "cwd": cwd,
                    "env": env,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "bufsize": 1,
                }
                if IS_LINUX:
                    popen_kwargs["start_new_session"] = True
                elif IS_WINDOWS:
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

                proc = subprocess.Popen(argv, **popen_kwargs)
                with self._lock:
                    self._proc = proc

                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    lvl = "info"
                    if "ERROR" in line or "Traceback" in line or "FAIL" in line:
                        lvl = "err"
                    elif "WARN" in line:
                        lvl = "warn"
                    self._emit({"type": "log", "level": lvl, "text": line})

                rc = proc.wait()
                with self._lock:
                    self._proc = None

                if self._cancel:
                    self._emit({"type": "log", "level": "warn", "text": "Task cancelled by user."})
                    ok = False
                    break
                if rc != 0:
                    self._emit({"type": "log", "level": "err", "text": f"Step failed with exit code {rc}."})
                    ok = False
                    break

            elapsed = time.time() - t0
            if ok:
                self._emit({"type": "log", "level": "ok", "text": f"\nDone: {job_name} finished in {elapsed:.1f}s."})
            else:
                self._emit({"type": "log", "level": "err", "text": f"\nStopped: {job_name} failed after {elapsed:.1f}s."})
        except Exception as exc:
            ok = False
            self._emit({"type": "log", "level": "err", "text": f"Internal error: {exc}"})
        finally:
            with self._lock:
                self._proc = None
                self._running = False
                self._state.update(
                    {
                        "running": False,
                        "status": "ok" if ok else ("cancelled" if self._cancel else "error"),
                        "step_label": "Complete" if ok else ("Cancelled" if self._cancel else "Failed"),
                    }
                )
                final_state = dict(self._state)
            self._emit({"type": "state", **final_state})
            self._emit({"type": "refresh"})


JOBS = JobManager()


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Deadlock Perf Patcher</title>
<style>
  :root {
    --bg: #0c0e13;
    --panel: #151922;
    --panel-2: #1c222f;
    --border: #283042;
    --text: #e8ecf4;
    --muted: #93a0b8;
    --gold: #e0ab48;
    --gold-dim: #b48228;
    --green: #3bc47d;
    --red: #e55b5b;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: var(--sans); font-size: 14px; line-height: 1.45;
  }
  .wrap { max-width: 1120px; margin: 0 auto; padding: 20px 22px 40px; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    gap: 16px; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 18px;
  }
  .brand h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
  .brand h1 span { color: var(--gold); }
  .brand p { margin: 3px 0 0; color: var(--muted); font-size: 12.5px; }
  .header-actions { display: flex; gap: 8px; align-items: center; }

  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 16px 18px; margin-bottom: 16px;
  }
  .card h2 {
    margin: 0 0 10px; font-size: 15px; display: flex;
    align-items: center; justify-content: space-between; gap: 10px;
  }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
  .badge {
    font-size: 12px; padding: 4px 10px; border-radius: 999px;
    background: var(--panel-2); border: 1px solid var(--border); color: var(--muted);
  }
  .badge.ok { border-color: rgba(59,196,125,.45); color: var(--green); }
  .badge.warn { border-color: rgba(224,171,72,.45); color: var(--gold); }
  .badge.err { border-color: rgba(229,91,91,.5); color: var(--red); }

  .path-row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  input[type="text"] {
    flex: 1; min-width: 260px; background: var(--bg); color: var(--text);
    border: 1px solid var(--border); border-radius: 7px; padding: 8px 11px;
    font-family: var(--mono); font-size: 12.5px;
  }
  input[type="text"]:focus { outline: none; border-color: var(--gold); }

  button {
    cursor: pointer; border: 1px solid var(--border); border-radius: 7px;
    padding: 8px 14px; font-weight: 600; font-size: 13px;
    background: var(--panel-2); color: var(--text); transition: .12s;
  }
  button:hover:not(:disabled) { border-color: var(--gold); }
  button:disabled { opacity: 0.42; cursor: not-allowed; }
  button.primary {
    background: linear-gradient(180deg, #e7b556, #c68e2b);
    color: #111318; border-color: #e7b556;
  }
  button.primary:hover:not(:disabled) { filter: brightness(1.06); }
  button.danger { border-color: rgba(229,91,91,.5); color: #ff8a8a; }
  button.danger:hover:not(:disabled) { background: rgba(229,91,91,.15); }
  button.sm { padding: 5px 10px; font-size: 12px; }

  .tabs { display: flex; gap: 8px; margin-bottom: 14px; }
  .tab {
    padding: 8px 16px; border-radius: 8px; background: var(--panel);
    border: 1px solid var(--border); color: var(--muted); font-weight: 600;
  }
  .tab.active {
    background: var(--panel-2); border-color: var(--gold); color: var(--gold);
  }
  .hidden { display: none !important; }

  .mod-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
    gap: 10px; margin: 12px 0 14px;
  }
  .mod-item {
    display: flex; gap: 10px; align-items: flex-start;
    background: var(--panel-2); border: 1px solid var(--border);
    border-radius: 8px; padding: 10px 12px; cursor: pointer;
  }
  .mod-item:hover { border-color: #3c4863; }
  .mod-item input { margin-top: 3px; accent-color: var(--gold); transform: scale(1.1); }
  .mod-title { font-weight: 600; font-size: 13px; }
  .mod-desc { font-size: 12px; color: var(--muted); margin-top: 2px; }

  .opts-row {
    display: flex; flex-wrap: wrap; gap: 16px; padding: 10px 12px;
    background: rgba(255,255,255,.02); border: 1px solid var(--border);
    border-radius: 8px; margin-bottom: 14px;
  }
  .opts-row label { display: flex; align-items: center; gap: 7px; cursor: pointer; font-size: 13px; }
  .opts-row input { accent-color: var(--gold); }

  .action-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .linux-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px;
  }
  .linux-card {
    background: var(--panel-2); border: 1px solid var(--border);
    border-radius: 8px; padding: 13px 14px; display: flex; flex-direction: column; justify-content: space-between; gap: 10px;
  }
  .linux-card.disabled-card { opacity: 0.65; }
  .linux-card h3 { margin: 0 0 4px; font-size: 14px; color: var(--gold); }
  .linux-card p { margin: 0; font-size: 12.5px; color: var(--muted); }
  .cap-note {
    margin-top: 8px; padding: 6px 8px; border-radius: 6px;
    background: rgba(224,171,72,.08); border: 1px solid rgba(224,171,72,.28);
    font-size: 11.5px; color: #e8c980;
  }
  .cap-note.ok-note {
    background: rgba(59,196,125,.08); border-color: rgba(59,196,125,.28); color: #8de0b5;
  }
  pre.topo {
    margin: 8px 0 0; padding: 8px; background: var(--bg); border: 1px solid var(--border);
    border-radius: 6px; font-family: var(--mono); font-size: 11.5px; color: #b7c5de; overflow-x: auto;
  }

  .launch-box { display: flex; gap: 8px; align-items: center; margin-top: 8px; }
  .launch-box code {
    flex: 1; background: var(--bg); border: 1px solid var(--border);
    border-radius: 7px; padding: 9px 11px; font-family: var(--mono);
    font-size: 11.5px; color: #d7e2f5; overflow-x: auto; white-space: nowrap;
  }

  .progress-wrap {
    display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 8px;
  }
  .progress-bar {
    width: 100%; height: 7px; background: var(--bg); border-radius: 999px;
    overflow: hidden; border: 1px solid var(--border); margin-bottom: 10px;
  }
  .progress-fill {
    height: 100%; width: 0%; background: linear-gradient(90deg, var(--gold-dim), var(--gold));
    transition: width .2s ease;
  }
  #console {
    height: 290px; overflow-y: auto; background: #080a0e;
    border: 1px solid var(--border); border-radius: 8px; padding: 11px 13px;
    font-family: var(--mono); font-size: 12px; white-space: pre-wrap; word-break: break-word;
  }
  .log-head { color: var(--gold); font-weight: 700; }
  .log-ok { color: var(--green); font-weight: 700; }
  .log-warn { color: #f0b95b; }
  .log-err { color: var(--red); }
  .log-info { color: #cdd6e6; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <h1><span>Deadlock</span> Perf Patcher</h1>
      <p>Local patcher for Deadlock VPK mods and Linux tuning. Builds directly from your game files.</p>
    </div>
    <div class="header-actions">
      <button class="sm" onclick="refreshStatus()">Refresh</button>
      <button class="sm danger" onclick="shutdownServer()">Quit</button>
    </div>
  </header>

  <div class="card">
    <h2>
      <span>Deadlock Installation &amp; Environment</span>
      <span id="running-pill" class="badge">Checking...</span>
    </h2>
    <div class="path-row">
      <input id="citadel-input" type="text" placeholder="/path/to/Deadlock/game/citadel" />
      <button class="sm" onclick="refreshStatus()">Verify Path</button>
    </div>
    <div class="badges" id="status-badges"></div>
  </div>

  <div class="tabs">
    <button id="tab-vpk" class="tab active" onclick="switchTab('vpk')">Source 2 VPK Patcher</button>
    <button id="tab-linux" class="tab" onclick="switchTab('linux')">Linux Stack</button>
    <button id="tab-launch" class="tab" onclick="switchTab('launch')">Steam Launch Options</button>
  </div>

  <!-- TAB 1: SOURCE 2 VPK PATCHER -->
  <div id="pane-vpk" class="card">
    <h2>
      <span>Select Optimization Modules</span>
      <span>
        <button class="sm" onclick="setAllMods(true)">Select All</button>
        <button class="sm" onclick="setAllMods(false)">Clear</button>
      </span>
    </h2>
    <div class="mod-grid" id="mod-grid"></div>

    <div class="opts-row">
      <label><input type="checkbox" id="opt-gameinfo" checked /> Patch <code>gameinfo.gi</code> (backs up original)</label>
      <label><input type="checkbox" id="opt-addons" checked /> Optimize active <code>citadel/addons/*.vpk</code></label>
      <label><input type="checkbox" id="opt-verify" /> Verify VPK with <code>Source2Viewer-CLI --test</code></label>
    </div>

    <div class="action-bar">
      <button id="btn-apply" class="primary" onclick="runApplyVpk()">Apply Selected Patches</button>
      <button id="btn-verify" onclick="runVerifyVpk()">Verify Installed VPK</button>
      <button id="btn-uninstall" class="danger" onclick="runUninstall()">Uninstall Mods &amp; Restore</button>
    </div>
  </div>

  <!-- TAB 2: LINUX STACK -->
  <div id="pane-linux" class="card hidden">
    <h2><span>Linux Kernel &amp; Driver Tools (Auto-Gated by Environment)</span></h2>
    <div id="linux-unsupported" class="cap-note hidden">
      Running on a non-Linux OS &mdash; Linux kernel and driver options are automatically disabled. All 9 Source 2 VPK mods and <code>gameinfo.gi</code> patching work natively in the first tab.
    </div>
    <div id="linux-grid" class="linux-grid">
      <div id="card-scx" class="linux-card">
        <div>
          <h3>1. scx_source2 eBPF Scheduler</h3>
          <p>Compiles the topology-auto-detecting <code>sched_ext</code> BPF scheduler (MainThrd golden core + dynamic SMT guard + BG quarantine).</p>
          <div id="note-scx" class="cap-note hidden"></div>
          <pre id="topo-box" class="topo hidden"></pre>
        </div>
        <button id="btn-build-scx" class="job-btn" onclick="runLinuxAction('build_scx')">Build scx_source2</button>
      </div>

      <div id="card-radv" class="linux-card">
        <div>
          <h3>2. Patched Mesa RADV (AMD GPU Only)</h3>
          <p>Downloads Mesa 26.3.1, applies the descriptor-pool patch, and builds with Clang ThinLTO + <code>-march=native</code>.</p>
          <div id="note-radv" class="cap-note hidden"></div>
        </div>
        <button id="btn-build-radv" class="job-btn" onclick="runLinuxAction('build_radv')">Build Patched RADV (~5-10 min)</button>
      </div>

      <div id="card-sys" class="linux-card">
        <div>
          <h3>3. Linux QoS &amp; System Tuning</h3>
          <p>Runs <code>apply-round6-heroic-system.sh</code> via Polkit (<code>pkexec</code>). Automatically skips steps your kernel, GPU, or bootloader does not support.</p>
          <div id="note-sys" class="cap-note hidden"></div>
          <div style="margin-top:8px; display:flex; flex-direction:column; gap:5px; font-size:12.5px;">
            <label><input type="checkbox" id="opt-enable-scx" /> Enable &amp; activate <code>scx-source2.service</code></label>
            <label><input type="checkbox" id="opt-allow-perf" /> Allow unprivileged <code>perf</code> profiling</label>
          </div>
        </div>
        <button id="btn-apply-sys" class="job-btn primary" onclick="runLinuxAction('apply_system')">Apply System Tuning (pkexec)</button>
      </div>

      <div id="card-diag" class="linux-card">
        <div>
          <h3>4. Live Diagnostics Snapshot</h3>
          <p>Captures RAM, swap, CPU/scheduler state, and (on AMD GPUs) VRAM/GTT metrics into <code>diag_logs/</code>.</p>
          <div id="note-diag" class="cap-note hidden"></div>
        </div>
        <button id="btn-diag" class="job-btn" onclick="runLinuxAction('diag_once')">Run Diagnostics Snapshot</button>
      </div>
    </div>
  </div>

  <!-- TAB 3: LAUNCH OPTIONS -->
  <div id="pane-launch" class="card hidden">
    <h2><span>Recommended Steam Launch Options</span></h2>
    <p id="launch-note" style="margin:0 0 8px; color:var(--muted); font-size:13px;"></p>
    <div class="launch-box">
      <code id="launch-opts-code"></code>
      <button class="primary sm" onclick="copyLaunchOpts()">Copy</button>
    </div>
  </div>

  <!-- LIVE OUTPUT CONSOLE -->
  <div class="card">
    <div class="progress-wrap">
      <strong id="progress-label">Ready</strong>
      <button id="btn-cancel" class="sm danger hidden" onclick="cancelJob()">Cancel</button>
    </div>
    <div class="progress-bar"><div id="progress-fill" class="progress-fill"></div></div>
    <div id="console"><span class="log-info">Select your modules and click "Apply Selected Patches" to begin.</span></div>
  </div>
</div>

<script>
const TOKEN = __CSRF_TOKEN_JSON__;
let STATUS = null;
let JOB_RUNNING = false;

function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

function switchTab(name) {
  for (const t of ['vpk', 'linux', 'launch']) {
    document.getElementById('tab-' + t).classList.toggle('active', t === name);
    document.getElementById('pane-' + t).classList.toggle('hidden', t !== name);
  }
}

function setAllMods(checked) {
  document.querySelectorAll('.mod-cb').forEach(cb => cb.checked = checked);
}

function renderModules(mods) {
  const grid = document.getElementById('mod-grid');
  if (grid.children.length > 0) return;
  grid.innerHTML = mods.map(m => `
    <label class="mod-item">
      <input class="mod-cb" type="checkbox" value="${esc(m.id)}" checked />
      <div>
        <div class="mod-title">${esc(m.name)}</div>
        <div class="mod-desc">${esc(m.desc)}</div>
      </div>
    </label>
  `).join('');
}

function applyCapCard(cardId, btnId, noteId, cap, extraLines) {
  const card = document.getElementById(cardId);
  const btn = document.getElementById(btnId);
  const note = document.getElementById(noteId);
  const supported = !!(cap && cap.supported);
  card.classList.toggle('disabled-card', !supported);
  btn.disabled = JOB_RUNNING || !supported;

  const lines = [];
  if (cap && cap.reason) lines.push(cap.reason);
  if (extraLines && extraLines.length) lines.push(...extraLines);
  if (lines.length) {
    note.textContent = lines.join(' | ');
    note.className = 'cap-note' + (supported ? ' ok-note' : '');
    note.classList.remove('hidden');
  } else {
    note.classList.add('hidden');
  }
}

function updateButtons() {
  const valid = STATUS && STATUS.citadel_valid;
  const dlRun = STATUS && STATUS.deadlock_running;
  document.getElementById('btn-apply').disabled = JOB_RUNNING || !valid || dlRun;
  document.getElementById('btn-uninstall').disabled = JOB_RUNNING || !valid || dlRun;
  document.getElementById('btn-verify').disabled = JOB_RUNNING || !valid || !(STATUS && STATUS.s2v_cli && STATUS.vpk_installed);
  document.getElementById('btn-cancel').classList.toggle('hidden', !JOB_RUNNING);

  if (STATUS && STATUS.capabilities) {
    const c = STATUS.capabilities;
    applyCapCard('card-scx', 'btn-build-scx', 'note-scx', c.build_scx);
    applyCapCard('card-radv', 'btn-build-radv', 'note-radv', c.build_radv);
    applyCapCard('card-sys', 'btn-apply-sys', 'note-sys', c.apply_system, c.apply_system.details || []);
    applyCapCard('card-diag', 'btn-diag', 'note-diag', c.diag_once);

    const scxCb = document.getElementById('opt-enable-scx');
    scxCb.disabled = !(c.apply_system && c.apply_system.can_enable_scx);
    if (scxCb.disabled) scxCb.checked = false;
  }
}

async function refreshStatus() {
  const inp = document.getElementById('citadel-input');
  const q = inp.value.trim() ? ('?citadel=' + encodeURIComponent(inp.value.trim())) : '';
  const r = await fetch('/api/status' + q);
  STATUS = await r.json();
  if (!inp.value.trim() && STATUS.citadel_dir) {
    inp.value = STATUS.citadel_dir;
  }
  renderModules(STATUS.modules);

  const runPill = document.getElementById('running-pill');
  if (STATUS.deadlock_running) {
    runPill.className = 'badge err';
    runPill.textContent = 'Deadlock Running — Close Game Before Patching';
  } else if (STATUS.citadel_valid) {
    runPill.className = 'badge ok';
    runPill.textContent = 'Ready to Patch';
  } else {
    runPill.className = 'badge warn';
    runPill.textContent = 'Deadlock Path Not Found';
  }

  const e = STATUS.env || {};
  const badges = [];
  badges.push(`<span class="badge">${esc(e.os_label || e.os || 'Unknown OS')}</span>`);
  if (e.cpu_vendor && e.cpu_vendor !== 'Unknown') {
    badges.push(`<span class="badge">CPU: ${esc(e.cpu_vendor)}</span>`);
  }
  if (e.gpu_vendors && e.gpu_vendors.length) {
    badges.push(`<span class="badge">GPU: ${esc(e.gpu_vendors.join(' + '))}</span>`);
  }
  badges.push(STATUS.citadel_valid
    ? `<span class="badge ok">citadel/ verified</span>`
    : `<span class="badge err">Invalid citadel/ path</span>`);
  badges.push(STATUS.vpk_installed
    ? `<span class="badge ok">VPK Installed: ${esc(STATUS.vpk_info)}</span>`
    : `<span class="badge">VPK Not Installed</span>`);
  badges.push(STATUS.gameinfo_needs_repair
    ? `<span class="badge warn">gameinfo.gi needs repair</span>`
    : STATUS.gameinfo_partially_patched
    ? `<span class="badge warn">gameinfo.gi Partially patched</span>`
    : STATUS.gameinfo_patched
    ? `<span class="badge ok">gameinfo.gi Patched</span>`
    : `<span class="badge">gameinfo.gi Stock</span>`);

  if (STATUS.linux && STATUS.linux.supported) {
    const l = STATUS.linux;
    document.getElementById('linux-unsupported').classList.add('hidden');
    document.getElementById('linux-grid').classList.remove('hidden');
    badges.push(l.scx_ops === 'scx_source2'
      ? `<span class="badge ok">sched_ext: scx_source2 active</span>`
      : `<span class="badge">sched_ext: ${esc(l.scx_ops)}</span>`);
    badges.push(l.radv_built
      ? `<span class="badge ok">Patched RADV Built</span>`
      : `<span class="badge">Patched RADV Not Built</span>`);
    badges.push(l.qos_active
      ? `<span class="badge ok">QoS Slice Active</span>`
      : `<span class="badge">QoS Slice Inactive</span>`);

    const topoBox = document.getElementById('topo-box');
    if (l.topology) {
      topoBox.textContent = l.topology;
      topoBox.classList.remove('hidden');
    } else {
      topoBox.classList.add('hidden');
    }
  } else {
    document.getElementById('tab-linux').textContent = 'Linux Stack (Linux Only)';
    document.getElementById('linux-unsupported').classList.remove('hidden');
    document.getElementById('linux-grid').classList.add('hidden');
  }

  document.getElementById('status-badges').innerHTML = badges.join('');
  document.getElementById('launch-opts-code').textContent = STATUS.launch_opts;
  document.getElementById('launch-note').textContent = STATUS.launch_note || '';

  const verifyCb = document.getElementById('opt-verify');
  verifyCb.disabled = !STATUS.s2v_cli;
  if (!STATUS.s2v_cli) verifyCb.checked = false;

  updateButtons();
}

async function postJson(url, body) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': TOKEN },
    body: JSON.stringify(body || {}),
  });
  const data = await r.json();
  if (!r.ok) {
    appendLog('err', data.error || ('Request failed: ' + r.status));
  }
  return data;
}

async function runApplyVpk() {
  const mods = Array.from(document.querySelectorAll('.mod-cb:checked')).map(cb => cb.value);
  await postJson('/api/apply_vpk', {
    citadel_dir: document.getElementById('citadel-input').value.trim(),
    modules: mods,
    patch_gameinfo: document.getElementById('opt-gameinfo').checked,
    optimize_addons: document.getElementById('opt-addons').checked,
    verify_vpk: document.getElementById('opt-verify').checked,
  });
}

async function runVerifyVpk() {
  await postJson('/api/verify_vpk', {
    citadel_dir: document.getElementById('citadel-input').value.trim(),
  });
}

async function runUninstall() {
  if (!confirm('Remove installed performance VPKs, restore addon backups, and revert managed gameinfo.gi edits?')) return;
  await postJson('/api/uninstall', {
    citadel_dir: document.getElementById('citadel-input').value.trim(),
  });
}

async function runLinuxAction(action) {
  await postJson('/api/linux_action', {
    action,
    enable_scx: document.getElementById('opt-enable-scx').checked,
    allow_perf: document.getElementById('opt-allow-perf').checked,
  });
}

async function cancelJob() {
  await postJson('/api/cancel', {});
}

async function shutdownServer() {
  await postJson('/api/shutdown', {});
  document.body.innerHTML = '<div style="padding:40px;text-align:center;color:#93a0b8;font-family:system-ui;">Patcher GUI stopped. You can close this tab.</div>';
}

function copyLaunchOpts() {
  const txt = document.getElementById('launch-opts-code').textContent;
  navigator.clipboard.writeText(txt).then(() => appendLog('ok', 'Copied Steam Launch Options to clipboard.'));
}

function appendLog(level, text) {
  const con = document.getElementById('console');
  const div = document.createElement('div');
  div.className = 'log-' + (level || 'info');
  div.textContent = text;
  con.appendChild(div);
  con.scrollTop = con.scrollHeight;
}

function connectStream() {
  const es = new EventSource('/api/stream');
  es.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === 'clear') {
      document.getElementById('console').innerHTML = '';
    } else if (ev.type === 'log') {
      appendLog(ev.level, ev.text);
    } else if (ev.type === 'state') {
      JOB_RUNNING = !!ev.running;
      const lbl = document.getElementById('progress-label');
      const fill = document.getElementById('progress-fill');
      if (ev.running) {
        lbl.textContent = `${ev.job_name} — [${ev.step_idx}/${ev.step_total}] ${ev.step_label}`;
        const pct = ev.step_total > 0 ? Math.round((ev.step_idx / ev.step_total) * 100) : 10;
        fill.style.width = pct + '%';
      } else {
        lbl.textContent = ev.job_name ? `${ev.job_name}: ${ev.step_label}` : 'Ready';
        fill.style.width = ev.status === 'ok' ? '100%' : '0%';
      }
      updateButtons();
    } else if (ev.type === 'refresh') {
      refreshStatus();
    }
  };
}

connectStream();
refreshStatus();
</script>
</body>
</html>
"""


class PatcherHandler(BaseHTTPRequestHandler):
    server_version = "DeadlockPatcherGUI/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Dict[str, Any], code: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Optional[Dict[str, Any]]:
        if self.headers.get("X-CSRF-Token") != CSRF_TOKEN:
            self._send_json({"error": "Invalid CSRF token"}, HTTPStatus.FORBIDDEN)
            return None
        try:
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(n, 65536)) if n > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json({"error": "Malformed JSON payload"}, HTTPStatus.BAD_REQUEST)
            return None

    def _validate_citadel(self, citadel_dir: str) -> Optional[str]:
        p = os.path.abspath(os.path.expanduser(citadel_dir or ""))
        if not os.path.isdir(p):
            self._send_json({"error": f"Directory not found: {p}"}, HTTPStatus.BAD_REQUEST)
            return None
        if not (os.path.isfile(os.path.join(p, "pak01_dir.vpk")) or os.path.isfile(os.path.join(p, "gameinfo.gi"))):
            self._send_json(
                {"error": f"Not a valid Deadlock citadel/ directory (missing pak01_dir.vpk / gameinfo.gi): {p}"},
                HTTPStatus.BAD_REQUEST,
            )
            return None
        return p

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            body = HTML_PAGE.replace("__CSRF_TOKEN_JSON__", json.dumps(CSRF_TOKEN)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/status":
            qs = parse_qs(parsed.query)
            citadel = (qs.get("citadel") or [""])[0].strip()
            if not citadel:
                disc = discover_deadlock_citadel()
                default_fallback = (
                    r"C:\Program Files (x86)\Steam\steamapps\common\Deadlock\game\citadel"
                    if IS_WINDOWS
                    else os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel")
                )
                citadel = disc[0] if disc else default_fallback
            self._send_json(get_system_status(citadel))
            return

        if parsed.path == "/api/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = JOBS.subscribe()
            try:
                while True:
                    try:
                        ev = q.get(timeout=15)
                        msg = f"data: {json.dumps(ev)}\n\n".encode("utf-8")
                    except queue.Empty:
                        msg = b": keepalive\n\n"
                    self.wfile.write(msg)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                JOBS.unsubscribe(q)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        data = self._read_json()
        if data is None:
            return

        if parsed.path == "/api/cancel":
            ok, msg = JOBS.cancel()
            self._send_json({"ok": ok, "message": msg})
            return

        if parsed.path == "/api/shutdown":
            self._send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if parsed.path == "/api/apply_vpk":
            if is_deadlock_running():
                self._send_json({"error": "Close Deadlock before applying patches."}, HTTPStatus.CONFLICT)
                return
            citadel = self._validate_citadel(str(data.get("citadel_dir", "")))
            if not citadel:
                return
            sel_ids = [mid for mid in data.get("modules", []) if mid in MODULE_BY_ID]
            patch_gi = bool(data.get("patch_gameinfo", True))
            opt_addons = bool(data.get("optimize_addons", True))
            verify_vpk = bool(data.get("verify_vpk", False))
            if not sel_ids and not patch_gi and not opt_addons:
                self._send_json({"error": "Select at least one module or option to apply."}, HTTPStatus.BAD_REQUEST)
                return

            env = {"DEADLOCK_CITADEL": citadel, "DEADLOCK_PERF_DATA_DIR": DATA_DIR}
            steps: List[Tuple[str, List[str], Dict[str, str], str]] = []

            if patch_gi:
                steps.append(("Patch gameinfo.gi", python_script_argv("apply_gameinfo.py"), env, REPO_DIR))
            if opt_addons:
                steps.append(
                    (
                        "Optimize active citadel/addons/*.vpk",
                        python_script_argv("optimize_grimoire_vpks.py", ["--apply"]),
                        env,
                        REPO_DIR,
                    )
                )
            for mid in sel_ids:
                mod = MODULE_BY_ID[mid]
                steps.append((f"Build {mod['name']}", python_script_argv(mod["script"]), env, REPO_DIR))

            if sel_ids:
                merge_args = ["--allow-missing"] if len(sel_ids) < len(MODULES) else []
                steps.append(
                    (
                        "Merge selected modules into unified chunked VPK",
                        python_script_argv("merge_perf_vpk.py", merge_args),
                        env,
                        REPO_DIR,
                    )
                )

            if verify_vpk and sel_ids:
                s2v = find_s2v_cli()
                if s2v:
                    vpk_path = os.path.join(citadel, "perf_mods", "pak01_dir.vpk")
                    threads = str(max(2, min(8, os.cpu_count() or 4)))
                    steps.append(
                        (
                            "Validate unified VPK with Source2Viewer-CLI --test",
                            [s2v, "--test", "--threads", threads, "-i", vpk_path],
                            env,
                            REPO_DIR,
                        )
                    )

            selected_vpks = {MODULE_BY_ID[mid]["vpk"] for mid in sel_ids}

            def clean_unselected(log_fn: Any) -> None:
                if not sel_ids:
                    return
                dist_dir = os.path.join(DATA_DIR, "dist")
                os.makedirs(dist_dir, exist_ok=True)
                for m in MODULES:
                    if m["vpk"] not in selected_vpks:
                        stale = os.path.join(dist_dir, m["vpk"])
                        if os.path.exists(stale):
                            os.unlink(stale)
                            log_fn(f"Removed stale unselected module VPK: {m['vpk']}")

            ok, msg = JOBS.start("Apply Source 2 Performance Patches", steps, pre_hook=clean_unselected)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        if parsed.path == "/api/verify_vpk":
            citadel = self._validate_citadel(str(data.get("citadel_dir", "")))
            if not citadel:
                return
            s2v = find_s2v_cli()
            if not s2v:
                self._send_json({"error": "Source2Viewer-CLI not found on PATH."}, HTTPStatus.BAD_REQUEST)
                return
            vpk_path = os.path.join(citadel, "perf_mods", "pak01_dir.vpk")
            if not os.path.isfile(vpk_path):
                self._send_json({"error": f"No installed VPK found at {vpk_path}"}, HTTPStatus.BAD_REQUEST)
                return
            threads = str(max(2, min(8, os.cpu_count() or 4)))
            ok, msg = JOBS.start(
                "Verify Installed VPK",
                [("Run Source2Viewer-CLI --test", [s2v, "--test", "--threads", threads, "-i", vpk_path], {}, REPO_DIR)],
            )
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        if parsed.path == "/api/uninstall":
            if is_deadlock_running():
                self._send_json({"error": "Close Deadlock before uninstalling mods."}, HTTPStatus.CONFLICT)
                return
            citadel = self._validate_citadel(str(data.get("citadel_dir", "")))
            if not citadel:
                return
            steps = [
                (
                    "Uninstall mods & restore gameinfo.gi",
                    python_script_argv("uninstall_mods.py"),
                    {"DEADLOCK_CITADEL": citadel, "DEADLOCK_PERF_DATA_DIR": DATA_DIR},
                    REPO_DIR,
                )
            ]
            ok, msg = JOBS.start("Uninstall Deadlock Performance Mods", steps)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        if parsed.path == "/api/linux_action":
            action = str(data.get("action", ""))
            env_info = detect_environment()
            scx_bin = os.path.join(DATA_DIR, "heroic_builds", "scx_source2", "scx_source2")
            caps = compute_capabilities(env_info, os.path.isfile(scx_bin) and os.access(scx_bin, os.X_OK))
            cap = caps.get(action)
            if not cap:
                self._send_json({"error": f"Unknown Linux action: {action}"}, HTTPStatus.BAD_REQUEST)
                return
            if not cap["supported"]:
                self._send_json({"error": f"Blocked by environment check: {cap['reason']}"}, HTTPStatus.BAD_REQUEST)
                return

            sync_runtime_files_to_data_dir()
            env_data = {"DEADLOCK_PERF_DATA_DIR": DATA_DIR}
            if action == "build_scx":
                scx_dir = os.path.join(DATA_DIR, "heroic_builds", "scx_source2")
                steps = [
                    ("Compile scx_source2 BPF scheduler", ["make", "-C", scx_dir], env_data, DATA_DIR),
                    ("Detect CPU topology", [os.path.join(scx_dir, "scx_source2"), "--print-topology"], env_data, DATA_DIR),
                ]
                ok, msg = JOBS.start("Build scx_source2", steps)
            elif action == "build_radv":
                script = os.path.join(DATA_DIR, "heroic_builds", "radv_patches", "build-radv-heroic.sh")
                steps = [("Build patched Mesa RADV (ThinLTO + -march=native)", ["bash", script, "--no-pgo"], env_data, DATA_DIR)]
                ok, msg = JOBS.start("Build Patched Mesa RADV", steps)
            elif action == "apply_system":
                pkexec = shutil.which("pkexec")
                assert pkexec is not None
                argv = [pkexec, "bash", os.path.join(DATA_DIR, "apply-round6-heroic-system.sh")]
                if data.get("enable_scx") and cap.get("can_enable_scx"):
                    argv.append("--enable-scx-source2")
                if data.get("allow_perf"):
                    argv.append("--allow-perf")
                steps = [("Apply Linux QoS & System Tuning (pkexec)", argv, env_data, DATA_DIR)]
                ok, msg = JOBS.start("Apply Linux System Tuning", steps)
            else:  # diag_once
                steps = [
                    (
                        "Capture Live Diagnostics Snapshot",
                        python_script_argv("deadlock_diag.py", ["--once"]),
                        env_data,
                        DATA_DIR,
                    )
                ]
                ok, msg = JOBS.start("Diagnostics Snapshot", steps)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def run_internal_script(script_name: str, script_args: List[str]) -> int:
    if script_name not in ALLOWED_SCRIPTS:
        sys.stderr.write(f"ERROR: Script not allowlisted: {script_name}\n")
        return 2
    script_path = os.path.join(REPO_DIR, script_name)
    if not os.path.isfile(script_path):
        sys.stderr.write(f"ERROR: Bundled script missing: {script_path}\n")
        return 1
    if REPO_DIR not in sys.path:
        sys.path.insert(0, REPO_DIR)
    sys.argv = [script_path, *script_args]
    try:
        runpy.run_path(script_path, run_name="__main__")
        return 0
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)


def main() -> None:
    # Under PyInstaller --noconsole on Windows, sys.stdout/stderr can be None unless piped
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    # Fast internal dispatch for PyInstaller frozen child processes
    if len(sys.argv) >= 3 and sys.argv[1] == "--run-script":
        sys.exit(run_internal_script(sys.argv[2], sys.argv[3:]))

    ap = argparse.ArgumentParser(description="Launch the Deadlock Performance Patcher local web GUI.")
    ap.add_argument("--port", type=int, default=0, help="Loopback TCP port (default: auto-pick free port).")
    ap.add_argument("--no-open", action="store_true", help="Do not automatically open a browser tab.")
    args = ap.parse_args()

    sync_runtime_files_to_data_dir()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), PatcherHandler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    print(f"Deadlock Perf Patcher GUI listening on {url}")
    print("Press Ctrl+C (or click Quit in the GUI) to stop.")
    sys.stdout.flush()

    if not args.no_open:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Patcher GUI...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
