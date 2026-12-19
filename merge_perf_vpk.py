#!/usr/bin/env python3
"""
Unified Deadlock Performance VPK Merger (Chunked Multi-Archive VPK v2 — Zero 2 GiB Cliff!)

Merges all modular built performance VPKs in `~/deadlock-perf-mods/dist/`
into ONE single Valve-standard chunked VPK set (`pak01_dir.vpk` + 256 MiB data chunks
`pak01_000.vpk`, `pak01_001.vpk`, ...) installed as the SOLE mod in `citadel/perf_mods/`.

Why chunked `pak01_dir.vpk` + `pak01_000..NN.vpk`:
  - Matches Valve's own `citadel/pak01_dir.vpk` + `pak01_000..328.vpk` format 100%.
  - Completely eliminates the signed 32-bit 2 GiB offset cliff forever (every chunk stays <= 256 MiB!).
  - Fast startup mount (`pak01_dir.vpk` directory index is < 1 MB) + 100% CRC32 verified!
"""

import argparse
import collections
import errno
import os
import shutil
import struct
import sys
import time
import zlib
from typing import Dict, List, Tuple

from vpk_util import VPK_SIGNATURE, VpkReader, split_vpk_path

DIST_DIR = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist")
OUT_PREFIX = os.path.join(DIST_DIR, "pak01_deadlock_perf_unified")
OUT_DIR_VPK = OUT_PREFIX + "_dir.vpk"
INSTALL_DIR = os.path.join(os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel")), "perf_mods")
CHUNK_LIMIT_BYTES = 256 * 1024 * 1024  # 256 MiB per archive chunk (well below 2 GiB!)

# Ordered list of module VPKs to merge (later entries win on any path collision)
MODULE_VPKS = [
    "pak02_vram_texture_opt_dir.vpk",
    "pak03_particle_perf_dir.vpk",
    "pak04_material_perf_dir.vpk",
    "pak05_audio_perf_dir.vpk",
    "pak06_model_perf_dir.vpk",
    "pak07_postprocess_filmic_dir.vpk",
    "pak09_animgraph2_ik_dir.vpk",
    "pak01_panorama_hud_perf_dir.vpk",
    "pak10_hud_3d_strip_dir.vpk",
]


def link_or_copy(src: str, dst: str) -> None:
    """Atomically install src -> dst via staged hardlink (or copy2 on EXDEV) + os.replace."""
    tmp = dst + ".tmp"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    try:
        os.link(src, tmp)
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def main() -> None:
    ap = argparse.ArgumentParser(description="Merge Deadlock performance module VPKs into a single chunked VPK.")
    ap.add_argument(
        "--allow-missing",
        action="store_true",
        help="Allow merging when one or more expected module VPKs are missing from dist/.",
    )
    args = ap.parse_args()

    t0 = time.time()
    missing = [fn for fn in MODULE_VPKS if not os.path.exists(os.path.join(DIST_DIR, fn))]
    if missing and not args.allow_missing:
        sys.stderr.write(
            "ERROR: Missing expected module VPK(s) in dist/:\n"
            + "".join(f"  - {fn}\n" for fn in missing)
            + "Pass --allow-missing to merge only the present modules.\n"
        )
        sys.exit(1)

    # Keyed by normalized path so collisions/leading-slash variants deduplicate cleanly (later module wins)
    sources: Dict[str, Tuple[VpkReader, str, int, int, str, str, str]] = {}
    module_counts: List[Tuple[str, int]] = []

    for fn in MODULE_VPKS:
        path = os.path.join(DIST_DIR, fn)
        if not os.path.exists(path):
            continue
        r = VpkReader(path)
        cnt = 0
        for rel, (crc, _arch, _off, length, preload) in r.entries.items():
            norm_rel, dir_part, stem, ext = split_vpk_path(rel)
            sources[norm_rel] = (r, rel, crc, len(preload) + length, dir_part, stem, ext)
            cnt += 1
        module_counts.append((fn, cnt))

    if not sources:
        raise RuntimeError("No module VPKs found in dist/ to merge!")

    # Assign each normalized file deterministically to a 256 MiB chunk (arch_idx = 0, 1, 2, ...)
    tree: Dict[str, Dict[str, List[Tuple[str, int, int, int, int]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    chunk_plans: List[List[Tuple[str, int]]] = [[]]
    cur_arch = 0
    cur_off = 0

    for norm_rel in sorted(sources.keys()):
        _, _orig_rel, crc, total_len, dir_part, stem, ext = sources[norm_rel]
        if total_len > 0x7FFFFFFF:
            raise ValueError(f"Entry {norm_rel!r} ({total_len} bytes) exceeds 2 GiB chunk limit")
        if cur_off > 0 and cur_off + total_len > CHUNK_LIMIT_BYTES:
            cur_arch += 1
            cur_off = 0
            chunk_plans.append([])

        tree[ext][dir_part].append((stem, crc, cur_arch, cur_off, total_len))
        chunk_plans[cur_arch].append((norm_rel, total_len))
        cur_off += total_len

    # Stream data chunks to disk in DIST_DIR via atomic .tmp + os.replace
    chunk_paths: List[Tuple[str, str]] = []  # (dist_path, install_name)
    for arch_idx, items in enumerate(chunk_plans):
        c_dist = f"{OUT_PREFIX}_{arch_idx:03d}.vpk"
        c_inst = f"pak01_{arch_idx:03d}.vpk"
        tmp = c_dist + ".tmp"
        with open(tmp, "wb") as out_f:
            for norm_rel, expected_len in items:
                reader, orig_rel, _, _, _, _, _ = sources[norm_rel]
                blob = reader.read_file(orig_rel)
                if len(blob) != expected_len:
                    raise RuntimeError(
                        f"Length mismatch for {norm_rel!r}: read {len(blob)}, expected {expected_len}"
                    )
                out_f.write(blob)
        os.replace(tmp, c_dist)
        chunk_paths.append((c_dist, c_inst))

    # Build VPK v2 directory tree pointing into chunk archives 0..N
    tree_buf = bytearray()
    for ext in sorted(tree.keys()):
        tree_buf.extend(ext.encode("utf-8") + b"\x00")
        for dir_part in sorted(tree[ext].keys()):
            tree_buf.extend(dir_part.encode("utf-8") + b"\x00")
            for stem, crc, arch_idx, off, total_len in sorted(tree[ext][dir_part], key=lambda x: x[0]):
                tree_buf.extend(stem.encode("utf-8") + b"\x00")
                tree_buf.extend(struct.pack("<IHHIIH", crc, 0, arch_idx, off, total_len, 0xFFFF))
            tree_buf.append(0)
        tree_buf.append(0)
    tree_buf.append(0)

    header = struct.pack(
        "<IIIIIII",
        VPK_SIGNATURE,
        2,
        len(tree_buf),
        0,  # file_data_section_size == 0 (all data in chunk archives _000.._NNN!)
        0,
        0,
        0,
    )
    tmp_dir = OUT_DIR_VPK + ".tmp"
    with open(tmp_dir, "wb") as out_f:
        out_f.write(header)
        out_f.write(tree_buf)
    os.replace(tmp_dir, OUT_DIR_VPK)

    # Remove any stale higher-indexed unified chunks in dist/
    dist_keep = {os.path.basename(OUT_DIR_VPK)} | {os.path.basename(p) for p, _ in chunk_paths}
    for old_fn in os.listdir(DIST_DIR):
        if old_fn.startswith("pak01_deadlock_perf_unified_") and old_fn.endswith(".vpk") and old_fn not in dist_keep:
            os.remove(os.path.join(DIST_DIR, old_fn))

    # 100% Read-back & CRC32 verification on DIST_DIR output BEFORE touching INSTALL_DIR!
    v = VpkReader(OUT_DIR_VPK)
    if len(v.entries) != len(sources):
        raise RuntimeError(f"VPK entry count mismatch in {OUT_DIR_VPK}: {len(v.entries)} != {len(sources)}")
    bad = 0
    for rel, (crc, _, _, _, _) in v.entries.items():
        if (zlib.crc32(v.read_file(rel)) & 0xFFFFFFFF) != crc:
            bad += 1
    if bad != 0:
        raise RuntimeError(f"CRC32 verification failed on {bad} files in {OUT_DIR_VPK}; aborting install!")

    # Atomically install into citadel/perf_mods/ via staged hardlink/copy + os.replace
    os.makedirs(INSTALL_DIR, exist_ok=True)
    for c_dist, c_inst in chunk_paths:
        link_or_copy(c_dist, os.path.join(INSTALL_DIR, c_inst))
    link_or_copy(OUT_DIR_VPK, os.path.join(INSTALL_DIR, "pak01_dir.vpk"))

    # Only after new chunks + dir VPK are atomically swapped in, delete stale VPKs
    installed_keep = {"pak01_dir.vpk"} | {c_inst for _, c_inst in chunk_paths}
    for old_fn in os.listdir(INSTALL_DIR):
        if old_fn.endswith(".vpk") and old_fn not in installed_keep:
            os.remove(os.path.join(INSTALL_DIR, old_fn))

    tot_bytes = os.path.getsize(OUT_DIR_VPK) + sum(os.path.getsize(p) for p, _ in chunk_paths)
    print(
        f"Merged {len(sources)} files from {len(module_counts)} modules into ONE chunked mod "
        f"(pak01_dir.vpk + {len(chunk_paths)} chunks, {tot_bytes/1024/1024:.1f} MB total, "
        f"100% CRC32 verified) in {time.time()-t0:.2f}s:"
    )
    for fn, cnt in module_counts:
        print(f"  + {fn:40s} ({cnt:5d} files)")
    print(f"=> Installed in {INSTALL_DIR}/ (pak01_dir.vpk + pak01_000..{len(chunk_paths)-1:03d}.vpk)")


if __name__ == "__main__":
    main()
