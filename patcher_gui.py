#!/usr/bin/env python3
"""
Deadlock Performance Optimizer — Zero-Dependency Local Patcher GUI

Starts a loopback-only (127.0.0.1) interactive web GUI using only the Python 3
standard library (no tkinter/PyQt/GTK/pip packages required). Works on Linux
(Arch/Hyprland/SteamOS/Ubuntu/Fedora) and Windows (Source 2 VPK patcher).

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

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.path.expanduser(os.environ.get("DEADLOCK_PERF_DATA_DIR", REPO_DIR)))
IS_LINUX = platform.system() == "Linux"
CSRF_TOKEN = secrets.token_urlsafe(24)


def sync_runtime_files_to_data_dir() -> None:
    """When running from a read-only AppImage, sync helper scripts & buildable sources to writable DATA_DIR."""
    if os.path.abspath(DATA_DIR) == os.path.abspath(REPO_DIR):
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

# Allowlisted Source 2 VPK mod modules (order matches merge precedence)
MODULES: List[Dict[str, str]] = [
    {
        "id": "mod1",
        "name": "Mod 1 — Panorama HUD CSS",
        "script": "build_panorama_hud_mod.py",
        "vpk": "pak01_panorama_hud_perf_dir.vpk",
        "desc": "Strips Gaussian world-blur, decorative CSS loops, and shadows while keeping functional lock-on & channel indicators.",
    },
    {
        "id": "mod2",
        "name": "Mod 2 — Lossless VRAM Texture Mip-Trim",
        "script": "build_vram_texture_mod.py",
        "vpk": "pak02_vram_texture_opt_dir.vpk",
        "desc": "Lossless mip-chain truncation across 2,184 textures (11.49 GB → 1.92 GB, -83.3% VRAM footprint) + flat 4×4 collapse.",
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
        "desc": "INSG byte-verified static shader combo consolidation (673 → 612 pbr.vfx pipelines; heroes & objectives protected).",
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
        "desc": "Removes dark edge vignette, unclips Hable HDR curve (0.00 ms cost, zero LUT color cast), tightens bloom.",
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


def discover_deadlock_citadel() -> List[str]:
    """Auto-discover Deadlock `game/citadel` directories across Steam libraries."""
    found: List[str] = []
    seen = set()

    def add_if_valid(path: str) -> None:
        norm = os.path.abspath(os.path.expanduser(path))
        if norm in seen:
            return
        if os.path.isfile(os.path.join(norm, "pak01_dir.vpk")) or os.path.isfile(os.path.join(norm, "gameinfo.gi")):
            seen.add(norm)
            found.append(norm)

    env_dir = os.environ.get("DEADLOCK_CITADEL")
    if env_dir:
        add_if_valid(env_dir)

    steam_roots = [
        "~/.local/share/Steam",
        "~/.steam/steam",
        "~/.steam/root",
        "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
    ]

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
    for cand in (
        shutil.which("Source2Viewer-CLI"),
        os.path.expanduser("~/.local/bin/Source2Viewer-CLI"),
        "/usr/local/bin/Source2Viewer-CLI",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def is_deadlock_running() -> bool:
    if IS_LINUX:
        try:
            r = subprocess.run(
                ["pgrep", "-fi", r"(^|[/\\])deadlock\.exe(\s|$)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return r.returncode == 0
        except OSError:
            return False
    return False


def get_system_status(citadel_dir: str) -> Dict[str, Any]:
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
    if citadel_valid:
        gi = os.path.join(citadel_dir, "gameinfo.gi")
        if os.path.isfile(gi):
            try:
                with open(gi, "r", encoding="utf-8", errors="ignore") as f:
                    gameinfo_patched = "citadel/perf_mods" in f.read()
            except OSError:
                pass

    s2v = find_s2v_cli()

    linux_info: Dict[str, Any] = {"supported": IS_LINUX}
    if IS_LINUX:
        scx_bin = os.path.join(DATA_DIR, "heroic_builds", "scx_source2", "scx_source2")
        scx_built = os.path.isfile(scx_bin) and os.access(scx_bin, os.X_OK)
        scx_ops = ""
        try:
            with open("/sys/kernel/sched_ext/root/ops", "r", encoding="utf-8") as f:
                scx_ops = f.read().strip()
        except OSError:
            pass
        radv_icd = os.path.join(DATA_DIR, "heroic_builds", "radv_heroic", "radeon_icd.deadlock.json")
        radv_built = os.path.isfile(radv_icd)
        qos_active = False
        qos_dmem = ""
        try:
            with open("/sys/fs/cgroup/deadlock-qos.slice/dmem.min", "r", encoding="utf-8") as f:
                qos_dmem = f.read().strip()
                qos_active = bool(qos_dmem)
        except OSError:
            pass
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
                "has_pkexec": bool(shutil.which("pkexec")),
                "has_clang": bool(shutil.which("clang")),
                "has_bpftool": bool(shutil.which("bpftool")),
                "topology": topo_preview,
            }
        )

    wrap_path = os.path.join(DATA_DIR, "deadlock-diag-wrap.sh")
    launch_opts = (
        f'LD_PRELOAD="" DISABLE_VK_LAYER_VALVE_steam_overlay_1=1 PROTON_USE_XALIA=0 '
        f'MESA_SHADER_CACHE_MAX_SIZE=12G PROTON_ENABLE_WAYLAND=1 WINE_QPC_TSC_UNORDERED=1 '
        f'gamemoderun "{wrap_path}" %command% -vulkan -nojoy -condebug +exec autoexec'
    )

    return {
        "repo_dir": REPO_DIR,
        "citadel_dir": citadel_dir,
        "citadel_valid": citadel_valid,
        "discovered_dirs": discover_deadlock_citadel(),
        "deadlock_running": is_deadlock_running(),
        "vpk_installed": vpk_installed,
        "vpk_info": vpk_info,
        "gameinfo_patched": gameinfo_patched,
        "s2v_cli": s2v or "",
        "linux": linux_info,
        "launch_opts": launch_opts,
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
                self._emit(
                    {"type": "log", "level": "ok", "text": f"\n✓ {job_name} completed in {elapsed:.1f}s."}
                )
            else:
                self._emit(
                    {"type": "log", "level": "err", "text": f"\n✗ {job_name} stopped after {elapsed:.1f}s."}
                )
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
    --blue: #58a6ff;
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
  input[type="text"], select {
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
  button:disabled { opacity: 0.45; cursor: not-allowed; }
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
  .linux-card h3 { margin: 0 0 4px; font-size: 14px; color: var(--gold); }
  .linux-card p { margin: 0; font-size: 12.5px; color: var(--muted); }
  pre.topo {
    margin: 8px 0 0; padding: 8px; background: var(--bg); border: 1px solid var(--border);
    border-radius: 6px; font-family: var(--mono); font-size: 11.5px; color: #b7c5de; overflow-x: auto;
  }

  .launch-box {
    display: flex; gap: 8px; align-items: center; margin-top: 8px;
  }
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
      <span>Deadlock Installation</span>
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

  <!-- TAB 2: LINUX HEROIC STACK -->
  <div id="pane-linux" class="card hidden">
    <h2><span>Linux / AMD / Kernel Stack (Optional)</span></h2>
    <div id="linux-unsupported" class="hidden" style="color:var(--muted);">
      Linux-only features (<code>scx_source2</code>, Mesa RADV patch, <code>cgroup v2 dmem</code>) are disabled on non-Linux systems.
    </div>
    <div id="linux-grid" class="linux-grid">
      <div class="linux-card">
        <div>
          <h3>1. scx_source2 eBPF Scheduler</h3>
          <p>Compiles the topology-auto-detecting <code>sched_ext</code> BPF scheduler (MainThrd golden core + dynamic 1-core SMT guard + BG quarantine).</p>
          <pre id="topo-box" class="topo hidden"></pre>
        </div>
        <button class="job-btn" onclick="runLinuxAction('build_scx')">Build scx_source2</button>
      </div>

      <div class="linux-card">
        <div>
          <h3>2. Patched Mesa RADV</h3>
          <p>Downloads Mesa 26.3.1, applies the spec-legal descriptor-pool patch, and builds with Clang ThinLTO + <code>-march=native</code> (fast non-PGO build; run CLI for 2-stage Warm-PGO).</p>
        </div>
        <button class="job-btn" onclick="runLinuxAction('build_radv')">Build Patched RADV (~5-10 min)</button>
      </div>

      <div class="linux-card">
        <div>
          <h3>3. Linux 7.x dmem VRAM QoS &amp; System Tuning</h3>
          <p>Runs <code>apply-round6-heroic-system.sh</code> via Polkit (<code>pkexec</code>): sets up <code>/deadlock-qos.slice</code> VRAM protection, Zen 3 mTHP, and optional <code>scx_source2</code> systemd unit.</p>
          <div style="margin-top:8px; display:flex; flex-direction:column; gap:5px; font-size:12.5px;">
            <label><input type="checkbox" id="opt-enable-scx" /> Enable &amp; activate <code>scx-source2.service</code></label>
            <label><input type="checkbox" id="opt-allow-perf" /> Allow unprivileged <code>perf</code> profiling</label>
          </div>
        </div>
        <button class="job-btn primary" onclick="runLinuxAction('apply_system')">Apply System Tuning (pkexec)</button>
      </div>

      <div class="linux-card">
        <div>
          <h3>4. Live Diagnostics Snapshot</h3>
          <p>Captures VRAM, GTT, desktop VRAM consumers, RAM, zram0, buddy hugepages, and active scheduler into <code>diag_logs/</code>.</p>
        </div>
        <button class="job-btn" onclick="runLinuxAction('diag_once')">Run Diagnostics Snapshot</button>
      </div>
    </div>
  </div>

  <!-- TAB 3: LAUNCH OPTIONS -->
  <div id="pane-launch" class="card hidden">
    <h2><span>Recommended Steam Launch Options (Linux / Proton)</span></h2>
    <p style="margin:0 0 8px; color:var(--muted); font-size:13px;">
      Right-click <strong>Deadlock</strong> in Steam &rarr; <strong>Properties</strong> &rarr; <strong>General</strong> &rarr; <strong>Launch Options</strong>.
      Automatically activates Heroic RADV (if built), joins <code>/deadlock-qos.slice</code> (if configured), and runs post-match diagnostics.
    </p>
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

function updateButtons() {
  const valid = STATUS && STATUS.citadel_valid;
  const dlRun = STATUS && STATUS.deadlock_running;
  document.getElementById('btn-apply').disabled = JOB_RUNNING || !valid || dlRun;
  document.getElementById('btn-uninstall').disabled = JOB_RUNNING || !valid || dlRun;
  document.getElementById('btn-verify').disabled = JOB_RUNNING || !valid || !(STATUS && STATUS.s2v_cli && STATUS.vpk_installed);
  document.querySelectorAll('.job-btn').forEach(b => b.disabled = JOB_RUNNING);
  document.getElementById('btn-cancel').classList.toggle('hidden', !JOB_RUNNING);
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

  const badges = [];
  badges.push(STATUS.citadel_valid
    ? `<span class="badge ok">citadel/ verified</span>`
    : `<span class="badge err">Invalid citadel/ path</span>`);
  badges.push(STATUS.vpk_installed
    ? `<span class="badge ok">VPK Installed: ${esc(STATUS.vpk_info)}</span>`
    : `<span class="badge">VPK Not Installed</span>`);
  badges.push(STATUS.gameinfo_patched
    ? `<span class="badge ok">gameinfo.gi Patched</span>`
    : `<span class="badge">gameinfo.gi Stock</span>`);
  badges.push(STATUS.s2v_cli
    ? `<span class="badge ok">Source2Viewer-CLI Ready</span>`
    : `<span class="badge">Source2Viewer-CLI Not Found (optional)</span>`);

  if (STATUS.linux && STATUS.linux.supported) {
    const l = STATUS.linux;
    badges.push(l.scx_ops === 'scx_source2'
      ? `<span class="badge ok">sched_ext: scx_source2 active</span>`
      : `<span class="badge">sched_ext: ${esc(l.scx_ops)}</span>`);
    badges.push(l.radv_built
      ? `<span class="badge ok">Patched RADV Built</span>`
      : `<span class="badge">Patched RADV Not Built</span>`);
    badges.push(l.qos_active
      ? `<span class="badge ok">dmem QoS Active</span>`
      : `<span class="badge">dmem QoS Inactive</span>`);

    const topoBox = document.getElementById('topo-box');
    if (l.topology) {
      topoBox.textContent = l.topology;
      topoBox.classList.remove('hidden');
    } else {
      topoBox.classList.add('hidden');
    }
  } else {
    document.getElementById('linux-unsupported').classList.remove('hidden');
    document.getElementById('linux-grid').classList.add('hidden');
  }

  document.getElementById('status-badges').innerHTML = badges.join('');
  document.getElementById('launch-opts-code').textContent = STATUS.launch_opts;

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
    server_version = "DeadlockPatcherGUI/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep terminal clean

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
                citadel = disc[0] if disc else os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel")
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

            py = sys.executable or "python3"
            env = {"DEADLOCK_CITADEL": citadel, "DEADLOCK_PERF_DATA_DIR": DATA_DIR}
            steps: List[Tuple[str, List[str], Dict[str, str], str]] = []

            if patch_gi:
                steps.append(("Patch gameinfo.gi", [py, os.path.join(REPO_DIR, "apply_gameinfo.py")], env, REPO_DIR))
            if opt_addons:
                steps.append(
                    (
                        "Optimize active citadel/addons/*.vpk",
                        [py, os.path.join(REPO_DIR, "optimize_grimoire_vpks.py"), "--apply"],
                        env,
                        REPO_DIR,
                    )
                )
            for mid in sel_ids:
                mod = MODULE_BY_ID[mid]
                steps.append((f"Build {mod['name']}", [py, os.path.join(REPO_DIR, mod["script"])], env, REPO_DIR))

            if sel_ids:
                merge_argv = [py, os.path.join(REPO_DIR, "merge_perf_vpk.py")]
                if len(sel_ids) < len(MODULES):
                    merge_argv.append("--allow-missing")
                steps.append(("Merge selected modules into unified chunked VPK", merge_argv, env, REPO_DIR))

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
                self._send_json({"error": "Source2Viewer-CLI not found on PATH or ~/.local/bin."}, HTTPStatus.BAD_REQUEST)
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
                    ["bash", os.path.join(REPO_DIR, "uninstall.sh")],
                    {"DEADLOCK_CITADEL": citadel, "DEADLOCK_PERF_DATA_DIR": DATA_DIR},
                    REPO_DIR,
                )
            ]
            ok, msg = JOBS.start("Uninstall Deadlock Performance Mods", steps)
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        if parsed.path == "/api/linux_action":
            if not IS_LINUX:
                self._send_json({"error": "Linux-only action."}, HTTPStatus.BAD_REQUEST)
                return
            action = str(data.get("action", ""))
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
                if not pkexec:
                    self._send_json({"error": "pkexec not found; run apply-round6-heroic-system.sh with sudo in a terminal."}, HTTPStatus.BAD_REQUEST)
                    return
                argv = [pkexec, "bash", os.path.join(DATA_DIR, "apply-round6-heroic-system.sh")]
                if data.get("enable_scx"):
                    argv.append("--enable-scx-source2")
                if data.get("allow_perf"):
                    argv.append("--allow-perf")
                steps = [("Apply Linux 7.x dmem VRAM QoS & System Tuning (pkexec)", argv, env_data, DATA_DIR)]
                ok, msg = JOBS.start("Apply Linux System Tuning", steps)
            elif action == "diag_once":
                py = sys.executable or "python3"
                steps = [("Capture Live Diagnostics Snapshot", [py, os.path.join(DATA_DIR, "deadlock_diag.py"), "--once"], env_data, DATA_DIR)]
                ok, msg = JOBS.start("Diagnostics Snapshot", steps)
            else:
                self._send_json({"error": f"Unknown Linux action: {action}"}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"ok": ok, "message": msg}, 200 if ok else HTTPStatus.CONFLICT)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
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
