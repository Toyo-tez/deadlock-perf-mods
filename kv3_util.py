#!/usr/bin/env python3
"""
Verified Source 2 Binary KV3 (v4 & v5) Parser + KV3 v4 LZ4 Serializer.
Uses Python 3 stdlib + system liblz4 via ctypes (zero pip dependencies).

Design:
  - Parses both KV3 v4 (`\\x043VK`) and KV3 v5 (`\\x053VK`), uncompressed & LZ4.
  - Preserves exact KV3 node types (`KV3Node(ntype, val, flag)`), including flags
    (`RESOURCE`, `RESOURCE_NAME`, `SUBCLASS`, etc.), int32/uint32/int64/uint64/
    float/double distinctions, and typed arrays.
  - Serializes cleanly to KV3 v4 (LZ4-compressed or uncompressed) preserving the
    original format GUID and exact node types/flags.
"""

import ctypes
import ctypes.util
import os
import struct
from typing import Any, Dict, List, Optional, Tuple

try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None

try:
    import zstandard as _zstandard
except ImportError:
    _zstandard = None

try:
    import lz4.block as _py_lz4_block
except ImportError:
    _py_lz4_block = None


def _load_cdll(names: List[str]) -> Optional[ctypes.CDLL]:
    for n in names:
        if not n:
            continue
        try:
            return ctypes.CDLL(n)
        except OSError:
            continue
    return None


_LIBLZ4 = _load_cdll([
    "liblz4.so.1",
    ctypes.util.find_library("lz4") or "",
    os.environ.get("DEADLOCK_LIBLZ4", ""),
    "/usr/lib/liblz4.so.1",
    "/usr/lib/x86_64-linux-gnu/liblz4.so.1",
    "/usr/lib64/liblz4.so.1",
    "liblz4.dll",
    "lz4.dll",
])
if _LIBLZ4 is not None:
    _LIBLZ4.LZ4_decompress_safe.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    _LIBLZ4.LZ4_decompress_safe.restype = ctypes.c_int
    _LIBLZ4.LZ4_decompress_safe_usingDict.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    _LIBLZ4.LZ4_decompress_safe_usingDict.restype = ctypes.c_int
    _LIBLZ4.LZ4_compressBound.argtypes = [ctypes.c_int]
    _LIBLZ4.LZ4_compressBound.restype = ctypes.c_int
    _LIBLZ4.LZ4_compress_default.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    _LIBLZ4.LZ4_compress_default.restype = ctypes.c_int
elif _py_lz4_block is None:
    raise RuntimeError("Could not load liblz4 (install system lz4 or `pip install lz4`)")

_LIBZSTD = None
if _zstd is None and _zstandard is None:
    _LIBZSTD = _load_cdll([
        os.environ.get("DEADLOCK_LIBZSTD", ""),
        "libzstd.so.1",
        ctypes.util.find_library("zstd") or "",
        "/usr/lib/libzstd.so.1",
        "/usr/lib/x86_64-linux-gnu/libzstd.so.1",
        "/usr/lib64/libzstd.so.1",
        "libzstd.dll",
        "zstd.dll",
    ])
    if _LIBZSTD is not None:
        _LIBZSTD.ZSTD_decompress.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
        _LIBZSTD.ZSTD_decompress.restype = ctypes.c_size_t
        _LIBZSTD.ZSTD_isError.argtypes = [ctypes.c_size_t]
        _LIBZSTD.ZSTD_isError.restype = ctypes.c_uint

KV3_V4_MAGIC = b"\x043VK"
KV3_V5_MAGIC = b"\x053VK"
KV3_TRAILER = b"\x00\xdd\xee\xff"

# Source 2 KV3 binary node types (v4/v5)
T_NULL = 1
T_BOOL = 2
T_INT64 = 3
T_UINT64 = 4
T_DOUBLE = 5
T_STRING = 6
T_BINARY_BLOB = 7
T_ARRAY = 8
T_OBJECT = 9
T_ARRAY_TYPED = 10
T_INT32 = 11
T_UINT32 = 12
T_BOOL_TRUE = 13
T_BOOL_FALSE = 14
T_INT64_ZERO = 15
T_INT64_ONE = 16
T_DOUBLE_ZERO = 17
T_DOUBLE_ONE = 18
T_FLOAT = 19
T_INT16 = 20
T_UINT16 = 21
T_INT8 = 22
T_UINT8 = 23
T_ARRAY_TYPED_BYTE_LENGTH = 24  # typed array with 1-byte length (verified on empty.vpcf_c!)
T_ARRAY_TYPED_AUX_BYTE_LENGTH = 25  # v5 typed array with 1-byte length, elements in aux buffer 0
T_UINT32_ZERO = 26  # 0-byte uint32 == 0 (verified on AnimGraph2 .vnmgraph_c m_flags=0!)
T_UINT32_ONE = 27  # 0-byte uint32 == 1 (verified on 39 .vmdl_c files!)
T_ARRAY_TYPED_BYTE_LENGTH2 = T_ARRAY_TYPED_AUX_BYTE_LENGTH  # legacy alias


