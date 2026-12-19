#!/usr/bin/env python3
"""
Grimoire Cosmetic & UI Addon VPK Optimizer (v4 — Content-Addressed Backups + Native 1080p Crisp Skins + Addon Particle AST + QoLLock CSS)

Scans Grimoire VPKs in `citadel/addons` (and optionally `citadel/addons/.disabled`):
  1. Losslessly trims oversized BC7/BC5/BC4/DXT1/DXT5 textures with 1080p-crisp budgets
     using suffix-anchored basename semantic classification and short-axis trim-sheet floors:
       - Hero/skin albedo/color/emissive maps: 2048px max (min_short_dim=256)
       - Normal maps (`_normal`, `_nrm`, `_vmat_g_tnormal*`): 1024px max (min_short_dim=256)
       - Secondary PBR mask/rough/ao/metal/rim maps: 512px max (min_short_dim=128)
  2. Runs Mod 3's 8-pass KV3 AST particle compiler on custom addon `.vpcf_c` files
     (which otherwise sit above `citadel/perf_mods` and bypass Mod 3!).
  3. Patches Panorama CSS inside UI addons (e.g. QoLLock `pak04_dir.vpk` `base/*` & `features/*`),
     skipping `@import`-only wrappers so 100% of QoLLock stays functional.
  4. Strips accidental dev/repo bloat (`node_modules/`, `tests/`, `scripts/game_update_runs/`,
     `eslint.config.vjs_c`, top-level `scripts/*.vjs_c`).
  5. Stores untouched originals content-addressed under
     `~/deadlock-perf-mods/grimoire-orig-backups/by-sha256/<sha256>.vpk`,
     tracks applied state in `optimized-manifest.json` (100% idempotent, always
     optimizes from untouched original, never compounds), and atomically verifies
     every rebuilt VPK before replacing it.
"""

import argparse
import collections
import hashlib
import json
import os
import re
import shutil
import struct
from typing import Dict, List, Optional, Tuple

from vpk_util import VPK_SIGNATURE, VpkReader, build_vrf, parse_vrf, write_vpk_v2
from vtex_opt import trim_vtex_mips_lossless
from build_vram_texture_mod import classify_texture_role
from build_panorama_hud_mod import (
    extract_css_from_vcss,
    is_import_only_wrapper,
    is_in_match_hud,
    is_unit_status,
    is_zero_transition_target,
    patch_vcss_bytes,
)
from build_particle_perf_mod import NULL_VPCF, optimize_single_vpcf_bytes
from build_hud_3d_strip_mod import append_vcss_rule

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
ADDONS_DIR = os.path.join(os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel")), "addons")
BACKUP_DIR = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "grimoire-orig-backups")
BACKUP_SHA_DIR = os.path.join(BACKUP_DIR, "by-sha256")
MANIFEST_PATH = os.path.join(BACKUP_DIR, "optimized-manifest.json")
GRIMOIRE_META = os.path.expanduser("~/.config/grimoire/mod-metadata.json")

TOOL_VERSION = 2

CHUNK_VPK_RE = re.compile(r"_\d{3}\.vpk$", re.IGNORECASE)
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

JUNK_PREFIXES = (
    "node_modules/",
    "tests/",
    "scripts/game_update_runs/",
    "scripts/simulator/",
)
JUNK_EXACT = {
    "eslint.config.vjs_c",
    "readme.txt",
}


QOL_CSS_COLLAPSE_RULES = {
    "panorama/styles/base/citadel_hud_active_player_stats.vcss_c": (
        "\n.stat_fx, #WeaponSpikeStatFX, #SpiritSpikeStatFX, #VitalitySpikeStatFX, "
        "#WeaponMaxStatFX, #SpiritMaxStatFX, #VitalityMaxStatFX { visibility: collapse; }\n"
    ),
    "panorama/styles/base/citadel_hud_top_bar.vcss_c": (
        "\n.has_killstreak #KillStreakParticlePanel, #KillStreakParticlePanel { visibility: collapse; }\n"
    ),
    "panorama/styles/base/citadel_hud_hero_shop.vcss_c": (
        "\n.hero_scene_panel_visible #HeroScenePanel, #HeroScenePanel { visibility: collapse; }\n"
    ),
    "panorama/styles/features/ql_feat_native_citadel_hud_hero_shop.vcss_c": (
        "\n.hero_scene_panel_visible #HeroScenePanel, #HeroScenePanel { visibility: collapse; }\n"
    ),
}


