#!/usr/bin/env python3
"""
Shared Source 2 VPK v2 & ValveResourceFormat (VRF) binary helpers.
Zero external dependencies (Python 3 stdlib only).
"""

import collections
import os
import re
import struct
import zlib
from typing import Dict, Iterator, List, Tuple

VPK_SIGNATURE = 0x55AA1234


def split_vpk_path(rel_path: str) -> Tuple[str, str, str, str]:
    """
    Normalize and split a relative VPK path into (norm_path, dir_part, stem, ext).
    Rejects empty paths and trailing slashes, and ensures neither stem nor ext is
    empty (which would prematurely terminate the NUL-delimited VPK directory tree).
    """
    if not isinstance(rel_path, str):
        raise ValueError(f"Invalid VPK path type: {type(rel_path)!r}")
    clean = rel_path.replace("\\", "/")
    if not clean or clean.endswith("/"):
        raise ValueError(f"Invalid VPK path (empty or trailing slash): {rel_path!r}")
    clean = re.sub(r"/+", "/", clean).lstrip("/")
    if not clean or clean.endswith("/"):
        raise ValueError(f"Invalid VPK path (empty after normalization): {rel_path!r}")

    if "/" in clean:
        dir_part, fname = clean.rsplit("/", 1)
    else:
        dir_part, fname = " ", clean

    if not fname:
        raise ValueError(f"Invalid VPK path (empty filename): {rel_path!r}")

    if "." in fname:
        stem, ext = fname.rsplit(".", 1)
        if stem == "" or ext == "":
            # Leading-only dot (e.g. ".gitignore") or trailing dot (e.g. "foo."):
            # store as extensionless (" ") so neither stem nor ext is empty "".
            stem, ext = fname, " "
    else:
        stem, ext = fname, " "

    if not stem or not ext:
        raise ValueError(f"Invalid VPK path components for {rel_path!r}: stem={stem!r}, ext={ext!r}")

    norm_path = fname if dir_part == " " else f"{dir_part}/{fname}"
    return norm_path, dir_part, stem, ext


class VpkReader:
    """Read-only Source 2 VPK v1/v2 reader."""

    def __init__(self, dir_vpk_path: str):
        self.dir_vpk_path = dir_vpk_path
        self.base_prefix = dir_vpk_path[:-8] if dir_vpk_path.endswith("_dir.vpk") else dir_vpk_path[:-4]
        self.entries: Dict[str, Tuple[int, int, int, int, bytes]] = {}
        self.hdr_end = 0
        self._load_tree()

    def _load_tree(self) -> None:
        with open(self.dir_vpk_path, "rb") as f:
            sig, ver, tree_size = struct.unpack("<III", f.read(12))
            if sig != VPK_SIGNATURE:
                raise ValueError(f"Not a valid VPK: {self.dir_vpk_path}")
            if ver == 2:
                f.read(16)
                self.hdr_end = 28 + tree_size
            elif ver == 1:
                self.hdr_end = 12 + tree_size
            else:
                raise ValueError(f"Unsupported VPK version {ver}")

            tree_data = f.read(tree_size)
            if len(tree_data) != tree_size:
                raise EOFError(f"Truncated VPK directory tree in {self.dir_vpk_path}: got {len(tree_data)}, expected {tree_size}")

        pos = 0
        n = len(tree_data)

        def read_str() -> str:
            nonlocal pos
            z = tree_data.index(0, pos)
            s = tree_data[pos:z].decode("utf-8", errors="replace")
            pos = z + 1
            return s

        while pos < n:
            ext = read_str()
            if not ext:
                break
            while True:
                path = read_str()
                if not path:
                    break
                while True:
                    name = read_str()
                    if not name:
                        break
                    crc, preload_len, arch_idx, offset, length, term = struct.unpack_from("<IHHIIH", tree_data, pos)
                    pos += 18
                    if term != 0xFFFF:
                        raise ValueError(f"Bad VPK entry terminator {hex(term)}")
                    preload = tree_data[pos:pos + preload_len] if preload_len else b""
                    pos += preload_len
                    fname = name if ext == " " else f"{name}.{ext}"
                    full = fname if path == " " else f"{path}/{fname}"
                    self.entries[full] = (crc, arch_idx, offset, length, preload)

    def read_file(self, rel_path: str) -> bytes:
        crc, arch_idx, offset, length, preload = self.entries[rel_path]
        if length == 0:
            return preload
        if arch_idx == 0x7FFF:
            with open(self.dir_vpk_path, "rb") as f:
                f.seek(self.hdr_end + offset)
                data = f.read(length)
        else:
            arch_path = f"{self.base_prefix}_{arch_idx:03d}.vpk"
            with open(arch_path, "rb") as f:
                f.seek(offset)
                data = f.read(length)
        if len(data) != length:
            raise EOFError(
                f"Short read for VPK entry {rel_path!r} (arch={arch_idx}, offset={offset}): "
                f"got {len(data)} bytes, expected {length}"
            )
        return preload + data

    def file_size(self, rel_path: str) -> int:
        _, _, _, length, preload = self.entries[rel_path]
        return len(preload) + length


