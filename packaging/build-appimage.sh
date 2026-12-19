#!/usr/bin/env bash
# Build a self-contained Linux x86_64 Type-2 AppImage for Deadlock Perf Patcher.
# Bundles standalone Python 3.14 + numpy + fallback liblz4.so.1 + all mod scripts & patches.
#
# Output:
#   ../dist/Deadlock-Perf-Patcher-x86_64.AppImage
#   ../dist/Deadlock-Perf-Patcher-x86_64.AppImage.sha256

set -euo pipefail

PKG_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$PKG_DIR/.." && pwd)"
BUILD_DIR="$PKG_DIR/build"
APPDIR="$BUILD_DIR/Deadlock-Perf-Patcher.AppDir"
OUT_DIR="$REPO_DIR/dist"
OUT_APPIMAGE="$OUT_DIR/Deadlock-Perf-Patcher-x86_64.AppImage"

PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64"

for tool in curl tar mksquashfs sha256sum; do
    command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done

mkdir -p "$BUILD_DIR" "$OUT_DIR"

PY_TAR="$BUILD_DIR/python-3.14-standalone.tar.gz"
RUNTIME_BIN="$BUILD_DIR/runtime-x86_64"

if [[ ! -f "$PY_TAR" ]]; then
    echo "==> Downloading standalone Python 3.14..."
    curl -4 -fL --retry 3 "$PY_URL" -o "$PY_TAR"
fi

if [[ ! -f "$RUNTIME_BIN" ]]; then
    echo "==> Downloading AppImage Type-2 runtime..."
    curl -4 -fL --retry 3 "$RUNTIME_URL" -o "$RUNTIME_BIN"
    chmod +x "$RUNTIME_BIN"
fi

echo "==> Assembling AppDir..."
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share/deadlock-perf-mods"

tar -xzf "$PY_TAR" -C "$APPDIR/usr"

echo "==> Installing numpy into bundled Python..."
"$APPDIR/usr/python/bin/python3" -m pip install --no-cache-dir --quiet numpy

# Trim test suites, headers, and caches to keep AppImage lean
rm -rf \
    "$APPDIR/usr/python/include" \
    "$APPDIR/usr/python/lib/python3.14/test" \
    "$APPDIR/usr/python/lib/python3.14/idlelib" \
    "$APPDIR/usr/python/lib/python3.14/tkinter" \
    "$APPDIR/usr/python/lib/python3.14/turtle"* \
    "$APPDIR/usr/python/lib/python3.14/ensurepip" \
    "$APPDIR/usr/python/lib/python3.14/site-packages/pip" \
    "$APPDIR/usr/python/lib/python3.14/site-packages/pip-"*.dist-info \
    "$APPDIR/usr/python/lib/python3.14/site-packages/numpy/tests" \
    "$APPDIR/usr/python/lib/python3.14/site-packages/numpy/"*"/tests"
find "$APPDIR/usr/python" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

# Bundle fallback liblz4.so.1 for distros without system lz4
for cand in /usr/lib/liblz4.so.1 /usr/lib/x86_64-linux-gnu/liblz4.so.1 /usr/lib64/liblz4.so.1; do
    if [[ -f "$cand" ]]; then
        cp -L "$cand" "$APPDIR/usr/lib/liblz4.so.1"
        break
    fi
done

# Copy all mod builders, patcher GUI, helper scripts, and buildable Linux patches
APP_SHARE="$APPDIR/usr/share/deadlock-perf-mods"
for fn in \
    patcher_gui.py \
    apply_gameinfo.py \
    build_animgraph2_mod.py \
    build_audio_perf_mod.py \
    build_hud_3d_strip_mod.py \
    build_material_perf_mod.py \
    build_model_perf_mod.py \
    build_panorama_hud_mod.py \
    build_particle_perf_mod.py \
    build_postprocess_mod.py \
    build_vram_texture_mod.py \
    deadlock_diag.py \
    kv3_util.py \
    merge_perf_vpk.py \
    optimize_grimoire_vpks.py \
    uninstall_mods.py \
    vpk_util.py \
    vtex_opt.py \
    deadlock-diag-wrap.sh \
    deadlock-gamemode.sh \
    apply-round6-heroic-system.sh \
    apply-frontier-linux-tuning.sh \
    apply-arch-system-cleanup.sh \
    rebuild-and-install.sh \
    uninstall.sh \
    LICENSE; do
    cp -a "$REPO_DIR/$fn" "$APP_SHARE/$fn"
done

mkdir -p "$APP_SHARE/heroic_builds/scx_source2" "$APP_SHARE/heroic_builds/radv_patches"
for fn in Makefile README.md scx_source2.bpf.c scx_source2.c; do
    cp -a "$REPO_DIR/heroic_builds/scx_source2/$fn" "$APP_SHARE/heroic_builds/scx_source2/$fn"
done
for fn in README.md build-radv-heroic.sh radv-deadlock-descriptor-opt.patch; do
    cp -a "$REPO_DIR/heroic_builds/radv_patches/$fn" "$APP_SHARE/heroic_builds/radv_patches/$fn"
done

# Desktop entry & icon
cp "$PKG_DIR/deadlock-perf-patcher.desktop" "$APPDIR/deadlock-perf-patcher.desktop"
cp "$PKG_DIR/deadlock-perf-patcher.svg" "$APPDIR/deadlock-perf-patcher.svg"
ln -sf deadlock-perf-patcher.svg "$APPDIR/.DirIcon"

# Entrypoint wrapper
cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export APPDIR="$HERE"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1
export DEADLOCK_PERF_DATA_DIR="${DEADLOCK_PERF_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/deadlock-perf-mods}"
export DEADLOCK_LIBLZ4="$HERE/usr/lib/liblz4.so.1"
exec "$HERE/usr/python/bin/python3" "$HERE/usr/share/deadlock-perf-mods/patcher_gui.py" "$@"
EOF
chmod 0755 "$APPDIR/AppRun"
ln -sf ../AppRun "$APPDIR/usr/bin/deadlock-perf-patcher"

echo "==> Packing SquashFS + Type-2 AppImage runtime..."
SQUASH="$BUILD_DIR/app.squashfs"
rm -f "$SQUASH" "$OUT_APPIMAGE"
mksquashfs "$APPDIR" "$SQUASH" -comp zstd -Xcompression-level 15 -root-owned -noappend -b 1M -no-progress >/dev/null
cat "$RUNTIME_BIN" "$SQUASH" > "$OUT_APPIMAGE"
chmod 0755 "$OUT_APPIMAGE"

(cd "$OUT_DIR" && sha256sum "$(basename "$OUT_APPIMAGE")" > "${OUT_APPIMAGE}.sha256")

echo "==> Built AppImage:"
ls -lh "$OUT_APPIMAGE"
cat "${OUT_APPIMAGE}.sha256"
