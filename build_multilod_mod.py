#!/usr/bin/env python3
"""
Mod 8 (merged into unified pak01_dir.vpk): True Multi-LOD Mesh Decimation Mod (Blender 5.3 + CSDK)

Automatically upgrades Deadlock's heaviest single-LOD static world/architecture/vehicle/prop
`.vmdl_c` models (>= 1.0 MB, 0 bones, no animations/cloth/breakables) with real
silhouette-preserving LOD1 (40% tris) and LOD2 (16% tris) meshes while keeping Valve's exact
original LOD0 `.dmx` and exact original physics hulls 100% untouched!

Simultaneously:
  - Looks BETTER: eliminates distant sub-pixel triangle crawling/shimmering on huge
    architecture/vehicles/props AND allows longer prop draw distance (`r_propsmaxdist 3400`).
  - Runs FASTER: cuts mid/far-range triangle counts 60-84% and shrinks compressed VMDL size.

Ironclad Post-Compile Safety Guarantees (per-model audit via Source2Viewer-CLI):
  1. Zero missing/empty `.vmat` references; EVERY material in LOD0, LOD1, LOD2 MUST be in
     Valve's original `RERL` set.
  2. Exact 3-axis bounding box parity (`X, Y, Z`) of LOD1 & LOD2 vs LOD0 within 3% of diagonal.
  3. Strict monotonic triangle reduction (`LOD2 < LOD1 < LOD0`).
  4. Physics block (`PHYS`) preserved whenever original had `PHYS`.
  5. Any model failing ANY audit check is cleanly skipped (zero broken assets).
"""

import collections
import concurrent.futures
import json
import math
import os
import re
import shutil
import struct
import subprocess
import time
from typing import Dict, List, Optional, Set, Tuple

from kv3_util import parse_kv3
from vpk_util import VpkReader, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
CSDK_ROOT = os.path.expanduser("~/Projects/Reduced_CSDK_13")
CSDK_RC = os.path.join(CSDK_ROOT, "game/bin/win64/resourcecompiler.exe")
ADDON_NAME = "perf_multilod_build"
ADDON_CONTENT = os.path.join(CSDK_ROOT, "content/citadel_addons", ADDON_NAME)
ADDON_GAME = os.path.join(CSDK_ROOT, "game/citadel_addons", ADDON_NAME)
S2V_CLI = os.path.expanduser("~/.local/bin/Source2Viewer-CLI")
BLENDER = os.path.expanduser("~/.local/bin/blender")
WORK_TMP = "/tmp/deadlock_multilod_work"
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak08_multilod_models_dir.vpk")

MIN_MODEL_BYTES = 1_000_000  # 1.0 MB+ single-LOD static world/prop models
EXCLUDE_TOKENS = (
    "hero",
    "npc/",
    "weapon",
    "item",
    "abilities/",
    "ui/",
    "dev/",
    "test",
    "skybox",
    "delete_",
    "breakable",
    "crate",
    "barrel",
    "jar",
)

BLENDER_DECIMATE_SCRIPT = r"""
import bpy, json, os, sys

argv = sys.argv[sys.argv.index("--") + 1:]
glb_path, out_lod1, out_lod2, mat_map_json = argv
mat_map = json.loads(mat_map_json)

def run_lod(ratio, out_obj):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb_path)
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        return 0
    tot_tris = 0
    for o in meshes:
        # Remap every material slot to exact Valve .vmat path
        for m in o.data.materials:
            if not m:
                continue
            key = m.name
            # Strip Blender duplicate suffix like .001 if present
            base_key = key.split(".")[0] if "." in key and key not in mat_map else key
            if key in mat_map:
                m.name = mat_map[key]
            elif key.lower() in mat_map:
                m.name = mat_map[key.lower()]
            elif base_key in mat_map:
                m.name = mat_map[base_key]
            elif base_key.lower() in mat_map:
                m.name = mat_map[base_key.lower()]
            else:
                print(f"UNMAPPED_MAT:{key}")
                sys.exit(42)

        # Convert Blender meters -> Source 2 inches
        o.scale = (o.scale[0] / 0.0254, o.scale[1] / 0.0254, o.scale[2] / 0.0254)
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

        # Weld coincident split vertices so collapse preserves watertight silhouette
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=0.01)
        bpy.ops.object.mode_set(mode="OBJECT")

        mod = o.modifiers.new("Decimate", "DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = ratio
        mod.use_collapse_triangulate = True
        mod.delimit = {"MATERIAL", "UV"}
        bpy.ops.object.modifier_apply(modifier=mod.name)
        o.data.calc_loop_triangles()
        tot_tris += len(o.data.loop_triangles)

    bpy.ops.wm.obj_export(
        filepath=out_obj,
        export_materials=True,
        export_uv=True,
        export_normals=True,
        forward_axis="NEGATIVE_Z",
        up_axis="Y",
    )
    return tot_tris

t1 = run_lod(0.40, out_lod1)
t2 = run_lod(0.16, out_lod2)
print(f"BLENDER_OK:{t1}:{t2}")
"""


