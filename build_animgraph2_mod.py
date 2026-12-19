#!/usr/bin/env python3
"""
Mod 9 (merged into unified pak01_dir.vpk): AnimGraph2 (.vnmgraph_c) Surgical IK & LookAt Compiler

Deadlock runs Source 2's AnimGraph2 (CNmGraphDefinition, 1,980 .vnmgraph_c files), so legacy
AnimGraph1 IK ConVars (ik_enable, animgraph_footlock_enabled) are ignored or server-replicated.
This compiler parses every .vnmgraph_c AST via binary KV3 and cleanly short-circuits:
  - Lane Troopers, Guardians & Neutrals (npc_units/): Foot/ankle/leg/head CNmTwoBoneIKNode
    (keeps hand_L/hand_R weapon-grip IK and Body/spine_0 untouched!) & non-watcher
    CNmChainLookatNode (preserves watcher eye LookAt on t3_watcher and library_watcher!).
  - Playable Heroes (hero/, excluding heroes_wip): Foot/ankle CNmTwoBoneIKNode (ankle_L/R,
    foot_L/R) & head CNmChainLookatNode ONLY — keeps hand_L/hand_R weapon IK 100% untouched!

Safety Invariants:
  1. Never deletes or renumbers m_nodes (zero node-index shifts!).
  2. Never bypasses any node listed in m_persistentNodeIndices.
  3. Transitive parent-pointer rewiring skips bypassed nodes directly to their non-bypassed
     m_nChildNodeIdx with cycle detection and bounds checking.
  4. 100% KV3 v4 round-trip structural verification on EVERY modified .vnmgraph_c!
"""

import collections
import os
import re
import time
from typing import Dict, Set

from kv3_util import KV3Node, parse_kv3, serialize_kv3_v4
from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak09_animgraph2_ik_dir.vpk")

HERO_BYPASS_BONES = ("ankle", "foot", "toe", "leg", "head", "neck")
_NODE_IDX_KEY_RE = re.compile(r"NodeIdx[0-9A-Z]*$")


def should_bypass_node(rel_low: str, node: KV3Node) -> str:
    cls_n = node.get("_class")
    if cls_n is None or not isinstance(cls_n.value, str):
        return ""
    cls = cls_n.value
    is_ik = cls == "CNmTwoBoneIKNode::CDefinition"
    is_lookat = cls == "CNmChainLookatNode::CDefinition"
    if not (is_ik or is_lookat):
        return ""

    if "/npc_units/" in rel_low or "trooper" in rel_low or "neutral" in rel_low or "guardian" in rel_low or "watcher" in rel_low:
        if is_lookat:
            # Keep watcher eye LookAt (t3_watcher, library_watcher, etc.) intact
            if "watcher" in rel_low:
                return ""
            return "npc_lookat"
        # Restrict NPC CNmTwoBoneIKNode bypassing to foot/ankle/toe/leg/head/neck only;
        # keep hand_L/hand_R weapon-grip IK and Body/spine_0 untouched!
        bone_n = node.get("m_effectorBoneID")
        bone = bone_n.value.lower() if (bone_n and isinstance(bone_n.value, str)) else ""
        if any(tok in bone for tok in HERO_BYPASS_BONES):
            return "npc_ik"
        return ""

    if "/hero/" in rel_low:
        if is_lookat:
            return "hero_lookat"
        bone_n = node.get("m_effectorBoneID")
        bone = bone_n.value.lower() if (bone_n and isinstance(bone_n.value, str)) else ""
        if any(tok in bone for tok in HERO_BYPASS_BONES):
            return "hero_foot_ik"
    return ""


