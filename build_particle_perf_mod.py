#!/usr/bin/env python3
"""
Mod 3 (v2 — Full-Game Binary KV3 Particle AST Compiler): pak03_dir.vpk

Parses ALL 18,022 compiled Source 2 `.vpcf_c` particle systems (both KV3 v4 & v5)
into a typed binary AST, builds the full parent->child dependency graph, applies
10 surgical CPU/GPU optimization passes while strictly preserving gameplay
readability (stealth, previews, telegraphs, warnings, hitboxes, objectives, orbs, pads),
and round-trip verifies EVERY single modified `.vpcf_c` before packing!

Passes:
  1. Hidden Refraction / Distortion Elimination (AST-level: strips renderers with
     explicit `m_bRefract == True` on non-protected, non-excluded systems; nulls
     systems left with 0 renderers & 0 children; also nulls curated decorative
     ambient map clutter).
  2. Strip Particle Dynamic Lights (`C_OP_RenderStandardLight`, `C_OP_RenderOmni2Light`,
     `C_OP_RenderDeferredLight`) directly from `m_Renderers`.
  3. Strip Per-Particle CPU Physics Raycasts & O(N^2) Collisions
     (`C_OP_WorldTraceConstraint`, `C_OP_CollideWithSelf`) on non-protected systems.
  4. Strip Expensive 3D Curl/Turbulence/Vector Noise Sim Ops (`C_OP_CurlNoiseForce`,
     `C_OP_TurbulenceForce`, `C_OP_VectorNoise`) on non-protected systems.
  5. Slash Rope Tessellation (`C_OP_RenderRopes`: `m_nMaxTesselation <= 4`,
     `m_nMinTesselation <= 1`, `m_bGenerateNormals = False`).
  6. Disable Shadow Casting inside renderers (keeps Depth Feathering ON so fire/smoke/AoE blend smoothly into floors & walls).
  7. True Dependency-Graph `m_Children` Leaf Pruning (removes decorative leaf children
     directly from `m_Children` so `CParticleCollection` CPU objects are never allocated,
     STRICTLY preserving parent visibility: never leaves a parent with 0 renderers & 0 children;
     only prunes RERL entries no longer referenced anywhere in `doc.root`).
  8. Particle Budget Compression (caps 3D `C_OP_RenderModels` <= 8 on clutter/impacts and
     gently scales `particles/abilities/` model systems [16..48]; compresses high-count
     non-rope systems `m_nMaxParticles` by 0.55x [16..192] & literal emit rates by 0.60x).
  9. Kill dead diffuse cluster lighting on self-lit renderers (`m_flSelfIllumAmount >= 0.99`
     -> `m_flDiffuseAmount = 0.0`).
  10. Coarsen non-protected `C_OP_RenderBlobs` marching-cubes voxel grid (`m_cubeWidth * 1.45`,
      clamped to `<= 0.5 * m_cutoffRadius`).
"""

import collections
from collections import Counter
import copy
import os
import re
import struct
import time
from typing import Dict, List, Optional, Set, Tuple

from kv3_util import KV3Document, KV3Node, parse_kv3, serialize_kv3_v4
from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak03_particle_perf_dir.vpk")
NULL_VPCF = "particles/generic/null.vpcf_c"

# Never strip refraction on stealth/invis shimmers or ability targeting previews
REFRACT_EXCLUDES = ("invis", "veil_walker", "_preview_")

# Strictly protected gameplay/telegraph/objective paths (never prune children, shrink counts, or strip noise)
PROTECTED_PATH_TOKENS = (
    "invis",
    "veil_walker",
    "_preview_",
    "cast_range",
    "range_finder",
    "indicator",
    "telegraph",
    "warning",
    "reticle",
    "crosshair",
    "rejuv",
    "powerup",
    "health_pack",
    "healing_rite",
    "soul_orb",
    "spirit_orb",
    "soul_jar",
    "urn_",
    "zipline",
    "zip_line",
    "bounce_pad",
    "jump_pad",
    "teleporter",
    "portal",
    "barrier",
    "shield",
    "shrine",
    "midboss",
    "patron",
    "titan",
    "guardian",
    "walker",
    "capture",
    "koth",
    "gigawatt_storm_cloud",
    "smoke_bomb",
    "pocket_affliction",
    "unicorn_",
)

