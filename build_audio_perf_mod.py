#!/usr/bin/env python3
"""
Mod 5 v2 (merged into unified pak01_dir.vpk): Deadlock Full Audio CPU & DSP Optimizer

Three-layer surgical KV3 AST audio optimizer (keeps 100% of hero/weapon/ability/footstep HRTF!):
  Layer 1 — `.vmix_c` DSP Graphs:
    - Strips telemetry/debug-only mix commands (`CMD_SUBMIX_DEBUG`, `CMD_SUBMIX_METER_SPECTRUM`,
      `CMD_SUBMIX_METER`).
    - Bypasses ONLY verified serial-insert ambient/music/UI-pan processors via native
      `m_bDebugBypass = True` (never parallel wet-send splitters, which would bleed dry signal
      onto the main bus; reverb sends are cleanly silenced in Layers 2 & 3).
  Layer 2 — `.vsndstck_c` Per-Emitter Operator Stacks:
    - `soundstacks_citadel_base_3d.vsndstck_c`: strips dead debug-sphere operators
      (`convar_get_debug_enabled`, `util_draw_debug_sphere`) so emitters skip per-frame
      input memcpy before `input_execute` checks.
    - `soundstack_citadel_source_reverb_send.vsndstck_c`, `soundstack_citadel_reverb_send.vsndstck_c`,
      & `soundstack_citadel_initial_reflection_send.vsndstck_c`: H2 op stripping — strips all
      internal operators while keeping `public` (and `output`) intact so parent `public_opvar`
      refs remain 100% valid and reverb buses stay idle with 0 dry bleed.
    - `soundstack_citadel_occlusion.vsndstck_c`: tunes `occlusion_interval` to `0.25` while
      keeping wall-occlusion cues accurate.
    - Leaves `import_steamaudio_dimension_probes` untouched on weapons & ambience_obb so
      outdoor weapon tails and exterior ambience work properly.
  Layer 3 — `.vsndevts_c` Base Event Voice Caps & Ambient Raycast Trim:
    - `citadel_base_events.vsndevts_c`: zeroes `Base.SourceReverb`, disables occlusion raycasts
      on ambient beds & non-player gunshot tails (keeps gunshots/abilities/footsteps intact),
      and trims 6v6 voice-spam caps (`Base.Mod.StatusEffect` -> 22.0, `Base.NPC.Neutral` -> 2.0,
      `Base.Bullet.Impact`/`Whizby` -> 2.0 / 1.0, `Base.World` -> 2.0).
    - `npc/troopers.vsndevts_c`: caps simultaneous `TrooperRifle.Fire` distance voices -> 2.0.
"""

import collections
import os
import time
from typing import Dict, Set

from kv3_util import parse_kv3, serialize_kv3_v4
from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak05_audio_perf_dir.vpk")

# Pure GUI debug, FFT-spectrum, & telemetry-only VU-meter commands (write no audio submix) safe to strip
STRIP_MIX_COMMANDS = {
    "CMD_SUBMIX_DEBUG",
    "CMD_SUBMIX_METER_SPECTRUM",
    "CMD_SUBMIX_METER",
}

# Verified serial-insert processor classes to bypass via `m_bDebugBypass = True`.
# Parallel wet-send graphs (reverb/pathing/VO sends) are intentionally excluded because
# `m_bDebugBypass = True` passes dry signal through to the bus; Layers 2 & 3 disable their sends cleanly.
BYPASS_BY_GRAPH: Dict[str, Set[str]] = {
    "sounds/graphs/citadel_hrtf_8layer_ambience.vmix_c": {
        "CVMixSteamAudioHRTFProcessorDesc",
        "CVMixDynamicsProcessorDesc",
    },
    "sounds/graphs/citadel_ambience_obb.vmix_c": {
        "CVMixSteamAudioHRTFProcessorDesc",
        "CVMixEQ8ProcessorDesc",
    },
    "sounds/graphs/citadel_music_3d.vmix_c": {
        "CVMixSteamAudioHRTFProcessorDesc",
        "CVMixEQ8ProcessorDesc",
    },
    "sounds/graphs/citadel_ui_pan.vmix_c": {
        "CVMixSteamAudioHRTFProcessorDesc",
    },
}


