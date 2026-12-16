#!/usr/bin/env bash
# Build Deadlock-Specialized Mesa RADV (Clang ThinLTO + -march=native + Warm-Cache PGO)
# Applies radv-deadlock-descriptor-opt.patch (MIT) on top of upstream Mesa 26.3.1.
#
# Usage:
#   ./build-radv-heroic.sh [--mesa-version 26.3.1] [--march native] [--no-pgo]
#
# Output:
#   ../radv_heroic/libvulkan_radeon.so
#   ../radv_heroic/radeon_icd.deadlock.json
#
# To use with Deadlock:
#   VK_DRIVER_FILES=/path/to/radv_heroic/radeon_icd.deadlock.json

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PATCH_FILE="$SCRIPT_DIR/radv-deadlock-descriptor-opt.patch"

MESA_VER="26.3.1"
MARCH="native"
USE_PGO=1
TRAIN_CMD=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mesa-version) MESA_VER="$2"; shift 2 ;;
        --march)        MARCH="$2"; shift 2 ;;
        --no-pgo)       USE_PGO=0; shift ;;
        --train-cmd)    TRAIN_CMD="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,14p' "$0"
            exit 0
            ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

for tool in clang clang++ lld meson ninja llvm-profdata python3 curl tar patch; do
    command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done

SRC_DIR="$ROOT/mesa-${MESA_VER}"
TARBALL="$ROOT/mesa-${MESA_VER}.tar.xz"
OUT_DIR="$ROOT/radv_heroic"

mkdir -p "$ROOT" "$OUT_DIR"

if [[ ! -d "$SRC_DIR" ]]; then
    if [[ ! -f "$TARBALL" ]]; then
        echo "==> Downloading Mesa ${MESA_VER}..."
        curl -fL "https://archive.mesa3d.org/mesa-${MESA_VER}.tar.xz" -o "$TARBALL"
    fi
    echo "==> Extracting Mesa ${MESA_VER}..."
    tar -xf "$TARBALL" -C "$ROOT"
    echo "==> Applying $PATCH_FILE..."
    patch -d "$SRC_DIR" -p1 --forward < "$PATCH_FILE"
else
    if patch -d "$SRC_DIR" -p1 --dry-run -R -s < "$PATCH_FILE" >/dev/null 2>&1; then
        echo "==> Patch already applied in $SRC_DIR"
    else
        echo "==> Applying $PATCH_FILE..."
        patch -d "$SRC_DIR" -p1 --forward < "$PATCH_FILE"
    fi
fi

# Clean Python venv for Meson build deps (avoids pyenv shim issues)
VENV="$ROOT/.mesa-venv"
if [[ ! -x "$VENV/bin/python3" ]]; then
    python3 -m venv --system-site-packages "$VENV"
    "$VENV/bin/pip" install --quiet mako pyyaml packaging
fi
export PATH="$VENV/bin:/usr/local/bin:/usr/bin:/bin"
export CC=clang
export CXX=clang++

BASE_CFLAGS="-O3 -march=${MARCH} -fcf-protection=none -fno-plt"
BASE_LDFLAGS="-fuse-ld=lld -Wl,--gc-sections"
MESON_COMMON=(
    -Dplatforms=wayland,x11
    -Dgallium-drivers=
    -Dvulkan-drivers=amd
    -Dvulkan-layers=
    -Dglx=disabled
    -Degl=disabled
    -Dgles1=disabled
    -Dgles2=disabled
    -Dopengl=false
    -Dllvm=disabled
    -Dvalgrind=disabled
    -Dlibunwind=disabled
    -Dbuildtype=release
    -Db_ndebug=true
    -Db_lto=true
    -Db_lto_mode=thin
)

PROFDATA="$ROOT/deadlock_radv_warm.profdata"