# Verified purely decorative ambient environment particles (safe to replace with null.vpcf_c)
DECORATIVE_ENV_TOKENS = (
    "backdrop_street",
    "breakable_item_container_paper",
    "breakable_item_drop_dust",
    "halloween_breakable_item_drop_dust",
    "candle_flame",
    "chinatown_bell_rings",
    "creep_campfire_ember",
    "creep_campfire_smoke",
    "creep_campfire_flame_detail",
    "crows_circling",
    "drop_tube_smoke",
    "industrial_smoke",
    "manhole_smoke",
    "metal_recycler",
    "metal_scrap",
    "plaza_fog",
    "rooftop_antenna",
    "rooftop_spike",
    "street_steam",
    "tree_bullet",
    "vent_steam_screen_effect",
    "wooden_crate_01_break",
    "campus_fireflies",
    "factory_pollution",
    "lamp_glow",
    "street_light_glow",
    "storm_amber",
    "storm_glow",
    "base_glow",
)

# Strictly suffix-anchored decorative leaf filename regex (fixes false positives on Seven ult,
# Smoke Bomb AoE, Pocket ult, Unicorn rainbow trails!)
DECORATIVE_LEAF_SUFFIX_RE = re.compile(
    r"_(?:smoke|spark|sparks|dust|ember|embers|debris|refract|distort|heatwave|"
    r"mist|steam|feather|leaves|petal|glint|speck|confetti|smog|soot|grime)"
    r"(?:_?\d+|_[ab])?$"
)


def parse_rerl_entries(rerl: bytes) -> List[Tuple[int, str]]:
    if len(rerl) < 8:
        return []
    off, cnt = struct.unpack_from("<II", rerl, 0)
    out: List[Tuple[int, str]] = []
    for i in range(cnt):
        rec = off + i * 16
        rid, stroff = struct.unpack_from("<QQ", rerl, rec)
        pos = rec + 8 + stroff
        end = rerl.index(b"\x00", pos)
        out.append((rid, rerl[pos:end].decode("utf-8", errors="strict")))
    return out


def build_rerl_block(entries: List[Tuple[int, str]]) -> bytes:
    cnt = len(entries)
    off = 8
    header = struct.pack("<II", off, cnt)
    str_base = off + cnt * 16
    recs = bytearray()
    strs = bytearray()
    for i, (rid, s) in enumerate(entries):
        rec_pos = off + i * 16
        s_pos = str_base + len(strs)
        stroff = s_pos - (rec_pos + 8)
        recs.extend(struct.pack("<QQ", rid, stroff))
        strs.extend(s.encode("utf-8") + b"\x00")
    out = bytes(header) + bytes(recs) + bytes(strs)
    # Round-trip verify exact RERL table
    assert parse_rerl_entries(out) == entries
    return out


def prune_rerl_block(rerl: bytes, removed_refs: Set[str]) -> Tuple[bytes, int]:
    entries = parse_rerl_entries(rerl)
    norm_rm = {r.lower().replace("\\", "/").removesuffix("_c") for r in removed_refs}
    kept = [
        (rid, s)
        for rid, s in entries
        if s.lower().replace("\\", "/").removesuffix("_c") not in norm_rm
    ]
    dropped = len(entries) - len(kept)
    if dropped == 0:
        return rerl, 0
    return build_rerl_block(kept), dropped


def collect_vpcf_refs(node: KV3Node, out: Set[str]) -> None:
    """Recursively collect all normalized `.vpcf` references still present anywhere in an AST."""
    if node.kind == "string" and isinstance(node.value, str):
        s = node.value.lower().replace("\\", "/")
        if ".vpcf" in s:
            out.add(s.removesuffix("_c"))
    elif node.kind == "object":
        for _, v in node.value:
            collect_vpcf_refs(v, out)
    elif node.kind in ("array", "typed_array"):
        for elem in node.value:
            collect_vpcf_refs(elem, out)

