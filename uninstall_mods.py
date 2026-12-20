#!/usr/bin/env python3
"""
Cross-platform (Linux & Windows) uninstaller for Deadlock performance mods.
Removes `citadel/perf_mods` & `citadel/perf_hud`, restores Grimoire addon backups
(if present), and reverts managed edits in `citadel/gameinfo.gi`.
"""

import os
import platform
import re
import shutil
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.path.expanduser(os.environ.get("DEADLOCK_PERF_DATA_DIR", SCRIPT_DIR)))
CITADEL_DIR = os.environ.get(
    "DEADLOCK_CITADEL",
    os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"),
)


def is_deadlock_running() -> bool:
    sys_name = platform.system()
    try:
        if sys_name == "Linux":
            r = subprocess.run(
                ["pgrep", "-fi", r"(^|[/\\])deadlock\.exe(\s|$)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return r.returncode == 0
        if sys_name == "Windows":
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


def revert_gameinfo(gameinfo_path: str) -> None:
    if not os.path.isfile(gameinfo_path):
        print(f"Skipping gameinfo.gi (not found at {gameinfo_path})")
        return

    with open(gameinfo_path, "rb") as f:
        raw = f.read()

    crlf = b"\r\n" in raw
    txt = raw.decode("utf-8")
    if crlf:
        txt = txt.replace("\r\n", "\n")

    # 1. Remove managed SearchPaths
    txt = re.sub(r"[^\n]*citadel/perf_mods[^\n]*\n", "", txt)
    txt = re.sub(r"[^\n]*citadel/perf_hud[^\n]*\n", "", txt)

    # 1b. Remove the Mod/Write boot-path entries we added in apply_gameinfo.py,
    #     but ONLY if no other non-stock "Game" search path remains (e.g. a
    #     third-party mod manager's `Game citadel/addons`). If such entries
    #     exist, leaving Mod/Write in place is what keeps their
    #     LegacyUserSettingsPathID="MOD" from crashing on user_keys_default.
    non_stock_games = re.findall(
        r"^[ \t]*Game[ \t]+(\S+)[ \t]*$",
        txt,
        re.MULTILINE,
    )
    keep_modwrite = any(g not in ("citadel", "core") for g in non_stock_games)
    if not keep_modwrite:
        for key in ("citadel", "core"):
            for kind in ("Mod", "Write"):
                txt = re.sub(
                    rf"^[ \t]*{kind}[ \t]+{key}[ \t]*\n",
                    "",
                    txt,
                    flags=re.MULTILINE,
                )

    # 2. Strip managed ConVars profile block
    txt = re.sub(
        r"\n*\t*// ==== [^\n]*Profile[^\n]*\n.*?// ==== End [^\n]*Profile ====\n?",
        "\n",
        txt,
        flags=re.DOTALL,
    )

    # 3. Restore Valve default ConVars modified in-place
    txt = re.sub(r'("fps_max"\s+)"[^"]+"', r'\1"400"', txt, count=1)
    txt = re.sub(r'("fps_max_ui"\s+)"[^"]+"', r'\1"120"', txt, count=1)
    txt = re.sub(r'("panorama_js_minidumps"\s+)"[^"]+"', r'\1"1"', txt, count=1)

    # 4. Restore Valve default WorldRenderer / SceneSystem keys & strip managed additions
    txt = re.sub(r"(GrassCastsShadows\s+)\d+", r"\g<1>1", txt, count=1)
    txt = re.sub(r"(CSMCascadeResolution\s+)\d+", r"\g<1>2048", txt, count=1)
    txt = re.sub(r"(DefaultShadowTextureWidth\s+)\d+", r"\g<1>6144", txt, count=1)
    txt = re.sub(r"(DefaultShadowTextureHeight\s+)\d+", r"\g<1>6144", txt, count=1)
    txt = re.sub(r"^[ \t]*ShadowTextureImageFormat_D16\s+\d+[^\n]*\n", "", txt, flags=re.MULTILINE)
    txt = re.sub(r"^[ \t]*DisableShadowFullSort\s+\d+[^\n]*\n", "", txt, flags=re.MULTILINE)

    if txt.count("{") != txt.count("}"):
        raise RuntimeError(f"Brace mismatch after cleaning {gameinfo_path}: {txt.count('{')} vs {txt.count('}')}")

    out = txt.replace("\n", "\r\n") if crlf else txt
    tmp = gameinfo_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(out.encode("utf-8"))
    os.replace(tmp, gameinfo_path)
    print(f"Reverted managed edits in {gameinfo_path}")


def main() -> None:
    if is_deadlock_running():
        sys.stderr.write("ERROR: Close Deadlock before uninstalling performance mods.\n")
        sys.exit(1)

    grimoire_bak = os.path.join(DATA_DIR, "grimoire-orig-backups")
    if os.path.isdir(grimoire_bak):
        print("==> Restoring original addon VPK backups...")
        try:
            import optimize_grimoire_vpks
            old_argv = sys.argv
            sys.argv = ["optimize_grimoire_vpks.py", "--restore"]
            try:
                optimize_grimoire_vpks.main()
            finally:
                sys.argv = old_argv
        except Exception as exc:
            print(f"WARN: Failed restoring addon backups: {exc}")

    for sub in ("perf_hud", "perf_mods"):
        target = os.path.join(CITADEL_DIR, sub)
        if os.path.isdir(target):
            shutil.rmtree(target)
            print(f"Removed {target}")

    revert_gameinfo(os.path.join(CITADEL_DIR, "gameinfo.gi"))
    print("Uninstall complete.")


if __name__ == "__main__":
    main()
