#!/usr/bin/env bash
set -euo pipefail

MOD_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CITADEL_DIR="${DEADLOCK_CITADEL:-$HOME/.local/share/Steam/steamapps/common/Deadlock/game/citadel}"
INSTALL_DIR="$CITADEL_DIR/perf_mods"
export DEADLOCK_CITADEL="$CITADEL_DIR"

if pgrep -fi '(^|[/\\])deadlock\.exe(\s|$)' >/dev/null 2>&1; then
    echo "ERROR: Close Deadlock before rebuilding/installing performance VPKs."
    exit 1
fi

PY="${PYTHON:-python3}"

echo "==> Merging SearchPath & Native 1080p High-FPS profile into gameinfo.gi..."
"$PY" "$MOD_DIR/apply_gameinfo.py"

echo "==> Optimizing active Grimoire addons (textures + addon particles + QoLLock HUD CSS + dev-junk strip)..."
"$PY" "$MOD_DIR/optimize_grimoire_vpks.py" --apply

echo "==> Building Mod 1: Panorama HUD Perf module..."
"$PY" "$MOD_DIR/build_panorama_hud_mod.py"

echo "==> Building Mod 2: Perceptual VRAM, Flat-4x4 Collapse & 2K World Texture Optimizer..."
"$PY" "$MOD_DIR/build_vram_texture_mod.py"

echo "==> Building Mod 3: 18,022-Particle Binary KV3 AST Compiler (depth feathering preserved)..."
"$PY" "$MOD_DIR/build_particle_perf_mod.py"

echo "==> Building Mod 4: Material & Shader Permutation Consolidator (SSAO & specular preserved)..."
"$PY" "$MOD_DIR/build_material_perf_mod.py"

echo "==> Building Mod 5: 3-Layer Audio CPU & DSP Optimizer..."
"$PY" "$MOD_DIR/build_audio_perf_mod.py"

echo "==> Building Mod 6: .vmdl_c LOD Switch & Breakable Debris Optimizer..."
"$PY" "$MOD_DIR/build_model_perf_mod.py"

echo "==> Building Mod 7: Clean Vignette Removal & Subtle Noir Bloom..."
"$PY" "$MOD_DIR/build_postprocess_mod.py"

echo "==> Building Mod 9: AnimGraph2 Surgical IK & LookAt Compiler..."
"$PY" "$MOD_DIR/build_animgraph2_mod.py"

echo "==> Building Mod 10: HUD 3D ParticleScenePanel Eliminator..."
"$PY" "$MOD_DIR/build_hud_3d_strip_mod.py"

echo "==> Merging all modules into ONE chunked mod ($INSTALL_DIR/pak01_dir.vpk)..."
rm -rf "$CITADEL_DIR/perf_hud"
"$PY" "$MOD_DIR/merge_perf_vpk.py"

echo "==> Done! Installed unified VPK:"
ls -lh "$INSTALL_DIR"