class KV3Node:
    """Typed KV3 AST node preserving exact Source 2 type and flag metadata."""

    __slots__ = ("kind", "value", "flag", "elem_kind", "elem_flag")

    def __init__(
        self,
        kind: str,
        value: Any,
        flag: int = 0,
        elem_kind: Optional[str] = None,
        elem_flag: int = 0,
    ):
        self.kind = kind          # null, bool, int32, uint32, int64, uint64, float, double, string, binary_blob, array, typed_array, object
        self.value = value        # Python primitive, list[KV3Node], or list[(key, KV3Node)] for object
        self.flag = flag          # 0 or KV3 flag byte (e.g. 1=resource, 2=resource_name, 8=subclass)
        self.elem_kind = elem_kind
        self.elem_flag = elem_flag

    def __repr__(self) -> str:
        f = f",f={self.flag}" if self.flag else ""
        return f"KV3({self.kind}{f}: {self.value!r})"

    # Convenience object helpers (objects store ordered list of [key, KV3Node])
    def get(self, key: str, default: Any = None) -> Optional["KV3Node"]:
        if self.kind != "object":
            return default
        for k, v in self.value:
            if k == key:
                return v
        return default

    def set(self, key: str, node: "KV3Node") -> None:
        assert self.kind == "object"
        for i, (k, _) in enumerate(self.value):
            if k == key:
                self.value[i] = (key, node)
                return
        self.value.append((key, node))

    def delete(self, key: str) -> bool:
        if self.kind != "object":
            return False
        before = len(self.value)
        self.value = [(k, v) for k, v in self.value if k != key]
        return len(self.value) != before

    def as_dict(self) -> Dict[str, "KV3Node"]:
        assert self.kind == "object"
        return {k: v for k, v in self.value}

    def structural_eq(self, other: "KV3Node") -> bool:
        if self.flag != other.flag:
            return False
        if self.kind in ("array", "typed_array") and other.kind in ("array", "typed_array"):
            if len(self.value) == 0 and len(other.value) == 0:
                return True
            if self.kind != other.kind or self.elem_kind != other.elem_kind or self.elem_flag != other.elem_flag:
                return False
            if len(self.value) != len(other.value):
                return False
            return all(a.structural_eq(b) for a, b in zip(self.value, other.value))
        if self.kind != other.kind:
            return False
        if self.kind == "object":
            if len(self.value) != len(other.value):
                return False
            return all(
                k1 == k2 and v1.structural_eq(v2)
                for (k1, v1), (k2, v2) in zip(self.value, other.value)
            )
        if self.kind in ("float", "double"):
            # Handle NaN safely
            if self.value != self.value and other.value != other.value:
                return True
            return self.value == other.value
        return self.value == other.value


class KV3Document:
    __slots__ = ("version", "format_guid", "root")

    def __init__(self, version: int, format_guid: bytes, root: KV3Node):
        self.version = version
        self.format_guid = format_guid
        self.root = root


def _lz4_decompress(src: bytes, uncomp_size: int, dict_buf: bytes = b"") -> bytes:
    if _LIBLZ4 is not None:
        out = ctypes.create_string_buffer(uncomp_size)
        if dict_buf:
            n = _LIBLZ4.LZ4_decompress_safe_usingDict(src, out, len(src), uncomp_size, dict_buf, len(dict_buf))
        else:
            n = _LIBLZ4.LZ4_decompress_safe(src, out, len(src), uncomp_size)
        if n != uncomp_size:
            raise ValueError(f"LZ4 decompress failed: got {n}, expected {uncomp_size}")
        return out.raw
    assert _py_lz4_block is not None
    if dict_buf:
        out_b = _py_lz4_block.decompress(src, uncompressed_size=uncomp_size, dict=dict_buf)
    else:
        out_b = _py_lz4_block.decompress(src, uncompressed_size=uncomp_size)
    if len(out_b) != uncomp_size:
        raise ValueError(f"LZ4 decompress failed: got {len(out_b)}, expected {uncomp_size}")
    return out_b


def _lz4_compress(src: bytes) -> bytes:
    if _LIBLZ4 is not None:
        bound = _LIBLZ4.LZ4_compressBound(len(src))
        out = ctypes.create_string_buffer(bound)
        n = _LIBLZ4.LZ4_compress_default(src, out, len(src), bound)
        if n <= 0:
            raise RuntimeError("LZ4 compress failed")
        return out.raw[:n]
    assert _py_lz4_block is not None
    return _py_lz4_block.compress(src, store_size=False)


def _zstd_decompress(src: bytes, uncomp_size: int) -> bytes:
    if _zstd is not None:
        out = _zstd.decompress(src)
    elif _zstandard is not None:
        out = _zstandard.ZstdDecompressor().decompress(src, max_output_size=uncomp_size)
    elif _LIBZSTD is not None:
        buf = ctypes.create_string_buffer(uncomp_size)
        rc = _LIBZSTD.ZSTD_decompress(buf, uncomp_size, src, len(src))
        if _LIBZSTD.ZSTD_isError(rc):
            raise RuntimeError(f"ZSTD_decompress failed (code={rc})")
        out = buf.raw[:rc]
    else:
        raise RuntimeError("Neither Python 3.14 compression.zstd, zstandard, nor libzstd is available")
    if len(out) != uncomp_size:
        raise ValueError(f"ZSTD decompress size mismatch: got {len(out)}, expected {uncomp_size}")
    return out