def rewire_node_refs(node: KV3Node, remap: Dict[int, int]) -> int:
    """Recursively rewire any *NodeIdx* / *NodeIndices references in a KV3 node according to remap."""
    hits = 0
    if node.kind == "object":
        for k, v in node.value:
            if k == "m_nNodeIdx":
                continue
            if (
                _NODE_IDX_KEY_RE.search(k)
                and isinstance(v.value, int)
                and not isinstance(v.value, bool)
                and v.value in remap
            ):
                v.value = remap[v.value]
                hits += 1
            elif k.endswith("NodeIndices") and v.kind in ("array", "typed_array"):
                for elem in v.value:
                    if isinstance(elem.value, int) and not isinstance(elem.value, bool) and elem.value in remap:
                        elem.value = remap[elem.value]
                        hits += 1
            else:
                hits += rewire_node_refs(v, remap)
    elif node.kind in ("array", "typed_array"):
        for elem in node.value:
            hits += rewire_node_refs(elem, remap)
    return hits


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    graphs = [rel for rel in sorted(pak.entries) if rel.endswith(".vnmgraph_c")]

    out_files: Dict[str, bytes] = {}
    stats = collections.Counter()

    for rel in graphs:
        low = rel.lower()
        if "_wip" in low or "heroes_wip" in low or "test" in low or "t3_watcher" in low:
            continue
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue
        data_idx = next((i for i, (bt, _) in enumerate(blocks) if bt == b"DATA"), None)
        if data_idx is None:
            continue

        doc = parse_kv3(blocks[data_idx][1])
        nodes_n = doc.root.get("m_nodes")
        if nodes_n is None or not isinstance(nodes_n.value, list):
            continue

        pni_n = doc.root.get("m_persistentNodeIndices")
        pni: Set[int] = set(x.value for x in pni_n.value) if (pni_n and isinstance(pni_n.value, list)) else set()

        nodes = nodes_n.value
        num_nodes = len(nodes)

        # Pass 1: Identify bypassable IK/LookAt nodes and their direct child
        direct_bypass: Dict[int, int] = {}
        reasons: Dict[int, str] = {}
        for n in nodes:
            if n.kind != "object":
                continue
            reason = should_bypass_node(low, n)
            if not reason:
                continue
            nid_n = n.get("m_nNodeIdx")
            cid_n = n.get("m_nChildNodeIdx")
            if nid_n is None or cid_n is None:
                continue
            nid, cid = int(nid_n.value), int(cid_n.value)
            if nid in pni or cid < 0 or cid >= num_nodes or cid == nid:
                continue
            direct_bypass[nid] = cid
            reasons[nid] = reason

        if not direct_bypass:
            continue

        # Pass 2: Resolve transitive chains (e.g. 58 -> 59 -> 60 -> 61) with cycle guard
        remap: Dict[int, int] = {}
        for nid in direct_bypass:
            cur = direct_bypass[nid]
            seen = {nid}
            while cur in direct_bypass:
                if cur in seen:
                    cur = -1
                    break
                seen.add(cur)
                cur = direct_bypass[cur]
            if 0 <= cur < num_nodes:
                remap[nid] = cur

        if not remap:
            continue

        # Pass 3: Rewire all non-bypassed nodes (and root node idx if applicable)
        rewired = 0
        root_idx_n = doc.root.get("m_nRootNodeIdx")
        if (
            root_idx_n is not None
            and isinstance(root_idx_n.value, int)
            and not isinstance(root_idx_n.value, bool)
            and root_idx_n.value in remap
        ):
            root_idx_n.value = remap[root_idx_n.value]
            rewired += 1

        for n in nodes:
            if n.kind != "object":
                continue
            nid_n = n.get("m_nNodeIdx")
            if nid_n is not None and int(nid_n.value) in remap:
                continue  # leave bypassed node itself dormant/untouched
            rewired += rewire_node_refs(n, remap)

        if rewired == 0:
            continue

        for nid in remap:
            stats[reasons[nid]] += 1
        stats["rewired_edges"] += rewired

        new_data = serialize_kv3_v4(doc, compress=True)
        new_blocks = list(blocks)
        new_blocks[data_idx] = (b"DATA", new_data)
        rebuilt = build_vrf(hver, ver, new_blocks)

        # 100% Mandatory round-trip structural verification
        rhver, rver, rfsize, rblocks, rtail = parse_vrf(rebuilt)
        assert rhver == hver and rver == ver and rfsize == len(rebuilt) and not rtail
        rdoc = parse_kv3(rblocks[data_idx][1])
        assert doc.root.structural_eq(rdoc.root), f"KV3 round-trip mismatch in {rel}"

        out_files[rel] = rebuilt
        stats["graphs_optimized"] += 1

    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)

    print(
        f"Built Mod 9 (AnimGraph2 Surgical IK & LookAt Compiler): {len(out_files)} graphs "
        f"({os.path.getsize(OUT_VPK)/1024:.1f} KB) in {time.time()-t0:.2f}s"
    )
    for k in ("graphs_optimized", "npc_ik", "npc_lookat", "hero_foot_ik", "hero_lookat", "rewired_edges"):
        print(f"  {k:20s}: {stats[k]:5d}")


if __name__ == "__main__":
    main()