VJS_POLLER_REPLACEMENTS = {
    "panorama/scripts/manifests/ql_compass/manifest.vjs_c": [
        ("const COMPASS_INTERVAL_SEC = 0.05;", "const COMPASS_INTERVAL_SEC = 0.08;"),
    ],
    "panorama/scripts/manifests/ql_healthbar/variants/mc.vjs_c": [
        ("const MC_TICK_INTERVAL_MS = 50;", "const MC_TICK_INTERVAL_MS = 100;"),
        ("const MC_JIGGLE_INTERVAL_S = 0.05;", "const MC_JIGGLE_INTERVAL_S = 0.12;"),
        ("const MC_BLINK_INTERVAL_S = 0.1;", "const MC_BLINK_INTERVAL_S = 0.2;"),
    ],
    "panorama/scripts/manifests/ql_item_mirror/data.vjs_c": [
        ("const ITEM_MIRROR_RENDER_INTERVAL_MS_ACTIVE = 50;", "const ITEM_MIRROR_RENDER_INTERVAL_MS_ACTIVE = 100;"),
        ("const ITEM_MIRROR_RENDER_INTERVAL_MS_IDLE = 120;", "const ITEM_MIRROR_RENDER_INTERVAL_MS_IDLE = 250;"),
        ("const ITEM_MIRROR_TEXT_PROBE_INTERVAL_MS = 80;", "const ITEM_MIRROR_TEXT_PROBE_INTERVAL_MS = 150;"),
    ],
    "panorama/scripts/manifests/ql_reload_cooldown/manifest.vjs_c": [
        ("const ACTIVE_SECONDS = 0.05;", "const ACTIVE_SECONDS = 0.10;"),
    ],
    "panorama/scripts/features/ql_feat_showrank_card.vjs_c": [
        ("$.Schedule(0.1, watchProbeMenu);", "$.Schedule(0.25, watchProbeMenu);"),
    ],
    "panorama/scripts/hud_quickbuy_total_summary.vjs_c": [
        ("const ACTIVE_POLL_SECONDS = 0.1;", "const ACTIVE_POLL_SECONDS = 0.25;"),
        ("const EVENT_REFRESH_SECONDS = 0.05;", "const EVENT_REFRESH_SECONDS = 0.10;"),
    ],
    "panorama/scripts/ql_update_checker.vjs_c": [
        ("var POLL_INTERVAL_SEC = 0.10;", "var POLL_INTERVAL_SEC = 0.50;"),
    ],
}


def patch_vjs_pollers(rel: str, raw: bytes) -> Optional[bytes]:
    repls = VJS_POLLER_REPLACEMENTS.get(rel)
    if not repls:
        return None
    hver, ver, _, blocks, tail = parse_vrf(raw)
    if tail:
        return None
    changed = False
    new_blocks = []
    for bt, bd in blocks:
        if bt == b"DATA":
            txt = bd.decode("utf-8", errors="strict")
            for old, new in repls:
                if old in txt:
                    txt = txt.replace(old, new)
                    changed = True
            new_blocks.append((bt, txt.encode("utf-8")))
        else:
            new_blocks.append((bt, bd))
    if not changed:
        return None
    rebuilt = build_vrf(hver, ver, new_blocks)
    # Round-trip sanity check
    rhver, rver, _, rblocks, rtail = parse_vrf(rebuilt)
    assert rhver == hver and rver == ver and not rtail
    next(b for t, b in rblocks if t == b"DATA").decode("utf-8", errors="strict")
    return rebuilt


def is_dev_junk(rel: str) -> bool:
    low = rel.lower()
    if low in JUNK_EXACT:
        return True
    if low.startswith(JUNK_PREFIXES):
        return True
    # Top-level `scripts/*.vjs_c` are Node dev scripts compiled into QoLLock by mistake;
    # real Panorama JS lives under `panorama/scripts/`, real game data is `.vdata_c`/`.txt`.
    if low.startswith("scripts/") and low.count("/") == 1 and low.endswith(".vjs_c"):
        return True
    return False