def _align(pos: int, a: int) -> int:
    return (pos + a - 1) & ~(a - 1)


def _read_strings(buf: bytes, start: int, count: int) -> Tuple[List[str], int]:
    strings: List[str] = []
    pos = start
    for _ in range(count):
        z = buf.index(0, pos)
        strings.append(buf[pos:z].decode("utf-8", errors="surrogateescape"))
        pos = z + 1
    return strings, pos


class _Reader:
    """Unified cursor reader for KV3 v4 (single buffer) and KV3 v5 (split aux/tree buffers)."""

    def __init__(
        self,
        is_v5: bool,
        strings: List[str],
        types_buf: bytes,
        bytes_buf: bytes,
        ints_buf: bytes,
        dbls_buf: bytes,
        shorts_buf: bytes = b"",
        # v5 split buffers:
        obj_counts_buf: bytes = b"",
        aux_bytes_buf: bytes = b"",
        aux_shorts_buf: bytes = b"",
        aux_ints_buf: bytes = b"",
        aux_dbls_buf: bytes = b"",
        blobs: Optional[List[bytes]] = None,
    ):
        self.is_v5 = is_v5
        self.strings = strings
        self.types_buf = types_buf
        self.tpos = 0

        self.bytes_buf = bytes_buf
        self.bpos = 0
        self.shorts_buf = shorts_buf
        self.spos = 0
        self.ints_buf = ints_buf
        self.ipos = 0
        self.dbls_buf = dbls_buf
        self.dpos = 0

        self.obj_counts_buf = obj_counts_buf
        self.opos = 0
        self.aux_bytes_buf = aux_bytes_buf
        self.abpos = 0
        self.aux_shorts_buf = aux_shorts_buf
        self.aspos = 0
        self.aux_ints_buf = aux_ints_buf
        self.aipos = 0
        self.aux_dbls_buf = aux_dbls_buf
        self.adpos = 0
        self.blobs = blobs or []
        self.blob_pos = 0

    def read_type(self) -> Tuple[int, int]:
        t = self.types_buf[self.tpos]
        self.tpos += 1
        flag = 0
        if t & 0x80:
            t &= 0x7F
            flag = self.types_buf[self.tpos]
            self.tpos += 1
        return t, flag

    def read_byte(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = self.aux_bytes_buf[self.abpos]
            self.abpos += 1
            return v
        v = self.bytes_buf[self.bpos]
        self.bpos += 1
        return v

    def read_i8(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<b", self.aux_bytes_buf, self.abpos)[0]
            self.abpos += 1
            return v
        v = struct.unpack_from("<b", self.bytes_buf, self.bpos)[0]
        self.bpos += 1
        return v

    def read_i16(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<h", self.aux_shorts_buf, self.aspos)[0]
            self.aspos += 2
            return v
        v = struct.unpack_from("<h", self.shorts_buf, self.spos)[0]
        self.spos += 2
        return v

    def read_u16(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<H", self.aux_shorts_buf, self.aspos)[0]
            self.aspos += 2
            return v
        v = struct.unpack_from("<H", self.shorts_buf, self.spos)[0]
        self.spos += 2
        return v

    def read_i32(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<i", self.aux_ints_buf, self.aipos)[0]
            self.aipos += 4
            return v
        v = struct.unpack_from("<i", self.ints_buf, self.ipos)[0]
        self.ipos += 4
        return v

    def read_u32(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<I", self.aux_ints_buf, self.aipos)[0]
            self.aipos += 4
            return v
        v = struct.unpack_from("<I", self.ints_buf, self.ipos)[0]
        self.ipos += 4
        return v

    def read_f32(self, aux: bool = False) -> float:
        if aux and self.is_v5:
            v = struct.unpack_from("<f", self.aux_ints_buf, self.aipos)[0]
            self.aipos += 4
            return v
        v = struct.unpack_from("<f", self.ints_buf, self.ipos)[0]
        self.ipos += 4
        return v

    def read_i64(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<q", self.aux_dbls_buf, self.adpos)[0]
            self.adpos += 8
            return v
        v = struct.unpack_from("<q", self.dbls_buf, self.dpos)[0]
        self.dpos += 8
        return v

    def read_u64(self, aux: bool = False) -> int:
        if aux and self.is_v5:
            v = struct.unpack_from("<Q", self.aux_dbls_buf, self.adpos)[0]
            self.adpos += 8
            return v
        v = struct.unpack_from("<Q", self.dbls_buf, self.dpos)[0]
        self.dpos += 8
        return v

    def read_f64(self, aux: bool = False) -> float:
        if aux and self.is_v5:
            v = struct.unpack_from("<d", self.aux_dbls_buf, self.adpos)[0]
            self.adpos += 8
            return v
        v = struct.unpack_from("<d", self.dbls_buf, self.dpos)[0]
        self.dpos += 8
        return v

    def read_obj_count(self) -> int:
        if self.is_v5:
            v = struct.unpack_from("<I", self.obj_counts_buf, self.opos)[0]
            self.opos += 4
            return v
        return self.read_u32(aux=False)

    def read_str(self, aux: bool = False) -> str:
        idx = self.read_i32(aux=aux)
        if idx == -1:
            return ""
        return self.strings[idx]

    def read_value(self, t: int, flag: int, in_aux_array: bool = False) -> KV3Node:
        if t == T_NULL:
            return KV3Node("null", None, flag)
        if t == T_BOOL:
            return KV3Node("bool", self.read_byte(in_aux_array) != 0, flag)
        if t == T_BOOL_TRUE:
            return KV3Node("bool", True, flag)
        if t == T_BOOL_FALSE:
            return KV3Node("bool", False, flag)
        if t == T_INT64:
            return KV3Node("int64", self.read_i64(in_aux_array), flag)
        if t == T_INT64_ZERO:
            return KV3Node("int64", 0, flag)
        if t == T_INT64_ONE:
            return KV3Node("int64", 1, flag)
        if t == T_UINT64:
            return KV3Node("uint64", self.read_u64(in_aux_array), flag)
        if t == T_DOUBLE:
            return KV3Node("double", self.read_f64(in_aux_array), flag)
        if t == T_DOUBLE_ZERO:
            return KV3Node("double", 0.0, flag)
        if t == T_DOUBLE_ONE:
            return KV3Node("double", 1.0, flag)
        if t == T_STRING:
            return KV3Node("string", self.read_str(in_aux_array), flag)
        if t == T_BINARY_BLOB:
            if self.blob_pos >= len(self.blobs):
                raise ValueError(f"KV3 binary blob index out of range ({self.blob_pos}/{len(self.blobs)})")
            b = self.blobs[self.blob_pos]
            self.blob_pos += 1
            return KV3Node("binary_blob", b, flag)
        if t == T_INT32:
            return KV3Node("int32", self.read_i32(in_aux_array), flag)
        if t == T_UINT32:
            return KV3Node("uint32", self.read_u32(in_aux_array), flag)
        if t == T_FLOAT:
            return KV3Node("float", self.read_f32(in_aux_array), flag)
        if t == T_INT16:
            return KV3Node("int32", self.read_i16(in_aux_array), flag)
        if t == T_UINT16:
            return KV3Node("uint32", self.read_u16(in_aux_array), flag)
        if t == T_INT8:
            return KV3Node("int32", self.read_i8(in_aux_array), flag)
        if t == T_UINT8:
            return KV3Node("uint32", self.read_byte(in_aux_array), flag)
        if t == T_UINT32_ZERO:
            return KV3Node("uint32", 0, flag)
        if t == T_UINT32_ONE:
            return KV3Node("uint32", 1, flag)

        if t == T_OBJECT:
            cnt = self.read_obj_count()
            members = []
            for _ in range(cnt):
                k = self.read_str(aux=False)
                mt, mflag = self.read_type()
                mv = self.read_value(mt, mflag, in_aux_array=False)
                members.append((k, mv))
            return KV3Node("object", members, flag)

        if t == T_ARRAY:
            cnt = self.read_u32(aux=False)
            elems = []
            for _ in range(cnt):
                et, eflag = self.read_type()
                elems.append(self.read_value(et, eflag, in_aux_array=False))
            return KV3Node("array", elems, flag)

        if t == T_ARRAY_TYPED:
            cnt = self.read_u32(aux=False)
            et, eflag = self.read_type()
            elems = [self.read_value(et, eflag, in_aux_array=False) for _ in range(cnt)]
            ek = _type_id_to_kind(et)
            return KV3Node("typed_array", elems, flag, elem_kind=ek, elem_flag=eflag)

        if t == T_ARRAY_TYPED_BYTE_LENGTH:
            cnt = self.read_byte(aux=False)
            et, eflag = self.read_type()
            elems = [self.read_value(et, eflag, in_aux_array=False) for _ in range(cnt)]
            ek = _type_id_to_kind(et)
            return KV3Node("typed_array", elems, flag, elem_kind=ek, elem_flag=eflag)

        if t == T_ARRAY_TYPED_AUX_BYTE_LENGTH:
            # KV3 v5 ARRAY_TYPE_AUXILIARY_BUFFER_BYTE_LENGTH: elements live in buffer 0 (aux)
            cnt = self.read_byte(aux=False)
            et, eflag = self.read_type()
            elems = [self.read_value(et, eflag, in_aux_array=self.is_v5) for _ in range(cnt)]
            ek = _type_id_to_kind(et)
            return KV3Node("typed_array", elems, flag, elem_kind=ek, elem_flag=eflag)

        raise ValueError(f"Unsupported KV3 node type: {t} (flag={flag})")


def _type_id_to_kind(t: int) -> str:
    return {
        T_NULL: "null",
        T_BOOL: "bool",
        T_BOOL_TRUE: "bool",
        T_BOOL_FALSE: "bool",
        T_INT64: "int64",
        T_INT64_ZERO: "int64",
        T_INT64_ONE: "int64",
        T_UINT64: "uint64",
        T_DOUBLE: "double",
        T_DOUBLE_ZERO: "double",
        T_DOUBLE_ONE: "double",
        T_STRING: "string",
        T_BINARY_BLOB: "binary_blob",
        T_ARRAY: "array",
        T_OBJECT: "object",
        T_ARRAY_TYPED: "typed_array",
        T_ARRAY_TYPED_BYTE_LENGTH: "typed_array",
        T_ARRAY_TYPED_AUX_BYTE_LENGTH: "typed_array",
        T_INT32: "int32",
        T_INT16: "int32",
        T_INT8: "int32",
        T_UINT16: "uint32",
        T_UINT8: "uint32",
        T_UINT32_ZERO: "uint32",
        T_UINT32_ONE: "uint32",
        T_UINT32: "uint32",
        T_FLOAT: "float",
    }[t]


def _extract_blobs(
    tail_data: bytes,
    buf_after_types: bytes,
    block_cnt: int,
    block_total: int,
    comp_method: int,
    frame_sz: int,
) -> List[bytes]:
    """Decode KV3 v4/v5 binary blobs from block_lengths + optional LZ4 frame table + blob tail."""
    if block_cnt == 0:
        if buf_after_types != KV3_TRAILER:
            raise ValueError(f"Bad KV3 trailer: {buf_after_types!r}")
        return []

    block_lens = list(struct.unpack_from(f"<{block_cnt}I", buf_after_types, 0))
    if sum(block_lens) != block_total:
        raise ValueError(f"KV3 blob total mismatch: {sum(block_lens)} vs {block_total}")
    t_off = block_cnt * 4
    if buf_after_types[t_off:t_off + 4] != KV3_TRAILER:
        raise ValueError(f"Bad KV3 pre-blob trailer: {buf_after_types[t_off:t_off+4].hex()}")
    frame_tbl = buf_after_types[t_off + 4:]

    if len(tail_data) < 4 or tail_data[-4:] != KV3_TRAILER:
        raise ValueError(f"Bad KV3 post-blob trailer: {tail_data[-4:].hex()}")
    blob_payload = tail_data[:-4]

    blobs: List[bytes] = []
    if comp_method == 0:
        pos = 0
        for blen in block_lens:
            blobs.append(blob_payload[pos:pos + blen])
            pos += blen
        if pos != len(blob_payload):
            raise ValueError(f"KV3 raw blob payload mismatch: {pos} vs {len(blob_payload)}")
        return blobs

    if comp_method == 1:
        fsz = frame_sz if frame_sz > 0 else 16384
        num_frames = len(frame_tbl) // 2
        if len(frame_tbl) != num_frames * 2:
            raise ValueError(f"Odd KV3 blob frame table length: {len(frame_tbl)}")
        comp_sizes = list(struct.unpack_from(f"<{num_frames}H", frame_tbl, 0))
        fi = 0
        pos = 0
        # Valve KV3 LZ4 blobs use a chained 64 KB sliding dictionary across frames/blobs
        dict_window = bytearray()
        for blen in block_lens:
            if blen == 0:
                blobs.append(b"")
                continue
            parts = []
            rem = blen
            while rem > 0:
                chunk_u = min(fsz, rem)
                csz = comp_sizes[fi]
                fi += 1
                dec = _lz4_decompress(blob_payload[pos:pos + csz], chunk_u, bytes(dict_window))
                parts.append(dec)
                dict_window.extend(dec)
                if len(dict_window) > 65536:
                    del dict_window[:-65536]
                pos += csz
                rem -= chunk_u
            blobs.append(b"".join(parts))
        if fi != num_frames or pos != len(blob_payload):
            raise ValueError(f"KV3 LZ4 blob consumption mismatch: frames {fi}/{num_frames}, bytes {pos}/{len(blob_payload)}")
        return blobs

    if comp_method == 2:
        raw_all = _zstd_decompress(blob_payload, block_total)
        pos = 0
        for blen in block_lens:
            blobs.append(raw_all[pos:pos + blen])
            pos += blen
        return blobs

    raise ValueError(f"Unsupported KV3 blob compression method {comp_method}")


def parse_kv3(data: bytes) -> KV3Document:
    magic = data[:4]
    format_guid = data[4:20]

    if magic == KV3_V4_MAGIC:
        (
            comp_method,
            _dict_id,
            frame_sz,
            count_bytes,
            count_ints,
            count_dbls,
            strings_types_sz,
            _obj_arr,
            uncomp_sz,
            comp_sz,
            block_cnt,
            block_total,
            count_shorts,
            _comp_blk_total,
        ) = struct.unpack_from("<IHHIIIIIIIIIII", data, 20)
        if comp_method == 0:
            buf = data[72:72 + uncomp_sz]
            tail_data = data[72 + uncomp_sz:]
        elif comp_method == 1:
            buf = _lz4_decompress(data[72:72 + comp_sz], uncomp_sz)
            tail_data = data[72 + comp_sz:]
        elif comp_method == 2:
            buf = _zstd_decompress(data[72:72 + comp_sz], uncomp_sz)
            tail_data = data[72 + comp_sz:]
        else:
            raise ValueError(f"Unsupported KV3 v4 compression method {comp_method}")

        pos = 0
        bytes_buf = buf[pos:pos + count_bytes]
        pos = _align(pos + count_bytes, 2)
        shorts_buf = buf[pos:pos + count_shorts * 2]
        pos += count_shorts * 2
        pos = _align(pos, 4)
        ints_all = buf[pos:pos + count_ints * 4]
        pos += count_ints * 4
        pos = _align(pos, 8)
        dbls_buf = buf[pos:pos + count_dbls * 8]
        pos += count_dbls * 8

        if count_ints == 0:
            str_count = 0
            ints_buf = b""
        else:
            str_count = struct.unpack_from("<I", ints_all, 0)[0]
            ints_buf = ints_all[4:]

        str_start = pos
        strings, pos = _read_strings(buf, pos, str_count)
        types_end = str_start + strings_types_sz
        if types_end > len(buf) or types_end < pos:
            raise ValueError(
                f"KV3 v4 strings_types_sz out of range: str_start={str_start}, stsz={strings_types_sz}, len={len(buf)}"
            )
        types_buf = buf[pos:types_end]
        blobs = _extract_blobs(tail_data, buf[types_end:], block_cnt, block_total, comp_method, frame_sz)

        rdr = _Reader(
            is_v5=False,
            strings=strings,
            types_buf=types_buf,
            bytes_buf=bytes_buf,
            ints_buf=ints_buf,
            dbls_buf=dbls_buf,
            shorts_buf=shorts_buf,
            blobs=blobs,
        )
        rt, rflag = rdr.read_type()
        root = rdr.read_value(rt, rflag)
        if rdr.tpos != len(types_buf):
            raise ValueError(f"KV3 v4 trailing type bytes: {rdr.tpos}/{len(types_buf)}")
        if rdr.blob_pos != len(blobs):
            raise ValueError(f"KV3 v4 unused blobs: {rdr.blob_pos}/{len(blobs)}")
        return KV3Document(4, format_guid, root)

    elif magic == KV3_V5_MAGIC:
        (
            comp_method,
            _dict_id,
            frame_sz,
            count_bytes0,
            count_ints0,
            count_dbls0,
            types_sz,
            obj_arr,
            uncomp_sz,
            comp_sz,
            block_cnt,
            block_total,
            count_shorts0,
            _comp_blk_total,
        ) = struct.unpack_from("<IHHIIIIIIIIIII", data, 20)
        (
            u0,
            c0,
            u1,
            c1,
            count_bytes1,
            count_shorts1,
            count_ints1,
            count_dbls1,
            _f104,
            count_objects,
            _f112,
            _f116,
        ) = struct.unpack_from("<12I", data, 72)

        if comp_method == 0:
            b0 = data[120:120 + u0]
            b1 = data[120 + u0:120 + u0 + u1]
            tail_data = data[120 + u0 + u1:]
        elif comp_method == 1:
            b0 = _lz4_decompress(data[120:120 + c0], u0)
            b1 = _lz4_decompress(data[120 + c0:120 + c0 + c1], u1)
            tail_data = data[120 + c0 + c1:]
        elif comp_method == 2:
            b0 = _zstd_decompress(data[120:120 + c0], u0)
            b1 = _zstd_decompress(data[120 + c0:120 + c0 + c1], u1)
            tail_data = data[120 + c0 + c1:]
        else:
            raise ValueError(f"Unsupported KV3 v5 compression method {comp_method}")

        # Parse buffer 0: strings + aux_bytes (count_bytes0 total) + pad2 + shorts0 + pad4 + ints0 (first u32 = str_count) + [pad8 + dbls0]
        p0 = _align(count_bytes0, 2)
        aux_shorts_buf = b0[p0 : p0 + count_shorts0 * 2]
        p0 = _align(p0 + count_shorts0 * 2, 4)
        ints0_all = b0[p0 : p0 + count_ints0 * 4]
        p0 += count_ints0 * 4
        if count_dbls0 > 0:
            p0 = _align(p0, 8)
            aux_dbls_buf = b0[p0 : p0 + count_dbls0 * 8]
        else:
            aux_dbls_buf = b""

        if count_ints0 == 0:
            str_count = 0
            aux_ints_buf = b""
            strings = []
            aux_bytes_buf = b0[:count_bytes0]
        else:
            str_count = struct.unpack_from("<I", ints0_all, 0)[0]
            aux_ints_buf = ints0_all[4:]
            strings, str_end = _read_strings(b0, 0, str_count)
            aux_bytes_buf = b0[str_end:count_bytes0]

        # Parse buffer 1: obj_counts (count_objects * 4) + bytes1 + [pad2+shorts1] + [pad4+ints1] + [pad8+dbls1] + types + [blobs_meta] + trailer
        p1 = 0
        obj_counts_buf = b1[p1:p1 + count_objects * 4]
        p1 += count_objects * 4
        bytes1_buf = b1[p1:p1 + count_bytes1]
        p1 += count_bytes1
        if count_shorts1 > 0:
            p1 = _align(p1, 2)
            shorts1_buf = b1[p1:p1 + count_shorts1 * 2]
            p1 += count_shorts1 * 2
        else:
            shorts1_buf = b""
        if count_ints1 > 0:
            p1 = _align(p1, 4)
            ints1_buf = b1[p1:p1 + count_ints1 * 4]
            p1 += count_ints1 * 4
        else:
            ints1_buf = b""
        if count_dbls1 > 0:
            p1 = _align(p1, 8)
            dbls1_buf = b1[p1:p1 + count_dbls1 * 8]
            p1 += count_dbls1 * 8
        else:
            dbls1_buf = b""
        types_buf = b1[p1:p1 + types_sz]
        if len(types_buf) != types_sz:
            raise ValueError(f"KV3 v5 types_sz mismatch: {len(types_buf)} vs {types_sz}")
        blobs = _extract_blobs(tail_data, b1[p1 + types_sz:], block_cnt, block_total, comp_method, frame_sz)

        rdr = _Reader(
            is_v5=True,
            strings=strings,
            types_buf=types_buf,
            bytes_buf=bytes1_buf,
            ints_buf=ints1_buf,
            dbls_buf=dbls1_buf,
            shorts_buf=shorts1_buf,
            obj_counts_buf=obj_counts_buf,
            aux_bytes_buf=aux_bytes_buf,
            aux_shorts_buf=aux_shorts_buf,
            aux_ints_buf=aux_ints_buf,
            aux_dbls_buf=aux_dbls_buf,
            blobs=blobs,
        )
        rt, rflag = rdr.read_type()
        root = rdr.read_value(rt, rflag)
        if rdr.tpos != len(types_buf):
            raise ValueError(f"KV3 v5 trailing type bytes: {rdr.tpos}/{len(types_buf)}")
        if rdr.blob_pos != len(blobs):
            raise ValueError(f"KV3 v5 unused blobs: {rdr.blob_pos}/{len(blobs)}")
        return KV3Document(5, format_guid, root)

    else:
        raise ValueError(f"Unsupported KV3 magic: {magic!r}")


def serialize_kv3_v4(doc: KV3Document, compress: bool = True) -> bytes:
    """Serialize any KV3Document cleanly to Source 2 KV3 v4 binary (LZ4 or uncompressed)."""
    bytes_buf = bytearray()
    ints_buf = bytearray()
    dbls_buf = bytearray()
    types_buf = bytearray()

    str_to_idx: Dict[str, int] = {}
    str_list: List[str] = []
    blobs_list: List[bytes] = []
    obj_count = 0
    arr_count = 0

    def intern(s: str) -> int:
        if s == "":
            return -1
        idx = str_to_idx.get(s)
        if idx is None:
            idx = len(str_list)
            str_to_idx[s] = idx
            str_list.append(s)
        return idx

    def emit_type(t: int, flag: int) -> None:
        if flag:
            types_buf.append(t | 0x80)
            types_buf.append(flag)
        else:
            types_buf.append(t)

    def node_type_id(node: KV3Node, compact: bool = True) -> int:
        k = node.kind
        v = node.value
        if k == "null":
            return T_NULL
        if k == "bool":
            if compact:
                return T_BOOL_TRUE if v else T_BOOL_FALSE
            return T_BOOL
        if k == "int64":
            if compact and v == 0:
                return T_INT64_ZERO
            if compact and v == 1:
                return T_INT64_ONE
            return T_INT64
        if k == "uint64":
            return T_UINT64
        if k == "double":
            if compact and v == 0.0 and not (struct.pack("<d", v) == b"\x00\x00\x00\x00\x00\x00\x00\x80"):
                return T_DOUBLE_ZERO
            if compact and v == 1.0:
                return T_DOUBLE_ONE
            return T_DOUBLE
        if k == "string":
            return T_STRING
        if k == "binary_blob":
            return T_BINARY_BLOB
        if k == "int32":
            return T_INT32
        if k == "uint32":
            return T_UINT32
        if k == "float":
            return T_FLOAT
        if k == "object":
            return T_OBJECT
        if k == "array":
            return T_ARRAY
        if k == "typed_array":
            # Source 2 KV3 spec forbids empty typed arrays ("Typed KV3 arrays can not be empty"),
            # and typed arrays require homogeneous element kinds/flags (recursively for nested typed_array).
            return T_ARRAY_TYPED if can_emit_typed_array(node) else T_ARRAY
        raise ValueError(f"Unknown KV3Node kind: {k}")

    def can_emit_typed_array(node: KV3Node) -> bool:
        if node.kind != "typed_array":
            return False
        v = node.value
        if len(v) == 0:
            return False
        ek = node.elem_kind or v[0].kind
        eflag = node.elem_flag or v[0].flag
        for el in v:
            if el.kind != ek or el.flag != eflag:
                return False
            if ek == "typed_array" and not can_emit_typed_array(el):
                return False
        return True

    def kind_to_base_type_id(k: str) -> int:
        return {
            "null": T_NULL,
            "bool": T_BOOL,
            "int64": T_INT64,
            "uint64": T_UINT64,
            "double": T_DOUBLE,
            "string": T_STRING,
            "binary_blob": T_BINARY_BLOB,
            "int32": T_INT32,
            "uint32": T_UINT32,
            "float": T_FLOAT,
            "object": T_OBJECT,
            "array": T_ARRAY,
            "typed_array": T_ARRAY_TYPED,
        }[k]

    def write_value(node: KV3Node, t: int) -> None:
        nonlocal obj_count, arr_count
        if t in (T_NULL, T_BOOL_TRUE, T_BOOL_FALSE, T_INT64_ZERO, T_INT64_ONE, T_DOUBLE_ZERO, T_DOUBLE_ONE):
            return
        if t == T_BOOL:
            bytes_buf.append(1 if node.value else 0)
        elif t == T_INT64:
            dbls_buf.extend(struct.pack("<q", node.value))
        elif t == T_UINT64:
            dbls_buf.extend(struct.pack("<Q", node.value))
        elif t == T_DOUBLE:
            dbls_buf.extend(struct.pack("<d", node.value))
        elif t == T_STRING:
            ints_buf.extend(struct.pack("<i", intern(node.value)))
        elif t == T_BINARY_BLOB:
            blobs_list.append(node.value)
        elif t == T_INT32:
            ints_buf.extend(struct.pack("<i", node.value))
        elif t == T_UINT32:
            ints_buf.extend(struct.pack("<I", node.value))
        elif t == T_FLOAT:
            ints_buf.extend(struct.pack("<f", node.value))
        elif t == T_OBJECT:
            obj_count += 1
            ints_buf.extend(struct.pack("<I", len(node.value)))
            for k, v in node.value:
                ints_buf.extend(struct.pack("<i", intern(k)))
                vt = node_type_id(v, compact=True)
                emit_type(vt, v.flag)
                write_value(v, vt)
        elif t == T_ARRAY:
            arr_count += 1
            ints_buf.extend(struct.pack("<I", len(node.value)))
            for el in node.value:
                et = node_type_id(el, compact=True)
                emit_type(et, el.flag)
                write_value(el, et)
        elif t == T_ARRAY_TYPED:
            arr_count += 1
            ints_buf.extend(struct.pack("<I", len(node.value)))
            et = kind_to_base_type_id(node.elem_kind or (node.value[0].kind if node.value else "object"))
            eflag = node.elem_flag or (node.value[0].flag if node.value else 0)
            emit_type(et, eflag)
            for el in node.value:
                write_value(el, et)
        else:
            raise ValueError(f"Cannot write type {t}")

    rt = node_type_id(doc.root, compact=True)
    emit_type(rt, doc.root.flag)
    write_value(doc.root, rt)

    # Assemble single KV3 v4 buffer
    str_buf = bytearray()
    for s in str_list:
        str_buf.extend(s.encode("utf-8", errors="surrogateescape") + b"\x00")

    payload = bytearray()
    payload.extend(bytes_buf)
    while len(payload) & 3:
        payload.append(0)
    # First int is string count
    payload.extend(struct.pack("<I", len(str_list)))
    payload.extend(ints_buf)
    while len(payload) & 7:
        payload.append(0)
    payload.extend(dbls_buf)
    str_types_start = len(payload)
    payload.extend(str_buf)
    payload.extend(types_buf)
    # Valve KV3 v4 spec: strings_types_sz covers strings + types ONLY (excludes block_lengths, trailer, frame table)
    strings_types_sz = len(payload) - str_types_start

    for b in blobs_list:
        payload.extend(struct.pack("<I", len(b)))
    payload.extend(KV3_TRAILER)

    block_cnt = len(blobs_list)
    block_total = sum(len(b) for b in blobs_list)
    use_lz4 = compress and (len(payload) >= 64 or block_total >= 64)
    frame_sz = 16384 if use_lz4 else 0

    blob_tail = b""
    if block_cnt > 0:
        if use_lz4:
            comp_frames: List[bytes] = []
            for b in blobs_list:
                if len(b) == 0:
                    continue
                for off in range(0, len(b), frame_sz):
                    cf = _lz4_compress(b[off:off + frame_sz])
                    if len(cf) > 0xFFFF:
                        raise ValueError(f"LZ4 blob frame exceeded uint16: {len(cf)}")
                    payload.extend(struct.pack("<H", len(cf)))
                    comp_frames.append(cf)
            blob_tail = b"".join(comp_frames) + KV3_TRAILER
        else:
            blob_tail = b"".join(blobs_list) + KV3_TRAILER

    uncomp_bytes = bytes(payload)
    count_bytes = len(bytes_buf)
    count_ints = 1 + (len(ints_buf) // 4)
    count_dbls = len(dbls_buf) // 8
    obj_arr = (min(arr_count, 0xFFFF) << 16) | min(obj_count, 0xFFFF)

    if use_lz4:
        comp_bytes = _lz4_compress(uncomp_bytes)
        if len(comp_bytes) < len(uncomp_bytes) or block_cnt > 0:
            comp_method = 1
            body = comp_bytes
        else:
            comp_method = 0
            frame_sz = 0
            body = uncomp_bytes
    else:
        comp_method = 0
        frame_sz = 0
        body = uncomp_bytes

    hdr = (
        KV3_V4_MAGIC
        + doc.format_guid
        + struct.pack(
            "<IHHIIIIIIIIIII",
            comp_method,
            0,                   # dict_id
            frame_sz,            # frame_size
            count_bytes,
            count_ints,
            count_dbls,
            strings_types_sz,
            obj_arr,
            len(uncomp_bytes),
            len(body),
            block_cnt,           # block_count
            block_total,         # block_total_size
            0,                   # count_shorts
            0,                   # comp_block_sizes_total (0 in KV3 v4)
        )
    )
    assert len(hdr) == 72
    return hdr + body + blob_tail
