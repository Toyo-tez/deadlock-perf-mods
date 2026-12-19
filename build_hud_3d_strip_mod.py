#!/usr/bin/env python3
"""
Mod 10 (merged into unified pak01_dir.vpk): HUD 3D ParticleScenePanel Eliminator

Deadlock's in-match HUD embeds 18+ permanent 3D `ParticleScenePanel` viewports:
  - 6x in `citadel_hud_active_player_stats.vxml_c` (`ui_player_{weapon,spirit,vitality}_stat_{mid,max}.vpcf`)
  - 12x in `citadel_hud_top_bar_player.vxml_c` (`ui_topbar_killstreak_stylized.vpcf`)

Rather than deleting VXML nodes (which `client.dll` references by ID via `KillStreakParticlePanel`),
this mod replaces those 7 purely decorative HUD `.vpcf_c` files with Valve's `null.vpcf_c`
(0 simulated particles, 0 draw calls, C++ `CParticleScenePanel*` stays 100% valid!).

Note: The companion high-specificity `.vcss_c` `visibility: collapse;` rules live directly in
Mod 1 (`build_panorama_hud_mod.py`) so Mod 10 emits ONLY `.vpcf_c` files (zero `.vcss_c` overlap
with Mod 1 in `merge_perf_vpk.py`). `append_vcss_rule` is kept here as a shared helper imported
by `optimize_grimoire_vpks.py`.
"""

import os
import struct
import time
import zlib
from typing import Dict

from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak10_hud_3d_strip_dir.vpk")

HUD_DECORATIVE_PARTICLES = (
    "particles/ui/ui_player_weapon_stat_mid.vpcf_c",
    "particles/ui/ui_player_weapon_stat_max.vpcf_c",
    "particles/ui/ui_player_spirit_stat_mid.vpcf_c",
    "particles/ui/ui_player_spirit_stat_max.vpcf_c",
    "particles/ui/ui_player_vitality_stat_mid.vpcf_c",
    "particles/ui/ui_player_vitality_stat_max.vpcf_c",
    "particles/ui/ui_topbar_killstreak_stylized.vpcf_c",
)


def append_vcss_rule(raw: bytes, extra_css: str) -> bytes:
    """Append extra CSS text to a compiled `.vcss_c` buffer (used by optimize_grimoire_vpks.py)."""
    hver, ver, _, blocks, tail = parse_vrf(raw)
    assert not tail
    new_blocks = []
    for bt, bd in blocks:
        if bt == b"SrMa":
            continue
        if bt == b"DATA":
            cnt = struct.unpack_from("<H", bd, 4)[0]
            pos = 6
            for _ in range(cnt):
                pos = bd.index(b"\x00", pos) + 9
            prefix = bd[4:pos]
            css_new = bd[pos:].decode("utf-8", errors="strict") + extra_css
            css_bytes = css_new.encode("utf-8")
            # Vanilla VCSS DATA[0:4] stores the source-`.css` CRC32; rewriting with
            # `zlib.crc32(css_bytes)` provides a valid cache-busting hash for modified files.
            new_crc = zlib.crc32(css_bytes) & 0xFFFFFFFF
            new_blocks.append((bt, struct.pack("<I", new_crc) + prefix + css_bytes))
        else:
            new_blocks.append((bt, bd))
    rebuilt = build_vrf(hver, ver, new_blocks)
    # Round-trip verify written DATA[0:4] cache-busting CRC32
    _, _, _, rblocks, _ = parse_vrf(rebuilt)
    rdb = next(b for t, b in rblocks if t == b"DATA")
    rcnt = struct.unpack_from("<H", rdb, 4)[0]
    rpos = 6
    for _ in range(rcnt):
        rpos = rdb.index(b"\x00", rpos) + 9
    assert (zlib.crc32(rdb[rpos:]) & 0xFFFFFFFF) == struct.unpack_from("<I", rdb, 0)[0]
    return rebuilt


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    null_bytes = pak.read_file("particles/generic/null.vpcf_c")

    out_files: Dict[str, bytes] = {}
    for rel in HUD_DECORATIVE_PARTICLES:
        if rel in pak.entries:
            out_files[rel] = null_bytes

    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)
    print(
        f"Built Mod 10 (HUD 3D ParticleScenePanel Eliminator): {len(out_files)} .vpcf_c files "
        f"({os.path.getsize(OUT_VPK)/1024:.1f} KB) in {time.time()-t0:.2f}s"
    )


if __name__ == "__main__":
    main()