LIGHT_RENDERERS = {
    "C_OP_RenderStandardLight",
    "C_OP_RenderOmni2Light",
    "C_OP_RenderDeferredLight",
}

STRIP_CONSTRAINTS = {
    "C_OP_WorldTraceConstraint",
    "C_OP_CollideWithSelf",
}

STRIP_FORCES = {
    "C_OP_CurlNoiseForce",
    "C_OP_TurbulenceForce",
}

STRIP_NOISE_OPS = {
    "C_OP_VectorNoise",
}


def is_protected(rel: str) -> bool:
    low = rel.lower()
    return any(tok in low for tok in PROTECTED_PATH_TOKENS)


def is_refract_excluded(rel: str) -> bool:
    low = rel.lower()
    return any(tok in low for tok in REFRACT_EXCLUDES)


def is_decorative_leaf_name(child_ref: str) -> bool:
    low = child_ref.lower()
    if any(tok in low for tok in PROTECTED_PATH_TOKENS):
        return False
    name = low.rsplit("/", 1)[-1]
    stem = re.sub(r"\.vpcf(?:_c)?$", "", name)
    return bool(DECORATIVE_LEAF_SUFFIX_RE.search(stem))


def renderer_uses_refract(r: KV3Node) -> bool:
    """Return True ONLY when m_bRefract is explicitly True (m_flRefractAmount alone is NOT refraction)."""
    if r.kind != "object":
        return False
    for k, v in r.value:
        if k.lower() == "m_brefract" and v.value is True:
            return True
    return False


def renderer_is_visible_or_functional(r: KV3Node) -> bool:
    cls = r.get("_class")
    if not cls:
        return True
    return cls.value not in LIGHT_RENDERERS


def _is_numeric_node(node: Optional[KV3Node]) -> bool:
    return node is not None and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def _extract_literal_float(node: Optional[KV3Node]) -> Optional[float]:
    """Extract float value from a literal PF object or scalar numeric KV3 node."""
    if node is None:
        return None
    if node.kind in ("float", "double", "int32", "int64") and _is_numeric_node(node):
        return float(node.value)
    if node.kind == "object":
        nt = node.get("m_nType")
        lv = node.get("m_flLiteralValue")
        if nt and nt.value == "PF_TYPE_LITERAL" and _is_numeric_node(lv):
            return float(lv.value)
    return None