def _rebuild_and_verify(rel: str, hver: int, ver: int, blocks, doc) -> bytes:
    new_data = serialize_kv3_v4(doc, compress=True)
    new_blocks = [(b"DATA", new_data) if bt == b"DATA" else (bt, bd) for bt, bd in blocks]
    rebuilt = build_vrf(hver, ver, new_blocks)
    rhver, rver, rfsize, rblocks, rtail = parse_vrf(rebuilt)
    assert rhver == hver and rver == ver and rfsize == len(rebuilt) and not rtail
    rdoc = parse_kv3([bd for bt, bd in rblocks if bt == b"DATA"][0])
    assert doc.root.structural_eq(rdoc.root), f"Round-trip mismatch in {rel}"
    return rebuilt


def optimize_soundstacks(pak: VpkReader, out_files: Dict[str, bytes], stats: collections.Counter) -> None:
    targets = {
        "soundstacks/soundstacks_citadel_base_3d.vsndstck_c",
        "soundstacks/soundstack_citadel_source_reverb_send.vsndstck_c",
        "soundstacks/soundstack_citadel_reverb_send.vsndstck_c",
        "soundstacks/soundstack_citadel_initial_reflection_send.vsndstck_c",
        "soundstacks/soundstack_citadel_occlusion.vsndstck_c",
    }
    for rel in sorted(targets):
        if rel not in pak.entries:
            continue
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue
        doc = parse_kv3([bd for bt, bd in blocks if bt == b"DATA"][0])
        modified = False

        for _, stack in doc.root.value:
            if stack.kind != "object":
                continue
            ops = stack.get("operators")
            if not ops or not isinstance(ops.value, list):
                continue

            if rel.endswith("soundstacks_citadel_base_3d.vsndstck_c"):
                # H2 (Red-Team verified): strip dead debug sphere operators (0 downstream refs;
                # avoids per-emitter memcpy @ soundsystem.dll 0x1801bf470 before input_execute check!)
                kept = []
                for op in ops.value:
                    nm = op.get("name")
                    if nm and nm.value in ("convar_get_debug_enabled", "util_draw_debug_sphere"):
                        stats["vsndstck_stripped_debug_ops"] += 1
                        modified = True
                        continue
                    kept.append(op)
                if len(kept) != len(ops.value):
                    ops.value = kept

            elif (
                rel.endswith("soundstack_citadel_source_reverb_send.vsndstck_c")
                or rel.endswith("soundstack_citadel_reverb_send.vsndstck_c")
                or rel.endswith("soundstack_citadel_initial_reflection_send.vsndstck_c")
            ):
                # H2 (Red-Team verified): soundsystem.dll @ 0x1801bf470 executes full input memcpy BEFORE
                # checking input_execute <= 0.0! Strip all internal ops in these dead reverb sub-stacks
                # while keeping `public` (and `output` if any) 100% intact so parent public_opvar refs stay valid.
                kept = []
                for op in ops.value:
                    nm = op.get("name")
                    if nm and nm.value in ("public", "output"):
                        kept.append(op)
                    else:
                        stats["vsndstck_stripped_reverb_ops"] += 1
                        modified = True
                if len(kept) != len(ops.value):
                    ops.value = kept

            elif rel.endswith("soundstack_citadel_occlusion.vsndstck_c"):
                for op in ops.value:
                    nm = op.get("name")
                    if nm and nm.value == "public":
                        ov = op.get("operator_variables")
                        if ov and ov.kind == "object":
                            iv = ov.get("occlusion_interval")
                            if iv and iv.kind == "object":
                                val = iv.get("value")
                                if val and val.kind == "string":
                                    try:
                                        if float(val.value) < 0.25:
                                            val.value = "0.25"
                                            stats["vsndstck_occlusion_interval_tuned"] += 1
                                            modified = True
                                    except ValueError:
                                        pass

        if modified:
            out_files[rel] = _rebuild_and_verify(rel, hver, ver, blocks, doc)
            stats["vsndstck_optimized"] += 1


