#!/usr/bin/env python3
"""
Mod 6 (merged into unified pak01_dir.vpk): Deadlock .vmdl_c Static Prop LOD & Breakable Debris Optimizer

Surgically optimizes compiled Source 2 `.vmdl_c` static prop & foliage models via
binary KV3 `DATA` while keeping ALL vertex/index/animation/cloth/hitbox blocks
(`MVTX`, `MIDX`, `MDAT`, `ANIM`, `DSTF`, `PHYS`, `CTRL`) 100% untouched in exact
original order, and NEVER touching heroes, NPCs/troopers/bosses, hero abilities,
particle models, base defense Watchers/endgame objectives, or gameplay powerups:

  1. Static Prop & Foliage Multi-LOD Switch Distance Tightening (`m_lodGroupSwitchDistances`):
       - Scales non-hero, non-NPC/ability/objective static prop & foliage LOD switch
         distances by 0.60x (capping LOD1 <= 28.0m on giant 100-200m distant
         foliage/statue LODs) with strict monotonic distance enforcement.
  2. Breakable Crate/Prop Debris Suppression (`break_list` in `m_keyValueText`):
       - Suppresses extra `prop_physics` debris pieces (pieces 2..N set to
         `suppress_creation_on_death = true`, `fadetime` tightened to `<= 0.5`) so
         smashing crates/jars/barrels in lane doesn't burst-allocate 20+ physics bodies.
  3. 100% mandatory round-trip binary verification on EVERY modified `.vmdl_c`!
"""

import collections
import os
import re
import time
from typing import Dict

from kv3_util import parse_kv3, serialize_kv3_v4
from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak06_model_perf_dir.vpk")