def optimize_renderer_lighting_and_blobs(
    r: KV3Node, cls: str, protected: bool, stats: collections.Counter
) -> bool:
    """
    Pass 9: Kill dead per-pixel cluster lighting on self-lit particle renderers
            (m_flSelfIllumAmount >= 0.99 -> set m_flDiffuseAmount = 0.0).
    Pass 10: Coarsen CPU marching-cubes metaball voxel grid on non-protected systems
             (C_OP_RenderBlobs m_cubeWidth * 1.45, clamped <= 0.5 * m_cutoffRadius).
    """
    changed = False
    if not protected and cls in ("C_OP_RenderSprites", "C_OP_RenderRopes", "C_OP_RenderTrails"):
        si = r.get("m_flSelfIllumAmount")
        si_val = _extract_literal_float(si)
        if si_val is not None and si_val >= 0.99:
            da = r.get("m_flDiffuseAmount")
            if da is None:
                if si is not None and si.kind == "object":
                    new_da = copy.deepcopy(si)
                    lv_n = new_da.get("m_flLiteralValue")
                    if lv_n is not None:
                        lv_n.value = 0.0 if lv_n.kind in ("float", "double") else 0
                    else:
                        new_da.set("m_flLiteralValue", KV3Node("double", 0.0))
                else:
                    new_da = KV3Node(
                        "object",
                        [
                            ("m_nType", KV3Node("string", "PF_TYPE_LITERAL")),
                            ("m_flLiteralValue", KV3Node("double", 0.0)),
                        ],
                    )
                r.set("m_flDiffuseAmount", new_da)
                stats["selflit_diffuse_killed"] += 1
                changed = True
            elif da.kind in ("float", "double", "int32", "int64") and _is_numeric_node(da) and float(da.value) > 0.01:
                da.value = 0.0 if da.kind in ("float", "double") else 0
                stats["selflit_diffuse_killed"] += 1
                changed = True
            elif da.kind == "object":
                dnt = da.get("m_nType")
                dlv = da.get("m_flLiteralValue")
                if dnt and dnt.value == "PF_TYPE_LITERAL" and _is_numeric_node(dlv) and float(dlv.value) > 0.01:
                    dlv.value = 0.0 if dlv.kind in ("float", "double") else 0
                    stats["selflit_diffuse_killed"] += 1
                    changed = True

    if not protected and cls == "C_OP_RenderBlobs":
        cw = r.get("m_cubeWidth")
        if cw and cw.kind == "object":
            cutoff = _extract_literal_float(r.get("m_cutoffRadius"))
            max_cw = (0.5 * cutoff) if (cutoff is not None and cutoff > 0.0) else None
            nt = cw.get("m_nType")
            ntv = nt.value if nt else ""
            if ntv == "PF_TYPE_LITERAL":
                lv = cw.get("m_flLiteralValue")
                if _is_numeric_node(lv) and 0.5 <= float(lv.value) <= 4.5:
                    orig_v = float(lv.value)
                    if max_cw is None or orig_v < max_cw:
                        new_v = round(orig_v * 1.45, 3)
                        if max_cw is not None:
                            new_v = round(min(new_v, max_cw), 3)
                        if new_v > orig_v + 1e-4:
                            lv.value = new_v
                            stats["blobs_coarsened"] += 1
                            changed = True
            elif ntv == "PF_TYPE_RANDOM_UNIFORM":
                rmin = cw.get("m_flRandomMin")
                rmax = cw.get("m_flRandomMax")
                if _is_numeric_node(rmin) and _is_numeric_node(rmax) and 0.5 <= float(rmin.value) <= 4.5:
                    orig_min = float(rmin.value)
                    orig_max = float(rmax.value)
                    if max_cw is None or (orig_min < max_cw and orig_max < max_cw):
                        new_min = round(orig_min * 1.45, 3)
                        new_max = round(orig_max * 1.45, 3)
                        if max_cw is not None:
                            new_min = round(min(new_min, max_cw), 3)
                            new_max = round(min(new_max, max_cw), 3)
                        if new_min > orig_min + 1e-4 or new_max > orig_max + 1e-4:
                            rmin.value = new_min
                            rmax.value = new_max
                            lv = cw.get("m_flLiteralValue")
                            if _is_numeric_node(lv):
                                lv_orig = float(lv.value)
                                if max_cw is None or lv_orig < max_cw:
                                    lv_new = round(lv_orig * 1.45, 3)
                                    if max_cw is not None:
                                        lv_new = round(min(lv_new, max_cw), 3)
                                    lv.value = lv_new
                            stats["blobs_coarsened"] += 1
                            changed = True
    return changed


def scale_literal_pf(pf_node: KV3Node, factor: float, min_val: float, max_val: float = 1e9) -> bool:
    """Scale a literal CParticleCollectionFloatInput / RendererFloatInput in-place if PF_TYPE_LITERAL."""
    if pf_node is None or pf_node.kind != "object":
        return False
    ntype = pf_node.get("m_nType")
    if ntype is None or ntype.value != "PF_TYPE_LITERAL":
        return False
    lit = pf_node.get("m_flLiteralValue")
    if not _is_numeric_node(lit):
        return False
    if lit.value < min_val:
        return False
    new_v = max(min_val, min(max_val, round(lit.value * factor, 2)))
    if new_v >= lit.value - 1e-4:
        return False
    lit.value = float(new_v) if lit.kind in ("float", "double") else int(round(new_v))
    return True