def write_vpk_v2(vpk_path: str, files: Dict[str, bytes], allow_over_2gib: bool = False) -> None:
    """
    Write a self-contained single-file Source 2 VPK v2 archive (*_dir.vpk).
    Matches the exact layout used by working Deadlock addon VPKs
    (arch_idx=0x7FFF, file_data_section_size=len(payload), md5/sig sections=0).
    """
    # Normalize and deduplicate paths before building the VPK directory tree
    normalized: Dict[str, Tuple[str, str, str, bytes]] = {}
    for rel_path, content in files.items():
        norm_path, dir_part, stem, ext = split_vpk_path(rel_path)
        normalized[norm_path] = (dir_part, stem, ext, content)

    total_payload = sum(len(v[3]) for v in normalized.values())
    if total_payload > 0xFFFFFFFF:
        raise ValueError(
            f"Single-file VPK payload size ({total_payload} bytes) exceeds 4 GiB uint32 limit; "
            f"use write_vpk_v2_chunked() instead."
        )
    if total_payload > 0x7FFFFFFF and not allow_over_2gib:
        raise ValueError(
            f"Single-file VPK payload size ({total_payload} bytes) exceeds 2 GiB signed 32-bit "
            f"offset limit; use write_vpk_v2_chunked() instead (or pass allow_over_2gib=True)."
        )

    os.makedirs(os.path.dirname(os.path.abspath(vpk_path)), exist_ok=True)

    # Group by ext -> dir -> name (sorted deterministically)
    tree: Dict[str, Dict[str, List[Tuple[str, bytes]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for norm_path in sorted(normalized.keys()):
        dir_part, stem, ext, content = normalized[norm_path]
        tree[ext][dir_part].append((stem, content))

    tree_buf = bytearray()
    payload_buf = bytearray()

    for ext in sorted(tree.keys()):
        tree_buf.extend(ext.encode("utf-8") + b"\x00")
        for dir_part in sorted(tree[ext].keys()):
            tree_buf.extend(dir_part.encode("utf-8") + b"\x00")
            for stem, content in sorted(tree[ext][dir_part], key=lambda x: x[0]):
                crc = zlib.crc32(content) & 0xFFFFFFFF
                offset = len(payload_buf)
                length = len(content)
                payload_buf.extend(content)
                tree_buf.extend(stem.encode("utf-8") + b"\x00")
                tree_buf.extend(struct.pack("<IHHIIH", crc, 0, 0x7FFF, offset, length, 0xFFFF))
            tree_buf.append(0)
        tree_buf.append(0)
    tree_buf.append(0)

    header = struct.pack(
        "<IIIIIII",
        VPK_SIGNATURE,
        2,                  # version 2
        len(tree_buf),      # tree_size
        len(payload_buf),   # file_data_section_size
        0,                  # archive_md5_section_size
        0,                  # other_md5_section_size
        0,                  # signature_section_size
    )

    tmp_path = vpk_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(header)
        f.write(tree_buf)
        f.write(payload_buf)
    os.replace(tmp_path, vpk_path)


def write_vpk_v2_chunked(
    dir_vpk_path: str,
    files: Dict[str, bytes],
    max_chunk_bytes: int = 256 * 1024 * 1024,
) -> List[str]:
    """
    Write a standard Source 2 multi-archive VPK v2 set (`*_dir.vpk` + `*_000.vpk`,
    `*_001.vpk`, ...) with full path normalization/deduplication. Cleans up stale
    higher-indexed chunks for the same prefix in the target directory and returns
    the list of written chunk filenames (basenames).
    """
    if max_chunk_bytes <= 0 or max_chunk_bytes > 0x7FFFFFFF:
        raise ValueError(f"max_chunk_bytes must be in [1, 0x7FFFFFFF], got {max_chunk_bytes}")

    normalized: Dict[str, Tuple[str, str, str, bytes]] = {}
    for rel_path, content in files.items():
        norm_path, dir_part, stem, ext = split_vpk_path(rel_path)
        if len(content) > 0x7FFFFFFF:
            raise ValueError(f"VPK entry {norm_path!r} ({len(content)} bytes) exceeds 2 GiB single-chunk limit")
        normalized[norm_path] = (dir_part, stem, ext, content)

    abs_dir_vpk = os.path.abspath(dir_vpk_path)
    out_dir = os.path.dirname(abs_dir_vpk)
    os.makedirs(out_dir, exist_ok=True)

    if abs_dir_vpk.endswith("_dir.vpk"):
        base_prefix = abs_dir_vpk[:-8]
    elif abs_dir_vpk.endswith(".vpk"):
        base_prefix = abs_dir_vpk[:-4]
    else:
        base_prefix = abs_dir_vpk

    tree: Dict[str, Dict[str, List[Tuple[str, int, int, int, int]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    chunk_plans: List[List[bytes]] = []
    cur_arch = 0
    cur_off = 0

    for norm_path in sorted(normalized.keys()):
        dir_part, stem, ext, content = normalized[norm_path]
        length = len(content)
        if not chunk_plans:
            chunk_plans.append([])
        elif cur_off > 0 and cur_off + length > max_chunk_bytes:
            cur_arch += 1
            cur_off = 0
            chunk_plans.append([])

        crc = zlib.crc32(content) & 0xFFFFFFFF
        tree[ext][dir_part].append((stem, crc, cur_arch, cur_off, length))
        chunk_plans[cur_arch].append(content)
        cur_off += length

    written_chunks: List[str] = []
    for arch_idx, blobs in enumerate(chunk_plans):
        chunk_path = f"{base_prefix}_{arch_idx:03d}.vpk"
        tmp_chunk = chunk_path + ".tmp"
        with open(tmp_chunk, "wb") as f:
            for blob in blobs:
                f.write(blob)
        os.replace(tmp_chunk, chunk_path)
        written_chunks.append(os.path.basename(chunk_path))

    tree_buf = bytearray()
    for ext in sorted(tree.keys()):
        tree_buf.extend(ext.encode("utf-8") + b"\x00")
        for dir_part in sorted(tree[ext].keys()):
            tree_buf.extend(dir_part.encode("utf-8") + b"\x00")
            for stem, crc, arch_idx, offset, length in sorted(tree[ext][dir_part], key=lambda x: x[0]):
                tree_buf.extend(stem.encode("utf-8") + b"\x00")
                tree_buf.extend(struct.pack("<IHHIIH", crc, 0, arch_idx, offset, length, 0xFFFF))
            tree_buf.append(0)
        tree_buf.append(0)
    tree_buf.append(0)

    header = struct.pack(
        "<IIIIIII",
        VPK_SIGNATURE,
        2,                  # version 2
        len(tree_buf),      # tree_size
        0,                  # file_data_section_size == 0 (all data in chunk archives)
        0,                  # archive_md5_section_size
        0,                  # other_md5_section_size
        0,                  # signature_section_size
    )

    tmp_dir = abs_dir_vpk + ".tmp"
    with open(tmp_dir, "wb") as f:
        f.write(header)
        f.write(tree_buf)
    os.replace(tmp_dir, abs_dir_vpk)

    # Clean up stale higher-indexed chunks for this prefix in the same directory
    prefix_base = os.path.basename(base_prefix)
    chunk_pat = re.compile(rf"^{re.escape(prefix_base)}_(\d+)\.vpk$")
    written_set = set(written_chunks)
    for fn in os.listdir(out_dir):
        m = chunk_pat.match(fn)
        if m and fn not in written_set:
            os.remove(os.path.join(out_dir, fn))

    return written_chunks


def parse_vrf(data: bytes) -> Tuple[int, int, int, List[Tuple[bytes, bytes]], bytes]:
    """
    Parse a Valve Resource Format (_c) file into:
      (header_ver, version, orig_file_size, [(block_type_4b, block_bytes), ...], tail_bytes)
    For non-streaming files (vcss_c, vpcf_c), orig_file_size == len(data) and tail_bytes == b"".
    For streaming files (vtex_c), orig_file_size is header+blocks length and tail_bytes is mip data.
    """
    if len(data) < 16:
        raise ValueError(f"Truncated VRF header: {len(data)} < 16 bytes")
    orig_file_size, header_ver, version, block_off, block_cnt = struct.unpack_from("<IHHII", data, 0)
    if header_ver != 12:
        raise ValueError(f"Unexpected VRF header_version={header_ver}")
    pos = 8 + block_off
    dir_end = pos + block_cnt * 12
    if pos < 16 or dir_end > len(data):
        raise ValueError(
            f"VRF block directory out of bounds: pos={pos}, block_cnt={block_cnt}, len={len(data)}"
        )
    blocks: List[Tuple[bytes, bytes]] = []
    for i in range(block_cnt):
        btype = data[pos:pos + 4]
        rel_off, bsize = struct.unpack_from("<II", data, pos + 4)
        abs_off = pos + 4 + rel_off
        if abs_off < 0 or abs_off + bsize > len(data):
            raise ValueError(
                f"VRF block {i} ({btype!r}) out of bounds: abs_off={abs_off}, size={bsize}, len={len(data)}"
            )
        blocks.append((btype, data[abs_off:abs_off + bsize]))
        pos += 12
    tail = data[orig_file_size:] if orig_file_size < len(data) else b""
    return header_ver, version, orig_file_size, blocks, tail


def build_vrf(header_ver: int, version: int, blocks: List[Tuple[bytes, bytes]], tail: bytes = b"") -> bytes:
    """
    Rebuild a Valve Resource Format (_c) file with 16-byte aligned blocks.
    """
    block_cnt = len(blocks)
    # 16-byte header + 12 bytes per block entry
    dir_start = 16
    dir_end = dir_start + block_cnt * 12

    # Align first block to 16 bytes
    cur = (dir_end + 15) & ~15
    block_offsets: List[int] = []
    for _, bdata in blocks:
        block_offsets.append(cur)
        cur += len(bdata)
        # Align subsequent blocks to 16 bytes (unless last block)
        cur = (cur + 15) & ~15

    # Exact end of last block (no extra trailing padding unless tail exists, matching Valve's files)
    if blocks:
        header_and_blocks_size = block_offsets[-1] + len(blocks[-1][1])
    else:
        header_and_blocks_size = dir_end

    out = bytearray(header_and_blocks_size)
    # Header: file_size (without streaming tail!), header_ver, version, block_off=8, block_cnt
    struct.pack_into("<IHHII", out, 0, header_and_blocks_size, header_ver, version, 8, block_cnt)

    for i, (btype, bdata) in enumerate(blocks):
        entry_pos = dir_start + i * 12
        rel_off = block_offsets[i] - (entry_pos + 4)
        out[entry_pos:entry_pos + 4] = btype
        struct.pack_into("<II", out, entry_pos + 4, rel_off, len(bdata))
        out[block_offsets[i]:block_offsets[i] + len(bdata)] = bdata

    if tail:
        out.extend(tail)
    return bytes(out)