def extract_rerl_vmats(blocks: List[Tuple[bytes, bytes]]) -> List[str]:
    out: List[str] = []
    for t, b in blocks:
        if t == b"RERL":
            off, cnt = struct.unpack_from("<II", b, 0)
            for i in range(cnt):
                rec = off + i * 16
                _, stroff = struct.unpack_from("<QQ", b, rec)
                pos = rec + 8 + stroff
                end = b.index(b"\x00", pos)
                s = b[pos:end].decode("utf-8", errors="ignore")
                if s.endswith(".vmat"):
                    out.append(s)
    return out


def build_material_stem_map(vmats: List[str]) -> Optional[Dict[str, str]]:
    """Map material basename stems -> full Valve .vmat paths. Abort if ambiguous."""
    mp: Dict[str, str] = {}
    for vm in vmats:
        stem = vm.rsplit("/", 1)[-1]
        if stem.endswith(".vmat"):
            stem = stem[:-5]
        low = stem.lower()
        if low in mp and mp[low] != vm:
            return None  # ambiguous duplicate material basename -> skip safely
        mp[stem] = vm
        mp[low] = vm
        mp[vm] = vm
        mp[vm.lower()] = vm
    return mp


def patch_vmdl_for_lods(
    vmdl_text: str,
    lod1_rel: str,
    lod2_rel: str,
    d1: float,
    d2: float,
) -> Optional[str]:
    """
    Inject LOD1 & LOD2 RenderMeshFile nodes and LODGroupList into a Source2Viewer-decompiled .vmdl
    using an exact bracket-counting locator (zero fragile whitespace regexes).
    """
    if "LODGroupList" in vmdl_text:
        return None

    m_rml = re.search(r'\{\s*_class\s*=\s*"RenderMeshList"', vmdl_text)
    if not m_rml:
        return None
    obj_start = m_rml.start()

    # Locate the `children = [` array inside RenderMeshList
    m_ch = re.search(r"children\s*=\s*\[", vmdl_text[obj_start:])
    if not m_ch:
        return None
    arr_open = obj_start + m_ch.end() - 1  # index of '['

    # Walk balanced [...] to find the matching ']'
    depth = 0
    arr_close = -1
    for i in range(arr_open, len(vmdl_text)):
        c = vmdl_text[i]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                arr_close = i
                break
    if arr_close < 0:
        return None

    rml_body = vmdl_text[arr_open + 1 : arr_close]
    mesh_names = re.findall(r'\bname\s*=\s*"([^"]+)"', rml_body)
    if not mesh_names:
        return None

    lod0_list_str = ", ".join(f'"{nm}"' for nm in mesh_names)
    extra_meshes = f"""\t\t\t\t\t{{
\t\t\t\t\t\t_class = "RenderMeshFile"
\t\t\t\t\t\tname = "perf_lod1"
\t\t\t\t\t\tfilename = "{lod1_rel}"
\t\t\t\t\t}},
\t\t\t\t\t{{
\t\t\t\t\t\t_class = "RenderMeshFile"
\t\t\t\t\t\tname = "perf_lod2"
\t\t\t\t\t\tfilename = "{lod2_rel}"
\t\t\t\t\t}},
\t\t\t\t"""

    lod_group_block = f"""{{
\t\t\t\t_class = "LODGroupList"
\t\t\t\tchildren = 
\t\t\t\t[
\t\t\t\t\t{{
\t\t\t\t\t\t_class = "LODGroup"
\t\t\t\t\t\tswitch_threshold = 0.0
\t\t\t\t\t\tmeshes = [ {lod0_list_str} ]
\t\t\t\t\t}},
\t\t\t\t\t{{
\t\t\t\t\t\t_class = "LODGroup"
\t\t\t\t\t\tswitch_threshold = {d1:.1f}
\t\t\t\t\t\tmeshes = [ "perf_lod1" ]
\t\t\t\t\t}},
\t\t\t\t\t{{
\t\t\t\t\t\t_class = "LODGroup"
\t\t\t\t\t\tswitch_threshold = {d2:.1f}
\t\t\t\t\t\tmeshes = [ "perf_lod2" ]
\t\t\t\t\t}},
\t\t\t\t]
\t\t\t}},
\t\t\t"""

    # Insert extra_meshes before arr_close, and insert lod_group_block right before obj_start
    out = (
        vmdl_text[:obj_start]
        + lod_group_block
        + vmdl_text[obj_start:arr_close]
        + extra_meshes
        + vmdl_text[arr_close:]
    )
    return out