if [[ "$USE_PGO" == "1" && ! -f "$PROFDATA" ]]; then
    echo "==> Stage 1: Building PGO-instrumented RADV..."
    PGO_GEN="$ROOT/build_pgo_gen"
    PGO_RAW="$ROOT/pgo_raw"
    mkdir -p "$PGO_RAW"
    rm -rf "$PGO_GEN" "$PGO_RAW"/*.profraw

    meson setup "$PGO_GEN" "$SRC_DIR" "${MESON_COMMON[@]}" \
        -Dc_args="${BASE_CFLAGS} -fprofile-generate=${PGO_RAW}" \
        -Dcpp_args="${BASE_CFLAGS} -fprofile-generate=${PGO_RAW}" \
        -Dc_link_args="${BASE_LDFLAGS} -fprofile-generate=${PGO_RAW}" \
        -Dcpp_link_args="${BASE_LDFLAGS} -fprofile-generate=${PGO_RAW}"
    ninja -C "$PGO_GEN" src/amd/vulkan/libvulkan_radeon.so

    STAGE1_ICD="$ROOT/stage1_icd.json"
    cat > "$STAGE1_ICD" <<EOF
{
    "ICD": {
        "api_version": "1.4.305",
        "library_path": "${PGO_GEN}/src/amd/vulkan/libvulkan_radeon.so"
    },
    "file_format_version": "1.0.1"
}
EOF

    if [[ -n "$TRAIN_CMD" ]]; then
        echo "==> Running warm-cache PGO training command..."
        LLVM_PROFILE_FILE="${PGO_RAW}/radv_%p_%m.profraw" VK_DRIVER_FILES="$STAGE1_ICD" bash -lc "$TRAIN_CMD"
        llvm-profdata merge -output="$PROFDATA" "$PGO_RAW"/*.profraw
    else
        cat <<EOF

==> Stage 1 instrumented RADV built!
To collect warm-cache PGO profiles (recommended: launch Deadlock, play 1-2 min in Explore NYC / replay):
  LLVM_PROFILE_FILE="${PGO_RAW}/radv_%p_%m.profraw" VK_DRIVER_FILES="${STAGE1_ICD}" <launch command>
Then merge and re-run this script:
  llvm-profdata merge -output="${PROFDATA}" "${PGO_RAW}"/*.profraw
  $0 --march "${MARCH}"

Or re-run with --no-pgo to build ThinLTO + -march=${MARCH} immediately without PGO.
EOF
        exit 0
    fi
fi

echo "==> Stage 2: Building optimized RADV (ThinLTO + -march=${MARCH}$([[ "$USE_PGO" == "1" ]] && echo " + Warm-PGO"))..."
PGO_USE="$ROOT/build_pgo_use"
rm -rf "$PGO_USE"

EXTRA_PGO=""
if [[ "$USE_PGO" == "1" && -f "$PROFDATA" ]]; then
    EXTRA_PGO=" -fprofile-use=${PROFDATA} -Wno-profile-instr-unprofiled -Wno-profile-instr-out-of-date"
fi

meson setup "$PGO_USE" "$SRC_DIR" "${MESON_COMMON[@]}" \
    -Dc_args="${BASE_CFLAGS}${EXTRA_PGO}" \
    -Dcpp_args="${BASE_CFLAGS}${EXTRA_PGO}" \
    -Dc_link_args="${BASE_LDFLAGS}${EXTRA_PGO}" \
    -Dcpp_link_args="${BASE_LDFLAGS}${EXTRA_PGO}"
ninja -C "$PGO_USE" src/amd/vulkan/libvulkan_radeon.so

cp -f "$PGO_USE/src/amd/vulkan/libvulkan_radeon.so" "$OUT_DIR/libvulkan_radeon.so"
cat > "$OUT_DIR/radeon_icd.deadlock.json" <<EOF
{
    "ICD": {
        "api_version": "1.4.305",
        "library_path": "${OUT_DIR}/libvulkan_radeon.so"
    },
    "file_format_version": "1.0.1"
}
EOF

echo "==> Done! Installed to: $OUT_DIR/libvulkan_radeon.so"
echo "==> ICD manifest:       $OUT_DIR/radeon_icd.deadlock.json"