def suppress_extra_break_pieces(kvt: str) -> tuple[str, int]:
    """
    In text-KV3 `m_keyValueText`, locate `break_list = [ ... ]` and suppress
    creation of all debris pieces after the first piece (`suppress_creation_on_death = true`),
    plus tighten `fadetime` to `0.5` so broken crate gibs vanish quickly.
    """
    m = re.search(r"(break_list\s*=\s*\[)", kvt)
    if not m:
        return kvt, 0

    # Find matching closing bracket for break_list, ignoring brackets inside double-quoted strings
    start = m.end()
    depth = 1
    i = start
    n = len(kvt)
    in_str = False
    while i < n and depth > 0:
        ch = kvt[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
        i += 1
    if depth != 0:
        return kvt, 0

    body = kvt[start:i - 1]

    # Replace `suppress_creation_on_death = false` on all pieces AFTER the 1st occurrence
    seen = 0
    suppressed = 0

    def repl_suppress(match: re.Match) -> str:
        nonlocal seen, suppressed
        seen += 1
        if seen == 1:
            return match.group(0)
        suppressed += 1
        return "suppress_creation_on_death = true"

    new_body = re.sub(r"suppress_creation_on_death\s*=\s*false", repl_suppress, body)
    # Tighten fadetime > 0.5 to 0.5
    new_body = re.sub(
        r"fadetime\s*=\s*([0-9]+(?:\.[0-9]+)?)",
        lambda mm: "fadetime = 0.5" if float(mm.group(1)) > 0.5 else mm.group(0),
        new_body,
    )
    if suppressed == 0 and new_body == body:
        return kvt, 0

    return kvt[:start] + new_body + kvt[i - 1:], suppressed


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    vmdl_paths = [rel for rel in sorted(pak.entries.keys()) if rel.endswith(".vmdl_c")]

    stats = collections.Counter()
    out_files: Dict[str, bytes] = {}

    for rel in vmdl_paths:
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue

        # IMPORTANT: .vmdl_c has duplicate block tags (MVTX, MIDX, MDAT); find DATA by index!
        data_idx = None
        for idx, (bt, _) in enumerate(blocks):
            if bt == b"DATA":
                data_idx = idx
                break
        if data_idx is None:
            continue

        try:
            doc = parse_kv3(blocks[data_idx][1])
        except Exception:
            stats["skipped_parse"] += 1
            continue

        root = doc.root
        if root.kind != "object":
            continue

        low = rel.lower()
        if "heroes_wip" in low or "heroes_staging" in low:
            continue
        is_protected_model = (
            "heroes" in low
            or low.startswith("models/npc/")
            or low.startswith("models/npc_units/")
            or low.startswith("models/abilities/")
            or low.startswith("models/particle/")
            or low.startswith("models/props_endgame/")
            or "trooper" in low
            or "boss" in low
            or "guardian" in low
            or "walker" in low
            or "neutral" in low
            or "t3_watcher" in low
            or "props_gameplay/powerup" in low
        )
        if is_protected_model:
            continue
        modified = False

        # 1. Tighten m_lodGroupSwitchDistances ONLY on static props & foliage
        #    (keeps heroes, abilities, particles, troopers, Guardians, Walkers, Watchers,
        #    endgame props, and powerups 100% crisp with zero pop-in or hitbox shadowing!)
        lods = root.get("m_lodGroupSwitchDistances")
        if lods and isinstance(lods.value, list) and len(lods.value) > 1:
            scale = 0.60
            new_vals = []
            changed_lod = False
            for idx_l, node in enumerate(lods.value):
                v = float(node.value)
                if idx_l == 0 or v <= 0.0:
                    nv = v
                else:
                    nv = round(v * scale, 2)
                    if idx_l == 1:
                        nv = min(nv, 28.0)  # tame 100m-200m distant foliage/statue LOD1 distances
                    if nv < v - 0.01:
                        changed_lod = True
                new_vals.append(nv)

            # Enforce strict monotonic non-decreasing LOD distances
            if changed_lod:
                for idx_l in range(1, len(new_vals)):
                    if new_vals[idx_l] <= new_vals[idx_l - 1]:
                        new_vals[idx_l] = round(new_vals[idx_l - 1] + 2.0, 2)
                for node, nv in zip(lods.value, new_vals):
                    node.value = nv
                stats["prop_lods_tightened"] += 1
                modified = True

        # 2. Suppress excess break_list physics debris pieces on breakable static props ONLY
        mi = root.get("m_modelInfo")
        if mi and mi.kind == "object":
            kvt = mi.get("m_keyValueText")
            if kvt and isinstance(kvt.value, str) and "break_list" in kvt.value:
                new_kvt, sup_cnt = suppress_extra_break_pieces(kvt.value)
                if new_kvt != kvt.value:
                    kvt.value = new_kvt
                    stats["breakables_optimized"] += 1
                    stats["debris_pieces_suppressed"] += sup_cnt
                    modified = True

        if not modified:
            continue

        new_data = serialize_kv3_v4(doc, compress=True)
        new_blocks = list(blocks)
        new_blocks[data_idx] = (b"DATA", new_data)
        rebuilt = build_vrf(hver, ver, new_blocks)

        # Mandatory round-trip verify (block count, block tag order, and KV3 AST!)
        rhver, rver, rfsize, rblocks, rtail = parse_vrf(rebuilt)
        assert rhver == hver and rver == ver and rfsize == len(rebuilt) and not rtail
        assert [t for t, _ in rblocks] == [t for t, _ in blocks], f"Block layout mismatch in {rel}"
        rdoc = parse_kv3(rblocks[data_idx][1])
        assert doc.root.structural_eq(rdoc.root), f"KV3 round-trip mismatch in {rel}"

        out_files[rel] = rebuilt
        stats["models_optimized"] += 1

    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)

    print(f"Built {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024/1024:.1f} MB) in {time.time()-t0:.2f}s")
    print(f"Static prop/foliage models optimized & 100% round-trip verified: {stats['models_optimized']}")
    for k in ("prop_lods_tightened", "breakables_optimized", "debris_pieces_suppressed"):
        print(f"  {k:28s}: {stats[k]:5d}")


if __name__ == "__main__":
    main()