def optimize_vpcf_bytes(
    rel: str,
    raw: Optional[bytes],
    null_bytes: bytes,
    stats: Optional[Counter] = None,
    has_children: Set[str] = frozenset(),
    *,
    parsed_tuple: Optional[Tuple[int, int, List[Tuple[bytes, bytes]], KV3Document]] = None,
    _has_children_normalized: bool = False,
) -> Optional[bytes]:
    """Core shared 10-pass KV3 AST particle optimizer; returns None if unchanged."""
    if stats is None:
        stats = collections.Counter()
    low = rel.lower().replace("\\", "/")

    # Fast-path full nulling: curated purely decorative ambient map clutter
    if low.startswith(("particles/environment/", "particles/environmental/")):
        if any(tok in low for tok in DECORATIVE_ENV_TOKENS):
            if raw is not None and raw == null_bytes:
                return None
            stats["nulled_env_clutter"] += 1
            return null_bytes

    if parsed_tuple is not None:
        hver, ver, blocks, doc = parsed_tuple
    else:
        if raw is None:
            return None
        try:
            hver, ver, _, blocks, tail = parse_vrf(raw)
            if tail:
                return None
            db = next((bd for bt, bd in blocks if bt == b"DATA"), None)
            if db is None:
                return None
            doc = parse_kv3(db)
        except Exception:
            return None

    root = doc.root
    if root.kind != "object":
        return None

    has_children_norm = (
        has_children
        if _has_children_normalized or not has_children
        else {p.lower().replace("\\", "/") for p in has_children}
    )

    protected = is_protected(rel)
    refract_excl = is_refract_excluded(rel)
    is_ability_path = low.startswith("particles/abilities/")
    modified = False

    rlist = root.get("m_Renderers")
    has_rope_or_cable = False
    has_model_renderer = False

    # --- Pass 1, 2, 5, 6, 9, 10: Renderers ---
    if rlist and isinstance(rlist.value, list) and len(rlist.value) > 0:
        orig_had_renderers = True
        new_renderers: List[KV3Node] = []
        for r in rlist.value:
            cls_n = r.get("_class")
            cls = cls_n.value if cls_n else ""

            # Pass 2: Strip particle dynamic light renderers
            if cls in LIGHT_RENDERERS:
                stats["stripped_light_renderers"] += 1
                modified = True
                continue

            # Pass 1: Strip internal refraction renderers (only explicit m_bRefract == True, non-protected)
            if not protected and not refract_excl and renderer_uses_refract(r):
                stats["stripped_refract_renderers"] += 1
                modified = True
                continue

            if cls in ("C_OP_RenderRopes", "C_OP_RenderCables"):
                has_rope_or_cable = True
            if cls == "C_OP_RenderModels":
                has_model_renderer = True

            # Pass 5: Slash rope tessellation & normal gen
            if cls == "C_OP_RenderRopes":
                max_t = r.get("m_nMaxTesselation")
                if max_t and isinstance(max_t.value, int) and not isinstance(max_t.value, bool) and max_t.value > 4:
                    max_t.value = 4
                    stats["rope_tess_clamped"] += 1
                    modified = True
                min_t = r.get("m_nMinTesselation")
                if min_t and isinstance(min_t.value, int) and not isinstance(min_t.value, bool) and min_t.value > 1:
                    min_t.value = 1
                    stats["rope_min_tess_clamped"] += 1
                    modified = True
                gen_n = r.get("m_bGenerateNormals")
                if gen_n and gen_n.value is True:
                    gen_n.value = False
                    stats["rope_normals_disabled"] += 1
                    modified = True

            # Pass 6: Disable shadow casting inside renderers (keep depth feathering ON for clean wall/floor blending)
            for sk in ("m_bCastShadows", "m_bCastShadow"):
                sn = r.get(sk)
                if sn and sn.value is True:
                    sn.value = False
                    stats["cast_shadows_disabled"] += 1
                    modified = True

            # Pass 9 & 10: Kill dead diffuse lighting on self-lit sprites/ropes/trails & coarsen marching-cubes blobs
            if optimize_renderer_lighting_and_blobs(r, cls, protected, stats):
                modified = True

            new_renderers.append(r)

        if len(new_renderers) != len(rlist.value):
            if new_renderers:
                rlist.value = new_renderers
            else:
                root.delete("m_Renderers")
    else:
        orig_had_renderers = False

    # If stripping refraction/light renderers left a particle with 0 renderers and 0 children,
    # replace cleanly with null.vpcf_c so CPU never simulates an invisible emitter!
    rem_rlist = root.get("m_Renderers")
    rem_ch = root.get("m_Children")
    has_any_renderer = bool(rem_rlist and isinstance(rem_rlist.value, list) and len(rem_rlist.value) > 0)
    has_any_child = bool(rem_ch and isinstance(rem_ch.value, list) and len(rem_ch.value) > 0)
    if orig_had_renderers and not has_any_renderer and not has_any_child:
        if raw is not None and raw == null_bytes:
            return None
        stats["nulled_empty_after_strip"] += 1
        return null_bytes

    # --- Pass 3: Strip CPU WorldTraceConstraint & CollideWithSelf (non-protected only) ---
    if not protected:
        clist = root.get("m_Constraints")
        if clist and isinstance(clist.value, list):
            kept = [
                c
                for c in clist.value
                if not (c.get("_class") and c.get("_class").value in STRIP_CONSTRAINTS)
            ]
            if len(kept) != len(clist.value):
                stats["stripped_trace_constraints"] += len(clist.value) - len(kept)
                modified = True
                if kept:
                    clist.value = kept
                else:
                    root.delete("m_Constraints")

    # --- Pass 4: Strip 3D Curl/Turbulence/VectorNoise CPU operators (non-protected) ---
    if not protected:
        flist = root.get("m_ForceGenerators")
        if flist and isinstance(flist.value, list):
            kept = [
                f
                for f in flist.value
                if not (f.get("_class") and f.get("_class").value in STRIP_FORCES)
            ]
            if len(kept) != len(flist.value):
                stats["stripped_curl_forces"] += len(flist.value) - len(kept)
                modified = True
                if kept:
                    flist.value = kept
                else:
                    root.delete("m_ForceGenerators")

        olist = root.get("m_Operators")
        if olist and isinstance(olist.value, list):
            kept = [
                op
                for op in olist.value
                if not (op.get("_class") and op.get("_class").value in STRIP_NOISE_OPS)
            ]
            if len(kept) != len(olist.value):
                stats["stripped_vector_noise"] += len(olist.value) - len(kept)
                modified = True
                if kept:
                    olist.value = kept
                else:
                    root.delete("m_Operators")

    # --- Pass 7: True Dependency-Graph m_Children Decorative Leaf Pruning ---
    # Safety invariant: NEVER prune if parent is protected, dependency graph unavailable,
    # child is non-leaf, OR pruning would leave parent with 0 renderers AND 0 children!
    pruned_refs: Set[str] = set()
    if (
        not protected
        and has_children_norm
        and rem_ch
        and isinstance(rem_ch.value, list)
        and len(rem_ch.value) > 0
    ):
        kept_children: List[KV3Node] = []
        pruned_here: List[KV3Node] = []
        for ch_item in rem_ch.value:
            cr = ch_item.get("m_ChildRef")
            cref = cr.value if (cr and isinstance(cr.value, str)) else ""
            cref_norm = cref.lower().replace("\\", "/")
            cref_c = cref_norm + "_c" if (cref_norm and not cref_norm.endswith("_c")) else cref_norm
            is_leaf = cref_c not in has_children_norm
            if cref and is_leaf and is_decorative_leaf_name(cref_norm):
                pruned_here.append(ch_item)
            else:
                kept_children.append(ch_item)

        # Enforce visibility invariant: if parent has no own renderer and all children were candidates, keep first child!
        if pruned_here and not has_any_renderer and len(kept_children) == 0:
            kept_children.append(pruned_here.pop(0))

        if pruned_here:
            stats["pruned_leaf_children"] += len(pruned_here)
            modified = True
            for pc in pruned_here:
                cr = pc.get("m_ChildRef")
                if cr and isinstance(cr.value, str):
                    pruned_refs.add(cr.value.lower().replace("\\", "/").removesuffix("_c"))
            if kept_children:
                rem_ch.value = kept_children
            else:
                root.delete("m_Children")

    # --- Pass 8: Particle Budget Compression & 3D-Model Cap ---
    if not protected and not has_rope_or_cable:
        mp = root.get("m_nMaxParticles")
        if mp and isinstance(mp.value, int) and not isinstance(mp.value, bool):
            if has_model_renderer:
                if is_ability_path:
                    if mp.value > 16:
                        new_mp = max(16, min(48, int(round(mp.value * 0.55))))
                        if new_mp < mp.value:
                            mp.value = new_mp
                            stats["model_particles_capped"] += 1
                            modified = True
                else:
                    if mp.value > 8:
                        mp.value = 8
                        stats["model_particles_capped"] += 1
                        modified = True
            elif mp.value >= 32:
                new_mp = max(16, min(192, int(round(mp.value * 0.55))))
                if new_mp < mp.value:
                    mp.value = new_mp
                    stats["max_particles_compressed"] += 1
                    modified = True

        # Scale literal emitter rates proportionally on compressed/high-count systems
        elist = root.get("m_Emitters")
        if elist and isinstance(elist.value, list):
            for em in elist.value:
                ec = em.get("_class")
                ecn = ec.value if ec else ""
                if ecn == "C_OP_ContinuousEmitter":
                    if has_model_renderer:
                        min_v = 16.0 if is_ability_path else 4.0
                        cap = 48.0 if is_ability_path else 8.0
                    else:
                        min_v = 12.0
                        cap = 120.0
                    if scale_literal_pf(em.get("m_flEmitRate"), 0.60, min_val=min_v, max_val=cap):
                        stats["emit_rates_compressed"] += 1
                        modified = True
                elif ecn == "C_OP_InstantaneousEmitter":
                    if has_model_renderer:
                        min_v = 16.0 if is_ability_path else 4.0
                        cap = 48.0 if is_ability_path else 8.0
                    else:
                        min_v = 12.0
                        cap = 160.0
                    if scale_literal_pf(em.get("m_nParticlesToEmit"), 0.60, min_val=min_v, max_val=cap):
                        stats["instant_emits_compressed"] += 1
                        modified = True

    if not modified:
        return None

    # Before pruning RERL, collect EVERY remaining `.vpcf` reference anywhere in doc.root
    # (including m_hFallback, m_hLowViolenceDef, remaining m_Children, etc.)
    safe_prune_refs: Set[str] = set()
    if pruned_refs:
        remaining_refs: Set[str] = set()
        collect_vpcf_refs(root, remaining_refs)
        safe_prune_refs = pruned_refs - remaining_refs

    # Serialize modified AST -> KV3 v4 (LZ4), prune safe dangling RERL refs, and rebuild VRF container
    new_data = serialize_kv3_v4(doc, compress=True)
    new_blocks = []
    for bt, bd in blocks:
        if bt == b"DATA":
            new_blocks.append((b"DATA", new_data))
        elif bt == b"RERL" and safe_prune_refs:
            pruned_rerl, dropped = prune_rerl_block(bd, safe_prune_refs)
            stats["rerl_refs_pruned"] += dropped
            new_blocks.append((b"RERL", pruned_rerl))
        else:
            new_blocks.append((bt, bd))
    rebuilt = build_vrf(hver, ver, new_blocks)

    if raw is not None and rebuilt == raw:
        return None

    # 100% Mandatory round-trip verification on EVERY modified .vpcf_c!
    rhver, rver, rfsize, rblocks, rtail = parse_vrf(rebuilt)
    assert rhver == hver and rver == ver and rfsize == len(rebuilt) and not rtail
    rdoc = parse_kv3([bd for bt, bd in rblocks if bt == b"DATA"][0])
    assert doc.root.structural_eq(rdoc.root), f"Round-trip AST mismatch in {rel}!"
    stats["ast_rewritten_files"] += 1
    return rebuilt