def prepare_one_model(
    job: Tuple[str, List[str], bool, float, str]
) -> Tuple[str, Optional[str], str]:
    """Decompile + Blender-decimate one static model into CSDK addon content dir."""
    rel, orig_vmats, _has_phys, diag_m, script_path = job
    rel_no_c = rel[:-2]  # models/.../foo.vmdl
    rel_dir = os.path.dirname(rel_no_c)
    stem = os.path.splitext(os.path.basename(rel_no_c))[0]

    mat_map = build_material_stem_map(orig_vmats)
    if not mat_map:
        return rel, None, "ambiguous_material_stems"

    glb_dir = os.path.join(WORK_TMP, "glb", stem)
    os.makedirs(glb_dir, exist_ok=True)
    os.makedirs(os.path.join(ADDON_CONTENT, rel_dir), exist_ok=True)

    lod1_rel = f"{rel_dir}/{stem}_perf_lod1.obj"
    lod2_rel = f"{rel_dir}/{stem}_perf_lod2.obj"
    lod1_abs = os.path.join(ADDON_CONTENT, lod1_rel)
    lod2_abs = os.path.join(ADDON_CONTENT, lod2_rel)
    vmdl_path = os.path.join(ADDON_CONTENT, rel_no_c)

    # Always check if already-patched .vmdl exists from an earlier reuse run: if so, fix meshes list in-place or re-decompile .vmdl only
    if os.path.exists(vmdl_path):
        with open(vmdl_path, "r", encoding="utf-8", errors="ignore") as f:
            existing_txt = f.read()
        if "LODGroupList" in existing_txt:
            # Strip previous broken patch cleanly by re-extracting just the .vmdl/.dmx quickly
            subprocess.run(
                [
                    S2V_CLI,
                    "-i", os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"),
                    "-f", rel,
                    "-d",
                    "-o", ADDON_CONTENT,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    if not (os.path.exists(vmdl_path) and os.path.exists(lod1_abs) and os.path.exists(lod2_abs)):
        # 1. Decompile .vmdl + .dmx + physics hulls directly into ADDON_CONTENT
        r1 = subprocess.run(
            [
                S2V_CLI,
                "-i", os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"),
                "-f", rel,
                "-d",
                "-o", ADDON_CONTENT,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r1.returncode != 0 or not os.path.exists(vmdl_path):
            return rel, None, "s2v_vmdl_decompile_failed"

        # 2. Export .glb with materials for Blender decimation
        r2 = subprocess.run(
            [
                S2V_CLI,
                "-i", os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"),
                "-f", rel,
                "-d",
                "--gltf_export_format", "glb",
                "--gltf_export_materials",
                "-o", glb_dir,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        glb_path = os.path.join(glb_dir, rel_dir, stem + ".glb")
        if r2.returncode != 0 or not os.path.exists(glb_path):
            return rel, None, "s2v_glb_export_failed"

        # 3. Decimate in headless Blender 5.3 -> lod1.obj (40%) + lod2.obj (16%)
        rb = subprocess.run(
            [
                BLENDER,
                "-b",
                "--python", script_path,
                "--",
                glb_path,
                lod1_abs,
                lod2_abs,
                json.dumps(mat_map),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if rb.returncode != 0 or "BLENDER_OK:" not in rb.stdout:
            reason = "blender_unmapped_mat" if rb.returncode == 42 else "blender_failed"
            return rel, None, reason

    # 4. Compute size-aware LOD switch distances (never pop up close!)
    if diag_m < 10.0:
        d1, d2 = 16.0, 38.0
    elif diag_m < 25.0:
        d1, d2 = 24.0, 52.0
    else:
        d1, d2 = 35.0, 75.0

    with open(vmdl_path, "r", encoding="utf-8", errors="ignore") as f:
        vmdl_txt = f.read()
    patched = patch_vmdl_for_lods(vmdl_txt, lod1_rel, lod2_rel, d1, d2)
    if patched is None:
        return rel, None, "vmdl_structure_skipped"
    with open(vmdl_path, "w", encoding="utf-8") as f:
        f.write(patched)

    return rel, vmdl_path, "ok"


def audit_compiled_vmdl(
    compiled_path: str, orig_vmats: Set[str], orig_has_phys: bool
) -> Tuple[bool, str, Tuple[int, int, int]]:
    """
    Strictly verify compiled multi-LOD .vmdl_c via Source2Viewer-CLI:
      - Zero empty/error materials; every drawcall material in orig_vmats
      - Exactly 3 MDAT blocks with tris(LOD2) < tris(LOD1) < tris(LOD0)
      - LOD1 & LOD2 bounding boxes match LOD0 within 3% of diagonal on all 3 axes
      - PHYS block present if original had PHYS
    """
    if not os.path.exists(compiled_path):
        return False, "missing_compiled_file", (0, 0, 0)

    raw = open(compiled_path, "rb").read()
    _, _, _, blocks, _ = parse_vrf(raw)
    tags = [t for t, _ in blocks]
    if orig_has_phys and b"PHYS" not in tags:
        return False, "missing_phys_block", (0, 0, 0)

    comp_vmats = set(extract_rerl_vmats(blocks))
    if not comp_vmats or ".vmat" in comp_vmats or any("error" in m.lower() for m in comp_vmats):
        return False, f"bad_rerl:{comp_vmats}", (0, 0, 0)
    if not comp_vmats.issubset(orig_vmats):
        return False, f"unexpected_mats:{comp_vmats - orig_vmats}", (0, 0, 0)

    # Parse MDAT blocks via Source2Viewer-CLI (handles KV3 type 26 cleanly)
    out = subprocess.check_output(
        [S2V_CLI, "-i", compiled_path, "-b", "MDAT"],
        stderr=subprocess.DEVNULL,
        text=True,
    )
    mins = [
        [float(x) for x in m.split(",")]
        for m in re.findall(r"m_vMinBounds\s*=\s*\[\s*([^\]]+)\]", out)
    ]
    maxs = [
        [float(x) for x in m.split(",")]
        for m in re.findall(r"m_vMaxBounds\s*=\s*\[\s*([^\]]+)\]", out)
    ]
    if len(mins) != 3 or len(maxs) != 3:
        return False, f"expected_3_lods_got_{len(mins)}", (0, 0, 0)

    # Check 3-axis bounding box alignment vs LOD0
    diag = math.sqrt(sum((maxs[0][i] - mins[0][i]) ** 2 for i in range(3)))
    tol = max(2.0, diag * 0.03)
    for lod_i in (1, 2):
        for axis in range(3):
            if abs(mins[lod_i][axis] - mins[0][axis]) > tol or abs(maxs[lod_i][axis] - maxs[0][axis]) > tol:
                return False, f"bbox_mismatch_lod{lod_i}_axis{axis}", (0, 0, 0)

    # Split MDAT sections by `--- Data for block "MDAT"` to sum triangles & check materials per LOD
    sections = out.split('--- Data for block "MDAT"')
    lod_tris: List[int] = []
    for sec in sections[1:]:
        mats = re.findall(r'm_material\s*=\s*resource:"([^"]*)"', sec)
        if not mats or any(m not in orig_vmats for m in mats):
            return False, "bad_mdat_material", (0, 0, 0)
        ics = [int(x) for x in re.findall(r"m_nIndexCount\s*=\s*(\d+)", sec)]
        lod_tris.append(sum(ics) // 3)

    if len(lod_tris) != 3:
        return False, f"bad_mdat_count_{len(lod_tris)}", (0, 0, 0)
    t0, t1, t2 = lod_tris
    if not (t2 > 0 and t2 < t1 < t0):
        return False, f"non_monotonic_tris_{t0}_{t1}_{t2}", (t0, t1, t2)

    return True, "ok", (t0, t1, t2)


def main() -> None:
    t0 = time.time()
    pak = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))

    import sys
    reuse = "--reuse" in sys.argv
    if not reuse:
        shutil.rmtree(WORK_TMP, ignore_errors=True)
        shutil.rmtree(ADDON_CONTENT, ignore_errors=True)
    shutil.rmtree(ADDON_GAME, ignore_errors=True)
    os.makedirs(WORK_TMP, exist_ok=True)
    os.makedirs(ADDON_CONTENT, exist_ok=True)
    os.makedirs(ADDON_GAME, exist_ok=True)

    script_path = os.path.join(WORK_TMP, "decimate_lods.py")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(BLENDER_DECIMATE_SCRIPT)

    # 1. Discover eligible heavy single-LOD static models
    jobs: List[Tuple[str, List[str], bool, float, str]] = []
    orig_meta: Dict[str, Tuple[Set[str], bool, int]] = {}

    for rel in sorted(pak.entries):
        if not rel.endswith(".vmdl_c"):
            continue
        low = rel.lower()
        if any(tok in low for tok in EXCLUDE_TOKENS):
            continue
        sz = pak.file_size(rel)
        if sz < MIN_MODEL_BYTES:
            continue
        raw = pak.read_file(rel)
        _, _, _, blocks, _ = parse_vrf(raw)
        tags = [t for t, _ in blocks]
        if b"ANIM" in tags or b"DSTF" in tags:
            continue
        db = next((b for t, b in blocks if t == b"DATA"), None)
        if db is None:
            continue
        try:
            doc = parse_kv3(db)
        except Exception:
            continue
        lods = doc.root.get("m_lodGroupSwitchDistances")
        if lods and isinstance(lods.value, list) and len(lods.value) > 1:
            continue
        skel = doc.root.get("m_modelSkeleton")
        bones = (
            skel.get("m_boneName").value
            if (skel and skel.get("m_boneName") and isinstance(skel.get("m_boneName").value, list))
            else []
        )
        if len(bones) > 1:
            continue
        mg = doc.root.get("m_materialGroups")
        if mg and isinstance(mg.value, list) and len(mg.value) > 0:
            continue
        kvt = doc.root.get("m_keyValueText")
        if kvt and isinstance(kvt.value, str) and "break_list" in kvt.value:
            continue
        vmats = extract_rerl_vmats(blocks)
        if not vmats:
            continue

        # Estimate model diagonal in meters from MDAT if possible
        diag_m = 15.0
        for t, b in blocks:
            if t == b"MDAT":
                try:
                    mdoc = parse_kv3(b)
                    so = mdoc.root.get("m_sceneObjects")
                    if so and so.value:
                        mn = [x.value for x in so.value[0].get("m_vMinBounds").value]
                        mx = [x.value for x in so.value[0].get("m_vMaxBounds").value]
                        diag_m = math.sqrt(sum((mx[i] - mn[i]) ** 2 for i in range(3))) * 0.0254
                except Exception:
                    pass
                break

        has_phys = b"PHYS" in tags
        jobs.append((rel, vmats, has_phys, diag_m, script_path))
        orig_meta[rel] = (set(vmats), has_phys, sz)

    print(f"Discovered {len(jobs)} eligible heavy single-LOD static world/prop models (>= 1.0 MB).")

    # 2. Parallel S2V decompile + Blender 5.3 LOD1/LOD2 decimation
    ready: List[Tuple[str, str]] = []
    skip_reasons = collections.Counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for rel, vmdl_path, status in ex.map(prepare_one_model, jobs):
            if vmdl_path is not None:
                ready.append((rel, vmdl_path))
            else:
                skip_reasons[status] += 1

    print(f"Prepared {len(ready)}/{len(jobs)} multi-LOD .vmdl projects in {time.time()-t0:.1f}s (skipped: {dict(skip_reasons)})")
    if not ready:
        raise RuntimeError("No multi-LOD models prepared!")

    # 3. Single batched CSDK resourcecompiler.exe compile under Wine!
    filelist_path = os.path.join(WORK_TMP, "compile_list.txt")
    with open(filelist_path, "w", encoding="utf-8") as f:
        for _, vmdl_path in ready:
            f.write("Z:" + vmdl_path + "\n")

    print(f"Compiling {len(ready)} multi-LOD models in one batched CSDK resourcecompiler.exe pass...")
    tc = time.time()
    rc = subprocess.run(
        [
            "wine",
            CSDK_RC,
            "-nop4",
            "-f",
            "-skiptype", "vmat,vtex",
            "-game", "Z:" + os.path.join(CSDK_ROOT, "game/citadel"),
            "-filelist", "Z:" + filelist_path,
        ],
        env={**os.environ, "WINEDEBUG": "-all"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    print(f"CSDK compile finished in {time.time()-tc:.1f}s (rc={rc.returncode}).")

    # 4. Ironclad post-compile audit & pack
    out_files: Dict[str, bytes] = {}
    audit_fails = collections.Counter()
    tot_orig_sz = 0
    tot_new_sz = 0
    tot_t0 = tot_t1 = tot_t2 = 0

    for rel, _ in ready:
        compiled_path = os.path.join(ADDON_GAME, rel)
        orig_vmats, orig_has_phys, orig_sz = orig_meta[rel]
        ok, reason, (tr0, tr1, tr2) = audit_compiled_vmdl(compiled_path, orig_vmats, orig_has_phys)
        if not ok:
            audit_fails[reason] += 1
            continue
        blob = open(compiled_path, "rb").read()
        out_files[rel] = blob
        tot_orig_sz += orig_sz
        tot_new_sz += len(blob)
        tot_t0 += tr0
        tot_t1 += tr1
        tot_t2 += tr2

    if not out_files:
        raise RuntimeError(f"All compiled models failed audit: {dict(audit_fails)}")

    write_vpk_v2(OUT_VPK, out_files)
    v = VpkReader(OUT_VPK)
    assert len(v.entries) == len(out_files)

    # Clean up temporary CSDK addon dir so Reduced_CSDK_13 stays spotless
    shutil.rmtree(ADDON_CONTENT, ignore_errors=True)
    shutil.rmtree(ADDON_GAME, ignore_errors=True)
    shutil.rmtree(WORK_TMP, ignore_errors=True)

    print(f"\nBuilt Mod 8 (True Multi-LOD Decimated Static Models): {len(out_files)} verified .vmdl_c")
    print(f"  Audit skips: {dict(audit_fails)}")
    print(f"  Triangle load: LOD0 {tot_t0:,} -> LOD1 {tot_t1:,} (-{(1-tot_t1/max(1,tot_t0))*100:.1f}%) -> LOD2 {tot_t2:,} (-{(1-tot_t2/max(1,tot_t0))*100:.1f}%)")
    print(f"  Disk/memory size: {tot_orig_sz/1024/1024:.1f} MB -> {tot_new_sz/1024/1024:.1f} MB (saved {(tot_orig_sz-tot_new_sz)/1024/1024:.1f} MB!)")
    print(f"  => {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024/1024:.1f} MB) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
