#!/usr/bin/env python3
"""
Mathematically verified Source 2 `.vtex_c` binary optimizers:
  1. `trim_vtex_mips_lossless`:
     Losslessly strips top mip level(s) (e.g. 4096 -> 2048 or 1024) from uncompressed
     mipmapped BC7/BC5/BC4/DXT1/DXT5/BGRA8888 textures by truncating the tail
     (Source 2 stores mips smallest-to-largest) and updating header (w, h, mips).
     Verifies exact byte length BEFORE and AFTER; skips any texture that does not
     match 100% (cubemaps, 3D volumes, LZ4 compressed mips, sprite sheets, NP2).
  2. `resize_panorama_bgra_vtex`:
     Downscales oversized single-mip uncompressed BGRA8888 Panorama UI textures
     (e.g. 4500x4500 brawl sigils, 4096x2312 hero backgrounds) to 1080p-appropriate
     dimensions using Lanczos resampling via ImageMagick (`bgra:-`), preserving
     exact BGRA channel order and alpha.
"""

import struct
import subprocess
from typing import Optional, Tuple

from vpk_util import build_vrf, parse_vrf

# Source 2 VTexFormat -> (block_dim, bytes_per_block)
VTEX_BLOCK_INFO = {
    1: (4, 8),    # DXT1 / BC1
    2: (4, 16),   # DXT5 / BC3
    4: (1, 4),    # RGBA8888
    20: (4, 16),  # BC7
    21: (4, 16),  # ATI2N / BC5
    27: (4, 8),   # ATI1N / BC4
    28: (1, 4),   # BGRA8888
}


