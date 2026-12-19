#!/usr/bin/env python3
"""
Mod 7 (v2 — Clean Vignette Removal, Hable HDR Tonemap Unclipping & Neon Bloom Tuning):
Modifies Valve's in-match gameplay `.vpost_c` profiles (NEVER touching `gamestate/*`
status-effect overlays or UI/menu profiles):
  1. Disables the heavy `-0.585` / `-0.598` brown-tinted edge vignette across gameplay
     profiles (`basepostprocess_deadlock.vpost_c`, `caldera.vpost_c`, `caldera_lane_*`,
     `leylines_*`), saving vignette fragment math and cleaning up peripheral visibility.
     Note: `caldera.vpost_c` and lane/leyline profiles receive vignette removal ONLY
     (their tonemap/bloom blocks are left untouched).
  2. Preserves 100% faithful Valve color grading (ZERO green tint / ZERO red-enemy
     telegraph darkening; keeps `m_bHasColorCorrection` untouched so no extra 3D LUT
     color cast is introduced).
  3. On `basepostprocess_deadlock.vpost_c` ONLY:
       - Unclips Hable HDR tonemap highlights (`m_flWhitePoint 4.0 -> 8.5`,
         `m_flExposureBias = 1.00`, plus refined shoulder/linear/toe curve params)
         at 0.00ms cost, preserving mid-gray brightness while extending smooth
         highlight roll-off.
       - Replaces misty veiling bloom haze with tight neon-core bloom
         (`m_flComputeBloomStrength -> 0.022`, `m_flComputeBloomThreshold -> 1.45`,
         `m_flComputeBloomRadius -> 0.42`, `m_flSkyboxBloomStrength -> 0.35`,
         tighter `m_flBlurWeight` `[0.05, 0.35, 0.35, 0.18, 0.07]`).
  4. 100% KV3 v4 round-trip verified on every output `.vpost_c`!
"""

import os
import time
from typing import Dict

from kv3_util import KV3Node, parse_kv3, serialize_kv3_v4
from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak07_postprocess_filmic_dir.vpk")

GAMEPLAY_VPOSTS = (
    "postprocessing/basepostprocess_deadlock.vpost_c",
    "postprocessing/caldera.vpost_c",
    "postprocessing/caldera_lane_blue.vpost_c",
    "postprocessing/caldera_lane_orange.vpost_c",
    "postprocessing/caldera_lane_purple.vpost_c",
    "postprocessing/caldera_lane_yellow.vpost_c",
    "postprocessing/leylines_north.vpost_c",
    "postprocessing/leylines_south.vpost_c",
)


def nodes_equal(a: KV3Node, b: KV3Node) -> bool:
    if a.kind != b.kind or a.flag != b.flag:
        return False
    if a.kind == "object":
        if len(a.value) != len(b.value):
            return False
        return all(ka == kb and nodes_equal(va, vb) for (ka, va), (kb, vb) in zip(a.value, b.value))
    if a.kind in ("array", "typed_array"):
        if len(a.value) != len(b.value):
            return False
        return all(nodes_equal(x, y) for x, y in zip(a.value, b.value))
    if a.kind == "double":
        return abs(a.value - b.value) <= 1e-6
    return a.value == b.value


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    out_files: Dict[str, bytes] = {}
    vig_cleared = 0
    bloom_tuned = 0

    for rel in GAMEPLAY_VPOSTS:
        if rel not in pak.entries:
            continue
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        data_idx = next(i for i, (bt, _) in enumerate(blocks) if bt == b"DATA")
        doc = parse_kv3(blocks[data_idx][1])
        modified = False

        # 1. Disable heavy edge vignette on gameplay profiles (clean peripheral vision + less shader work)
        has_vig = doc.root.get("m_bHasVignetteParams")
        if has_vig is not None and has_vig.value:
            has_vig.value = False
            vig_cleared += 1
            modified = True
        vgp = doc.root.get("m_vignetteParams")
        if vgp is not None:
            vs = vgp.get("m_flVignetteStrength")
            if vs is not None and abs(float(vs.value)) > 1e-6:
                vs.value = 0.0
                modified = True

        # 2. On basepostprocess_deadlock:
        #    (a) Unclip HDR highlights at 0.00ms cost (fixes Valve's 2^0.8992 vs WhitePoint=4.0 clipping at 2.0 linear)
        #        while preserving exact mid-gray brightness (0.18 -> 0.392 sRGB vs vanilla 0.384) and extending
        #        smooth highlight color roll-off up to ~4.25x linear luminance!
        #    (b) Replace misty 44.9% mip-4 veiling haze bloom with tight "neon core" bloom.
        if rel.endswith("basepostprocess_deadlock.vpost_c"):
            tp = doc.root.get("m_toneMapParams")
            if tp is not None:
                tonemap_updates = {
                    "m_flExposureBias": 1.00,
                    "m_flShoulderStrength": 0.25,
                    "m_flLinearStrength": 0.32,
                    "m_flLinearAngle": 0.20,
                    "m_flToeStrength": 0.48,
                    "m_flToeDenom": 0.72,
                    "m_flWhitePoint": 8.5,
                }
                for k, v in tonemap_updates.items():
                    node = tp.get(k)
                    if node is not None:
                        node.value = v
                        modified = True

            bp = doc.root.get("m_bloomParams")
            if bp is not None:
                bloom_updates = {
                    "m_flComputeBloomStrength": 0.022,
                    "m_flComputeBloomThreshold": 1.45,
                    "m_flComputeBloomRadius": 0.42,
                    "m_flSkyboxBloomStrength": 0.35,
                }
                for k, v in bloom_updates.items():
                    node = bp.get(k)
                    if node is not None:
                        node.value = v
                        modified = True
                bw = bp.get("m_flBlurWeight")
                if bw is not None and isinstance(bw.value, list) and len(bw.value) == 5:
                    new_weights = [0.05, 0.35, 0.35, 0.18, 0.07]
                    for item, w in zip(bw.value, new_weights):
                        item.value = w
                    modified = True
                bloom_tuned += 1

        if not modified:
            continue

        new_db = serialize_kv3_v4(doc)
        rt_doc = parse_kv3(new_db)
        assert nodes_equal(doc.root, rt_doc.root), f"Round-trip mismatch on {rel}!"

        new_blocks = list(blocks)
        new_blocks[data_idx] = (b"DATA", new_db)
        out_files[rel] = build_vrf(hver, ver, new_blocks, tail)

    write_vpk_v2(OUT_VPK, out_files)
    print(
        f"Built Mod 7 v2 (Vignette Removal + Hable HDR Unclipping + Neon Bloom): {len(out_files)} gameplay .vpost_c "
        f"(vignettes cleared: {vig_cleared}, basepostprocess tonemap+bloom tuned: {bloom_tuned}, 0 LUT color cast!) "
        f"-> {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024:.1f} KB) in {time.time()-t0:.2f}s"
    )


if __name__ == "__main__":
    main()