def find_vpks(include_disabled: bool = False) -> List[str]:
    paths: List[str] = []
    if os.path.isdir(ADDONS_DIR):
        for fn in sorted(os.listdir(ADDONS_DIR)):
            if fn.endswith(".vpk") and not CHUNK_VPK_RE.search(fn):
                paths.append(os.path.join(ADDONS_DIR, fn))
    disabled = os.path.join(ADDONS_DIR, ".disabled")
    if include_disabled and os.path.isdir(disabled):
        for fn in sorted(os.listdir(disabled)):
            if fn.endswith(".vpk") and not CHUNK_VPK_RE.search(fn):
                paths.append(os.path.join(disabled, fn))
    return paths


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _is_valid_vpk_file(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            hdr = f.read(4)
        return len(hdr) == 4 and struct.unpack("<I", hdr)[0] == VPK_SIGNATURE
    except OSError:
        return False


def _atomic_copy(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    tmp_dst = dst + ".tmp"
    shutil.copy2(src, tmp_dst)
    os.replace(tmp_dst, dst)


def _load_grimoire_meta() -> Dict[str, dict]:
    if not os.path.isfile(GRIMOIRE_META):
        return {}
    try:
        with open(GRIMOIRE_META, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_manifest() -> Dict[str, dict]:
    if not os.path.isfile(MANIFEST_PATH):
        return {}
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_manifest(manifest: Dict[str, dict]) -> None:
    os.makedirs(os.path.dirname(MANIFEST_PATH), exist_ok=True)
    tmp_path = MANIFEST_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_path, MANIFEST_PATH)


def _ensure_sha_backup(src_path: str, sha: str, sha_backups: Dict[str, str]) -> str:
    os.makedirs(BACKUP_SHA_DIR, exist_ok=True)
    dst = os.path.join(BACKUP_SHA_DIR, f"{sha}.vpk")
    if not os.path.isfile(dst):
        _atomic_copy(src_path, dst)
    sha_backups[sha] = dst
    return dst


def migrate_legacy_backups(dry_run: bool = False) -> Dict[str, str]:
    """
    Index all content-addressed backups under `by-sha256/<sha256>.vpk` and migrate
    any legacy backups in `BACKUP_DIR` (top-level `*.vpk`, `.disabled/*.vpk`, and
    valid `*.vpk.stale-*` archives) into `by-sha256/<sha256>.vpk` via hardlink/copy.
    When `dry_run=True`, performs a read-only discovery scan without writing to disk.
    """
    sha_map: Dict[str, str] = {}

    if os.path.isdir(BACKUP_SHA_DIR):
        for fn in sorted(os.listdir(BACKUP_SHA_DIR)):
            if not fn.endswith(".vpk"):
                continue
            full = os.path.join(BACKUP_SHA_DIR, fn)
            if not os.path.isfile(full):
                continue
            stem = fn[:-4].lower()
            if SHA256_HEX_RE.match(stem):
                sha_map[stem] = full

    if not os.path.isdir(BACKUP_DIR):
        return sha_map

    if not dry_run:
        os.makedirs(BACKUP_SHA_DIR, exist_ok=True)

    sha_dir_abs = os.path.abspath(BACKUP_SHA_DIR)
    for root, dirs, files in os.walk(BACKUP_DIR):
        # Never recurse into by-sha256/
        dirs[:] = [d for d in sorted(dirs) if os.path.abspath(os.path.join(root, d)) != sha_dir_abs]
        for fn in sorted(files):
            if fn == os.path.basename(MANIFEST_PATH):
                continue
            is_legacy_vpk = fn.endswith(".vpk") or ".vpk.stale-" in fn
            if not is_legacy_vpk:
                continue
            if CHUNK_VPK_RE.search(fn):
                continue
            src = os.path.join(root, fn)
            if not os.path.isfile(src) or not _is_valid_vpk_file(src):
                continue
            sha = _file_sha256(src)
            if sha in sha_map:
                continue
            if dry_run:
                sha_map[sha] = src
            else:
                dst = os.path.join(BACKUP_SHA_DIR, f"{sha}.vpk")
                if not os.path.exists(dst):
                    try:
                        os.link(src, dst)
                    except OSError:
                        _atomic_copy(src, dst)
                    rel = os.path.relpath(src, BACKUP_DIR)
                    print(f"  [migrated backup] {rel} -> by-sha256/{sha[:12]}.vpk")
                sha_map[sha] = dst

    return sha_map


def optimize_one_vpk(
    vpk_path: str,
    apply: bool,
    albedo_max: int,
    normal_max: int,
    mask_max: int,
    strip_junk: bool,
    null_vpcf_bytes: Optional[bytes],
    meta: Optional[Dict[str, dict]] = None,
    manifest: Optional[Dict[str, dict]] = None,
    sha_backups: Optional[Dict[str, str]] = None,
) -> Tuple[int, int, int, int, int]:
    if meta is None:
        meta = _load_grimoire_meta()
    if manifest is None:
        manifest = _load_manifest()
    if sha_backups is None:
        sha_backups = migrate_legacy_backups(dry_run=(not apply))

    slot_key = os.path.relpath(vpk_path, ADDONS_DIR)
    slot_name = os.path.basename(vpk_path)
    try:
        cur_sha = _file_sha256(vpk_path)
    except OSError as e:
        print(f"  [skip unreadable] {slot_key}: {e}")
        return 0, 0, 0, 0, 0

    m = meta.get(slot_name)
    orig_sha = m.get("sha256") if isinstance(m, dict) and m.get("sha256") else None
    man_entry = manifest.get(slot_key) if isinstance(manifest.get(slot_key), dict) else None

    # 1. Idempotency check: skip if already optimized from this exact original at current TOOL_VERSION
    if man_entry is not None and man_entry.get("tool_version") == TOOL_VERSION:
        if cur_sha == man_entry.get("opt_sha256"):
            if orig_sha is None or man_entry.get("orig_sha256") == orig_sha:
                print(f"  [up-to-date] {slot_key:22s} (tool v{TOOL_VERSION}, skipped)")
                return 0, 0, 0, 0, 0

    # 2. Resolve untouched original source (always optimize from original; NEVER compound!)
    known_opt_shas = {
        v.get("opt_sha256")
        for v in manifest.values()
        if isinstance(v, dict) and v.get("opt_sha256")
    }
    source_path: str
    resolved_orig_sha: str
    needs_backup = False

    if orig_sha is not None:
        if orig_sha in sha_backups:
            source_path = sha_backups[orig_sha]
            resolved_orig_sha = orig_sha
        elif cur_sha == orig_sha:
            source_path = vpk_path
            resolved_orig_sha = orig_sha
            needs_backup = True
        else:
            print(
                f"  [warn skip] {slot_key:22s} on-disk SHA {cur_sha[:12]} != Grimoire orig {orig_sha[:12]} "
                f"and no original backup found; refusing to re-optimize"
            )
            return 0, 0, 0, 0, 0
    else:
        if (
            man_entry is not None
            and man_entry.get("orig_sha256")
            and man_entry["orig_sha256"] in sha_backups
            and cur_sha == man_entry.get("opt_sha256")
        ):
            resolved_orig_sha = man_entry["orig_sha256"]
            source_path = sha_backups[resolved_orig_sha]
        elif cur_sha in known_opt_shas:
            print(
                f"  [warn skip] {slot_key:22s} matches previously optimized SHA {cur_sha[:12]} "
                f"with no original backup found; refusing to compound-optimize"
            )
            return 0, 0, 0, 0, 0
        else:
            source_path = vpk_path
            resolved_orig_sha = cur_sha
            needs_backup = cur_sha not in sha_backups

    try:
        reader = VpkReader(source_path)
    except Exception as e:
        print(f"  [skip unreadable] {slot_key}: {e}")
        return 0, 0, 0, 0, 0

    # VIS-10: Detect multi-chunk VPKs and skip instead of corrupting via inline single-file write_vpk_v2
    if any(entry[1] != 0x7FFF for entry in reader.entries.values()):
        print(f"  [skip multi-chunk] {slot_key:22s} multi-chunk VPK archive not supported for inline rewrite")
        return 0, 0, 0, 0, 0

    tex_changed = 0
    css_changed = 0
    vpcf_changed = 0
    junk_dropped = 0
    orig_sum = 0
    new_sum = 0
    rebuilt_files: Dict[str, bytes] = {}
    pstats = collections.Counter()

    for rel in reader.entries:
        raw = reader.read_file(rel)
        orig_sum += len(raw)

        if strip_junk and is_dev_junk(rel):
            junk_dropped += 1
            continue

        if rel.startswith("panorama/styles/") and rel.endswith(".vcss_c"):
            try:
                css_preview = extract_css_from_vcss(raw)
                if not is_import_only_wrapper(css_preview):
                    patched, st = patch_vcss_bytes(
                        raw,
                        rel=rel,
                        strip_shadows=is_in_match_hud(rel),
                        zero_transitions=is_zero_transition_target(rel),
                        unit_status_mode=is_unit_status(rel),
                    )
                    extra_collapse = QOL_CSS_COLLAPSE_RULES.get(rel)
                    if extra_collapse and extra_collapse.strip() not in extract_css_from_vcss(patched):
                        patched = append_vcss_rule(patched, extra_collapse)
                        st["hud_3d_collapse"] = 1
                    if sum(st.values()) > 0 and patched != raw:
                        rebuilt_files[rel] = patched
                        new_sum += len(patched)
                        css_changed += 1
                        continue
            except Exception:
                pass

        if rel.startswith("panorama/scripts/") and rel.endswith(".vjs_c"):
            try:
                patched_js = patch_vjs_pollers(rel, raw)
                if patched_js is not None and patched_js != raw:
                    rebuilt_files[rel] = patched_js
                    new_sum += len(patched_js)
                    css_changed += 1
                    continue
            except Exception:
                pass

        if null_vpcf_bytes is not None and rel.endswith(".vpcf_c"):
            opt_p = optimize_single_vpcf_bytes(rel, raw, null_vpcf_bytes, stats=pstats)
            if opt_p is not None and opt_p != raw:
                rebuilt_files[rel] = opt_p
                new_sum += len(opt_p)
                vpcf_changed += 1
                continue

        if rel.endswith(".vtex_c") and len(raw) >= 400_000:
            role = classify_texture_role(rel)
            if role == "mask":
                target_dim = mask_max
                min_short = 128
            elif role == "normal":
                target_dim = normal_max
                min_short = 256
            else:
                target_dim = albedo_max
                min_short = 256
            res = trim_vtex_mips_lossless(raw, max_dim=target_dim, min_short_dim=min_short)
            if res is not None:
                new_bytes = res[0] if isinstance(res, tuple) else res
                if new_bytes != raw:
                    rebuilt_files[rel] = new_bytes
                    new_sum += len(new_bytes)
                    tex_changed += 1
                    continue

        rebuilt_files[rel] = raw
        new_sum += len(raw)

    from_backup_note = f" [from orig {resolved_orig_sha[:12]}]" if source_path != vpk_path else ""

    if tex_changed > 0 or css_changed > 0 or vpcf_changed > 0 or junk_dropped > 0:
        saved_mb = (orig_sum - new_sum) / 1024 / 1024
        print(
            f"  {'[OPTIMIZED]' if apply else '[WOULD OPT]'} "
            f"{slot_key:22s} "
            f"{tex_changed:3d} tex, {vpcf_changed:3d} vpcf, {css_changed:3d} css, {junk_dropped:4d} junk | "
            f"{orig_sum/1024/1024:5.1f} -> {new_sum/1024/1024:5.1f} MB "
            f"(save {saved_mb:5.1f} MB){from_backup_note}"
        )
        if apply:
            if needs_backup:
                _ensure_sha_backup(vpk_path, resolved_orig_sha, sha_backups)
            tmp_vpk = vpk_path + ".opt.tmp"
            try:
                write_vpk_v2(tmp_vpk, rebuilt_files)
                v = VpkReader(tmp_vpk)
                assert len(v.entries) == len(rebuilt_files)
                os.replace(tmp_vpk, vpk_path)
            except Exception:
                if os.path.exists(tmp_vpk):
                    try:
                        os.remove(tmp_vpk)
                    except OSError:
                        pass
                raise
            opt_sha = _file_sha256(vpk_path)
            manifest[slot_key] = {
                "orig_sha256": resolved_orig_sha,
                "opt_sha256": opt_sha,
                "tool_version": TOOL_VERSION,
            }
            _save_manifest(manifest)
    elif source_path != vpk_path and cur_sha != resolved_orig_sha:
        # On-disk VPK was previously modified, but current rules make 0 changes against untouched original -> heal it!
        print(f"  {'[HEALED]' if apply else '[WOULD HEAL]'} {slot_key:22s} restoring untouched original {resolved_orig_sha[:12]}")
        if apply:
            _atomic_copy(source_path, vpk_path)
            manifest.pop(slot_key, None)
            _save_manifest(manifest)

    return tex_changed, vpcf_changed, junk_dropped, orig_sum, new_sum


def restore_backups(include_disabled: bool = False) -> None:
    if not os.path.isdir(BACKUP_DIR):
        print("No Grimoire backup directory found.")
        return
    migrate_legacy_backups(dry_run=False)
    meta = _load_grimoire_meta()
    manifest = _load_manifest()
    vpks = find_vpks(include_disabled=include_disabled)

    restored = 0
    already_orig = 0
    skipped = 0
    manifest_changed = False

    for dst in vpks:
        slot_key = os.path.relpath(dst, ADDONS_DIR)
        slot_name = os.path.basename(dst)
        m = meta.get(slot_name)
        orig_sha = m.get("sha256") if isinstance(m, dict) and m.get("sha256") else None
        if not orig_sha:
            man_entry = manifest.get(slot_key)
            if isinstance(man_entry, dict) and man_entry.get("orig_sha256"):
                orig_sha = man_entry["orig_sha256"]
        if not orig_sha:
            skipped += 1
            continue

        src = os.path.join(BACKUP_SHA_DIR, f"{orig_sha}.vpk")
        if not os.path.isfile(src):
            print(f"  [missing backup] {slot_key} (orig {orig_sha[:12]} not in by-sha256/)")
            skipped += 1
            continue

        if _file_sha256(dst) == orig_sha:
            already_orig += 1
            if slot_key in manifest:
                manifest.pop(slot_key, None)
                manifest_changed = True
            continue

        tmp_dst = dst + ".restore.tmp"
        try:
            shutil.copy2(src, tmp_dst)
            if _file_sha256(tmp_dst) != orig_sha:
                raise RuntimeError(f"Backup SHA mismatch while restoring {slot_key}")
            os.replace(tmp_dst, dst)
        except Exception:
            if os.path.exists(tmp_dst):
                try:
                    os.remove(tmp_dst)
                except OSError:
                    pass
            raise

        if slot_key in manifest:
            manifest.pop(slot_key, None)
            manifest_changed = True
        print(f"  [restored] {slot_key} <- by-sha256/{orig_sha[:12]}.vpk")
        restored += 1

    if manifest_changed:
        _save_manifest(manifest)

    print(
        f"Restored {restored} original VPKs "
        f"({already_orig} already original, {skipped} skipped/no backup)."
    )


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Losslessly optimize textures & strip dev junk in Grimoire Deadlock addon VPKs"
    )
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Report savings without modifying any VPK")
    mode.add_argument("--apply", action="store_true", help="Backup originals and optimize VPKs in-place")
    mode.add_argument("--restore", action="store_true", help="Restore original VPKs from backup")
    ap.add_argument("--include-disabled", action="store_true", help="Also process addons/.disabled/*.vpk")
    ap.add_argument("--no-strip-junk", action="store_true", help="Skip stripping node_modules/tests/dev scripts")
    ap.add_argument("--albedo-max", type=int, default=2048, help="Max dim for color/albedo maps (default: 2048)")
    ap.add_argument("--normal-max", type=int, default=1024, help="Max dim for normal maps (default: 1024)")
    ap.add_argument("--mask-max", type=int, default=512, help="Max dim for rough/rim/mask/ao maps (default: 512)")
    args = ap.parse_args()

    if args.restore:
        restore_backups(include_disabled=args.include_disabled)
        return

    meta = _load_grimoire_meta()
    manifest = _load_manifest()
    sha_backups = migrate_legacy_backups(dry_run=(not args.apply))

    vanilla = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    null_vpcf_bytes = vanilla.read_file(NULL_VPCF) if NULL_VPCF in vanilla.entries else None

    vpks = find_vpks(include_disabled=args.include_disabled)
    tot_tex = tot_vpcf = tot_junk = tot_orig = tot_new = 0
    for p in vpks:
        tc, vc, jd, o, n = optimize_one_vpk(
            p,
            apply=args.apply,
            albedo_max=args.albedo_max,
            normal_max=args.normal_max,
            mask_max=args.mask_max,
            strip_junk=(not args.no_strip_junk),
            null_vpcf_bytes=null_vpcf_bytes,
            meta=meta,
            manifest=manifest,
            sha_backups=sha_backups,
        )
        tot_tex += tc
        tot_vpcf += vc
        tot_junk += jd
        tot_orig += o
        tot_new += n

    print(
        f"\nSummary ({'APPLIED' if args.apply else 'DRY-RUN'}): "
        f"{len(vpks)} VPKs scanned, {tot_tex} textures trimmed, {tot_vpcf} addon particles optimized, "
        f"{tot_junk} dev-junk files stripped | "
        f"{tot_orig/1024/1024:.1f} MB -> {tot_new/1024/1024:.1f} MB "
        f"(saved {(tot_orig-tot_new)/1024/1024:.1f} MB)"
    )


if __name__ == "__main__":
    main()
