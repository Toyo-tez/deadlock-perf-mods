#!/usr/bin/env bash
set -euo pipefail

MOD_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${DEADLOCK_PERF_DATA_DIR:-$MOD_DIR}"
CITADEL_DIR="${DEADLOCK_CITADEL:-$HOME/.local/share/Steam/steamapps/common/Deadlock/game/citadel}"
GRIMOIRE_BAK="$DATA_DIR/grimoire-orig-backups"
HUD_INSTALL_DIR="$CITADEL_DIR/perf_hud"
INSTALL_DIR="$CITADEL_DIR/perf_mods"
GAMEINFO="$CITADEL_DIR/gameinfo.gi"

if pgrep -fi '(^|[/\\])deadlock\.exe(\s|$)' >/dev/null 2>&1; then
    echo "ERROR: Close Deadlock before uninstalling performance mods."
    exit 1
fi

if [ -d "$GRIMOIRE_BAK" ]; then
    echo "==> Restoring original Grimoire addon VPKs..."
    python3 "$MOD_DIR/optimize_grimoire_vpks.py" --restore
fi

rm -rf "$HUD_INSTALL_DIR" "$INSTALL_DIR"

if [ -f "$GAMEINFO" ]; then
    python3 - "$GAMEINFO" <<'PYEOF'
import os
import re
import sys

p = sys.argv[1]
with open(p, "rb") as f:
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
non_stock_games = re.findall(r"^[ \t]*Game[ \t]+(\S+)[ \t]*$", txt, re.MULTILINE)
keep_modwrite = any(g not in ("citadel", "core") for g in non_stock_games)
if not keep_modwrite:
    for key in ("citadel", "core"):
        for kind in ("Mod", "Write"):
            txt = re.sub(rf"^[ \t]*{kind}[ \t]+{key}[ \t]*\n", "", txt, flags=re.MULTILINE)

# 2. Strip managed ConVars profile block (any Profile variant written by apply_gameinfo.py)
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
txt = re.sub(r'(GrassCastsShadows\s+)\d+', r'\g<1>1', txt, count=1)
txt = re.sub(r'(CSMCascadeResolution\s+)\d+', r'\g<1>2048', txt, count=1)
txt = re.sub(r'(DefaultShadowTextureWidth\s+)\d+', r'\g<1>6144', txt, count=1)
txt = re.sub(r'(DefaultShadowTextureHeight\s+)\d+', r'\g<1>6144', txt, count=1)
txt = re.sub(r"^[ \t]*ShadowTextureImageFormat_D16\s+\d+[^\n]*\n", "", txt, flags=re.MULTILINE)
txt = re.sub(r"^[ \t]*DisableShadowFullSort\s+\d+[^\n]*\n", "", txt, flags=re.MULTILINE)

if txt.count("{") != txt.count("}"):
    raise RuntimeError(f"Brace mismatch after cleaning {p}: {txt.count('{')} vs {txt.count('}')}")

out = txt.replace("\n", "\r\n") if crlf else txt
tmp = p + ".tmp"
with open(tmp, "wb") as f:
    f.write(out.encode("utf-8"))
os.replace(tmp, p)
PYEOF
fi

echo "Removed $HUD_INSTALL_DIR and $INSTALL_DIR, restored Grimoire backups (if present), and reverted managed edits in gameinfo.gi."
echo "(Your built VPKs & scripts remain in $MOD_DIR/ if you want to reinstall.)"