def mip_byte_size(fmt: int, w: int, h: int) -> int:
    bdim, bbytes = VTEX_BLOCK_INFO[fmt]
    if bdim == 1:
        return w * h * bbytes
    bw = max(1, (w + bdim - 1) // bdim)
    bh = max(1, (h + bdim - 1) // bdim)
    return bw * bh * bbytes


def expected_mip_chain_bytes(fmt: int, w: int, h: int, mips: int) -> int:
    total = 0
    cw, ch = w, h
    for _ in range(mips):
        total += mip_byte_size(fmt, cw, ch)
        cw = max(1, cw >> 1)
        ch = max(1, ch >> 1)
    return total


def parse_vtex_meta(data_block: bytes) -> Tuple[int, int, int, int, int, int, int, int, int, list]:
    if len(data_block) < 40:
        raise ValueError(f"Truncated VTEX DATA block: {len(data_block)} < 40 bytes")
    tver, tflags = struct.unpack_from("<HH", data_block, 0)
    w, h, depth, fmt, mips = struct.unpack_from("<HHHBB", data_block, 20)
    np2w, np2h = struct.unpack_from("<HH", data_block, 28)
    extra_off, extra_cnt = struct.unpack_from("<II", data_block, 32)
    extra_types = []
    if extra_cnt > 0:
        ep = 32 + extra_off
        if ep < 40 or ep + extra_cnt * 12 > len(data_block):
            raise ValueError(
                f"VTEX extra data table out of bounds: ep={ep}, extra_cnt={extra_cnt}, len={len(data_block)}"
            )
        for i in range(extra_cnt):
            et = struct.unpack_from("<I", data_block, ep + i * 12)[0]
            extra_types.append(et)
    return tver, tflags, w, h, depth, fmt, mips, np2w, np2h, extra_types


def trim_vtex_mips_lossless(
    raw: bytes,
    max_dim: int = 2048,
    allow_metadata: bool = True,
    allow_sheet: bool = False,
    min_short_dim: int = 0,
) -> Optional[Tuple[bytes, str]]:
    """
    Drop top mip level(s) until max(w, h) <= max_dim (without shrinking the short
    axis below min_short_dim when min_short_dim > 0, and maintaining BCn 4x4 block
    alignment). Returns (new_bytes, summary_str) or None if skipped/already <= max_dim.
    When allow_metadata=False, skips VTEX_EXTRA_DATA_METADATA (extra_type == 3).
    When allow_sheet=True, permits VTEX_EXTRA_DATA_SHEET (extra_type == 2) only if
    its SHEET block header explicitly reports version 8 (normalized [0, 1] UVs).
    """
    hver, ver, _, blocks, tail = parse_vrf(raw)
    if not tail:
        return None

    data_idx = None
    for i, (bt, _) in enumerate(blocks):
        if bt == b"DATA":
            data_idx = i
            break
    if data_idx is None:
        return None

    data_block = blocks[data_idx][1]
    tver, tflags, w, h, depth, fmt, mips, np2w, np2h, extra_types = parse_vtex_meta(data_block)

    # Strict safety guards
    if tver != 1 or depth != 1 or fmt not in VTEX_BLOCK_INFO:
        return None
    if (tflags & 0x70) != 0:  # skip cubemap (0x10), volume (0x20), and texture array (0x40)
        return None
    if np2w != 0 or np2h != 0:  # skip non-pow2 padded textures
        return None

    # Explicit extra_types allowlist: FALLBACK_BITS (1), optional METADATA (3), optional SHEET v8 (2)
    allowed_extras = {1}
    if allow_metadata:
        allowed_extras.add(3)
    if allow_sheet:
        allowed_extras.add(2)
    if any(et not in allowed_extras for et in extra_types):
        return None

    if allow_sheet and 2 in extra_types:
        extra_off, extra_cnt = struct.unpack_from("<II", data_block, 32)
        ep = 32 + extra_off
        found_sheet = False
        for i in range(extra_cnt):
            et, eoff, esize = struct.unpack_from("<III", data_block, ep + i * 12)
            if et == 2:
                found_sheet = True
                abs_off = ep + i * 12 + 4 + eoff
                if esize < 4 or abs_off < 0 or abs_off + 4 > len(data_block):
                    return None
                if struct.unpack_from("<I", data_block, abs_off)[0] != 8:
                    return None
        if not found_sheet:
            return None

    if max(w, h) <= max_dim or mips < 2:
        return None

    # Exact byte-length verification BEFORE touching anything
    orig_expected = expected_mip_chain_bytes(fmt, w, h, mips)
    if orig_expected != len(tail):
        return None

    # Drop top mip(s) from the end (Source 2 stores mips smallest-to-largest)
    bdim, _ = VTEX_BLOCK_INFO[fmt]
    new_w, new_h, new_mips = w, h, mips
    bytes_to_drop = 0
    while max(new_w, new_h) > max_dim and new_mips > 1:
        # Only halve evenly divisible dimensions (all standard 4K/2K textures are power-of-two)
        if (new_w & 1) != 0 or (new_h & 1) != 0:
            break
        next_w, next_h = new_w >> 1, new_h >> 1
        if min_short_dim > 0 and min(next_w, next_h) < min_short_dim:
            break
        if bdim == 4 and (next_w < 4 or next_h < 4 or (next_w & 3) != 0 or (next_h & 3) != 0):
            break
        bytes_to_drop += mip_byte_size(fmt, new_w, new_h)
        new_w, new_h = next_w, next_h
        new_mips -= 1

    if bytes_to_drop == 0:
        return None

    new_tail = tail[:-bytes_to_drop]
    if expected_mip_chain_bytes(fmt, new_w, new_h, new_mips) != len(new_tail):
        return None

    new_data = bytearray(data_block)
    struct.pack_into("<HHHBB", new_data, 20, new_w, new_h, depth, fmt, new_mips)

    new_blocks = list(blocks)
    new_blocks[data_idx] = (b"DATA", bytes(new_data))
    rebuilt = build_vrf(hver, ver, new_blocks, new_tail)

    # Round-trip header verification
    _, _, rfsize, rblocks, rtail = parse_vrf(rebuilt)
    assert len(rtail) == len(new_tail)
    assert expected_mip_chain_bytes(fmt, new_w, new_h, new_mips) == len(rtail)

    return rebuilt, f"{w}x{h}(m{mips})->{new_w}x{new_h}(m{new_mips}) fmt={fmt}"


def resize_panorama_bgra_vtex(
    raw: bytes,
    max_square_dim: int = 1024,
    max_wide_w: int = 1600,
    max_wide_h: int = 904,
) -> Optional[Tuple[bytes, str]]:
    """
    Downscale oversized single-mip BGRA8888 Panorama UI textures while preserving
    exact aspect ratio, alpha channel, and BGRA8888 format.
    """
    hver, ver, _, blocks, tail = parse_vrf(raw)
    if not tail:
        return None

    data_idx = None
    for i, (bt, _) in enumerate(blocks):
        if bt == b"DATA":
            data_idx = i
            break
    if data_idx is None:
        return None

    data_block = blocks[data_idx][1]
    tver, tflags, w, h, depth, fmt, mips, np2w, np2h, extra_types = parse_vtex_meta(data_block)

    # Strict guards: single-mip uncompressed BGRA8888 only, no sprite sheets / NP2 / cubemaps / arrays
    if tver != 1 or depth != 1 or fmt != 28 or mips != 1:
        return None
    if (tflags & 0x70) != 0 or np2w != 0 or np2h != 0:
        return None
    if any(et not in (1,) for et in extra_types):
        return None
    if len(tail) != w * h * 4:
        return None

    # Pick target ceiling preserving aspect ratio
    aspect = w / float(h)
    if 0.85 <= aspect <= 1.2:
        cap_w, cap_h = max_square_dim, max_square_dim
    else:
        cap_w, cap_h = max_wide_w, max_wide_h

    if w <= cap_w and h <= cap_h:
        return None

    scale = min(cap_w / float(w), cap_h / float(h))
    # Round down to even so resized dimensions never exceed odd cap_w/cap_h
    new_w = max(4, min(cap_w, int(round(w * scale))) & ~1)
    new_h = max(4, min(cap_h, int(round(h * scale))) & ~1)

    if new_w >= w and new_h >= h:
        return None

    cmd = [
        "magick",
        "-size", f"{w}x{h}",
        "-depth", "8",
        "bgra:-",
        "-filter", "Lanczos",
        "-resize", f"{new_w}x{new_h}!",
        "-depth", "8",
        "bgra:-",
    ]
    new_tail = subprocess.check_output(cmd, input=tail)
    if len(new_tail) != new_w * new_h * 4:
        raise RuntimeError(f"Unexpected resized BGRA size {len(new_tail)} != {new_w*new_h*4}")

    new_data = bytearray(data_block)
    struct.pack_into("<HHHBB", new_data, 20, new_w, new_h, depth, fmt, mips)

    new_blocks = list(blocks)
    new_blocks[data_idx] = (b"DATA", bytes(new_data))
    rebuilt = build_vrf(hver, ver, new_blocks, new_tail)

    _, _, _, _, rtail = parse_vrf(rebuilt)
    assert len(rtail) == new_w * new_h * 4

    return rebuilt, f"{w}x{h}->{new_w}x{new_h} BGRA8888"