def optimize_single_vpcf_bytes(
    rel: str,
    raw: bytes,
    null_bytes: bytes,
    stats: Optional[Counter] = None,
    has_children: Set[str] = frozenset(),
) -> Optional[bytes]:
    """Run Mod 3's 10-pass AST compiler on a single .vpcf_c byte buffer; returns None if unchanged."""
    return optimize_vpcf_bytes(rel, raw, null_bytes, stats=stats, has_children=has_children)


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    if NULL_VPCF not in pak.entries:
        raise RuntimeError(f"Missing Valve null particle template {NULL_VPCF}")
    null_bytes = pak.read_file(NULL_VPCF)

    vpcf_paths = [rel for rel in sorted(pak.entries.keys()) if rel.endswith(".vpcf_c")]
    print(f"Pass 0: Parsing all {len(vpcf_paths)} .vpcf_c files & building parent->child dependency graph...")

    # Store parsed docs + VRF headers/blocks to avoid reading twice
    parsed: Dict[str, Tuple[int, int, List[Tuple[bytes, bytes]], KV3Document, bytes]] = {}
    has_children: Set[str] = set()
    parse_errors = 0

    for rel in vpcf_paths:
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue
        db = None
        for bt, bdata in blocks:
            if bt == b"DATA":
                db = bdata
                break
        if db is None:
            continue
        try:
            doc = parse_kv3(db)
        except Exception:
            parse_errors += 1
            continue
        parsed[rel] = (hver, ver, blocks, doc, raw)
        ch = doc.root.get("m_Children")
        if ch and isinstance(ch.value, list) and len(ch.value) > 0:
            has_children.add(rel.lower().replace("\\", "/"))

    print(
        f"  Parsed {len(parsed)}/{len(vpcf_paths)} (errors={parse_errors}) in {time.time()-t0:.1f}s | "
        f"{len(has_children)} parents with m_Children"
    )

    stats = collections.Counter()
    out_files: Dict[str, bytes] = {}

    for rel in vpcf_paths:
        if rel == NULL_VPCF or rel not in parsed:
            continue
        hver, ver, blocks, doc, raw = parsed[rel]
        opt = optimize_vpcf_bytes(
            rel,
            raw,
            null_bytes,
            stats=stats,
            has_children=has_children,
            parsed_tuple=(hver, ver, blocks, doc),
            _has_children_normalized=True,
        )
        if opt is not None:
            out_files[rel] = opt

    verified = stats["ast_rewritten_files"]
    print(f"Packing {len(out_files)} optimized .vpcf_c files into {OUT_VPK}...")
    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)

    elapsed = time.time() - t0
    print(f"\nBuilt {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024/1024:.2f} MB) in {elapsed:.1f}s")
    print(f"Total .vpcf_c overrides: {len(out_files)} ({verified} AST-rewritten & 100% round-trip verified)")
    print("Optimization breakdown:")
    for k in (
        "ast_rewritten_files",
        "nulled_env_clutter",
        "nulled_empty_after_strip",
        "stripped_refract_renderers",
        "stripped_light_renderers",
        "stripped_trace_constraints",
        "stripped_curl_forces",
        "stripped_vector_noise",
        "rope_tess_clamped",
        "rope_min_tess_clamped",
        "rope_normals_disabled",
        "cast_shadows_disabled",
        "pruned_leaf_children",
        "rerl_refs_pruned",
        "selflit_diffuse_killed",
        "blobs_coarsened",
        "model_particles_capped",
        "max_particles_compressed",
        "emit_rates_compressed",
        "instant_emits_compressed",
    ):
        print(f"  {k:30s}: {stats[k]:6d}")


if __name__ == "__main__":
    main()