def optimize_soundevents(pak: VpkReader, out_files: Dict[str, bytes], stats: collections.Counter) -> None:
    # (event_name, key, new_value)
    BASE_EDITS = [
        ("Base.SourceReverb", "source_reverb_level", 0.0),
        ("Base.Weapon.Tail", "occlusion_scale_non_player", 0.0),
        ("Base.NPC.Neutral", "limiter_global_event_distance_max", 2.0),
        ("Base.Mod.StatusEffect", "limiter_global_category_distance_max", 22.0),
        ("Base.Bullet.Impact", "limiter_global_category_distance_max", 2.0),
        ("Base.Bullet.Whizby", "limiter_max", 1.0),
        ("Base.Bullet.Whizby", "limiter_global_category_distance_max", 2.0),
        ("Base.World", "limiter_max", 2.0),
        ("Base.Ambience.Bed.Obb", "occlusion_scale", 0.0),
        ("Base.Ambience.Bed.Interior.Bleed.Obb", "occlusion_scale", 0.0),
        ("Base.Ambience.Bed.Obb.Wash", "occlusion_scale", 0.0),
    ]
    PER_FILE = {
        "soundevents/base/citadel_base_events.vsndevts_c": BASE_EDITS,
        "soundevents/npc/troopers.vsndevts_c": [
            ("TrooperRifle.Fire", "limiter_global_event_distance_max", 2.0),
        ],
    }

    for rel, edits in PER_FILE.items():
        if rel not in pak.entries:
            continue
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue
        doc = parse_kv3([bd for bt, bd in blocks if bt == b"DATA"][0])
        modified = False

        for ev_name, key, new_val in edits:
            ev = doc.root.get(ev_name)
            if not ev or ev.kind != "object":
                continue
            node = ev.get(key)
            if node and isinstance(node.value, (int, float)) and node.value != new_val:
                node.value = float(new_val) if node.kind in ("float", "double") else int(new_val)
                stats["vsndevts_fields_tuned"] += 1
                modified = True

        if modified:
            out_files[rel] = _rebuild_and_verify(rel, hver, ver, blocks, doc)
            stats["vsndevts_optimized"] += 1


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    vmix_paths = [rel for rel in sorted(pak.entries.keys()) if rel.endswith(".vmix_c")]

    stats = collections.Counter()
    out_files: Dict[str, bytes] = {}

    for rel in vmix_paths:
        raw = pak.read_file(rel)
        hver, ver, _, blocks, tail = parse_vrf(raw)
        if tail:
            continue
        db = [bd for bt, bd in blocks if bt == b"DATA"][0]
        doc = parse_kv3(db)

        graphs = doc.root.get("Graphs")
        if not graphs or not isinstance(graphs.value, list):
            continue

        bypass_classes = BYPASS_BY_GRAPH.get(rel, set())
        modified = False

        for g in graphs.value:
            # 1. Strip pure debug/FFT-spectrum & telemetry-only VU-meter commands (write no audio submix)
            cmds = g.get("m_MixCommands")
            if cmds and isinstance(cmds.value, list):
                kept = []
                for c in cmds.value:
                    cn = c.get("command")
                    cv = cn.value if cn else ""
                    if cv in STRIP_MIX_COMMANDS:
                        stats["stripped_" + cv] += 1
                        modified = True
                        continue
                    kept.append(c)
                if len(kept) != len(cmds.value):
                    cmds.value = kept

            # 2. Bypass verified serial-insert ambient/music/UI-pan processors cleanly
            if bypass_classes:
                procs = g.get("m_Processors")
                if procs and isinstance(procs.value, list):
                    for p in procs.value:
                        cls_n = p.get("_class")
                        cls = cls_n.value if cls_n else ""
                        if cls in bypass_classes:
                            bp = p.get("m_bDebugBypass")
                            if bp and bp.value is not True:
                                bp.value = True
                                stats["bypassed_" + cls] += 1
                                modified = True

        if not modified:
            continue

        out_files[rel] = _rebuild_and_verify(rel, hver, ver, blocks, doc)
        stats["vmix_graphs_optimized"] += 1

    optimize_soundstacks(pak, out_files, stats)
    optimize_soundevents(pak, out_files, stats)

    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)

    print(f"Built {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024:.1f} KB) in {time.time()-t0:.2f}s")
    print(
        f"Audio assets optimized & 100% round-trip verified: "
        f"{stats['vmix_graphs_optimized']}/{len(vmix_paths)} .vmix_c, "
        f"{stats['vsndstck_optimized']} .vsndstck_c, "
        f"{stats['vsndevts_optimized']} .vsndevts_c"
    )
    for k, cnt in sorted(stats.items()):
        if k not in ("vmix_graphs_optimized", "vsndstck_optimized", "vsndevts_optimized"):
            print(f"  {k:45s}: {cnt:5d}")


if __name__ == "__main__":
    main()
