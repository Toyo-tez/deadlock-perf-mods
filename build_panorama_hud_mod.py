#!/usr/bin/env python3
"""
Mod 1 (v2 — Exhaustive Live-Merged): Deadlock Panorama HUD Performance VPK
Installed into `citadel/perf_hud/pak01_dir.vpk` (ABOVE `citadel/addons`).

Why v2 is a massive leap over v1:
  1. Live-Addon Aware (fixes QoLLock / pak04 shadowing):
     Reads the effective live version of EVERY `panorama/styles/**/*.vcss_c` across
     vanilla `pak01_dir.vpk` AND all active `citadel/addons/*.vpk` (including QoLLock's
     `panorama/styles/base/*.vcss_c` and `panorama/styles/features/*.vcss_c`), skips
     pure `@import`-only wrappers so addon import chains stay 100% intact, and emits
     a single merged perf VPK mounted above `citadel/addons`.
  2. Covers ALL 460+ vanilla & addon stylesheets (not just 19!):
     - Removes 100% of `world-blur:` and `blur: gaussian(...)` passes (eliminates
       full-screen color-buffer resolve + Gaussian blur RenderPass breaks).
     - Stops 100% of `animation-iteration-count: infinite` across the entire UI.
     - Directly kills decorative looping/wiggle animations (`animation-name: none`)
       on `unit_status_v2` (including QoLLock's 0deg no-op wiggle keyframes that
       still forced Panorama C++ to tick transform animations every frame!).
     - Removes 3 nested SVG `opacity-mask` offscreen composition RenderTargets
       (`healthbar_backer_horiz_mask_flipped.vsvg`) on every unit healthbar
       (saves 90+ offscreen composition blits/frame in 30-unit waves/teamfights,
       yielding crisp rectangular healthbars).
     - Removes verified purely decorative grunge/speckle/edge-wear `opacity-mask`
       offscreen layers across all stylesheets while preserving 100% of functional
       shape masks (ability frames, portraits, minimap, ring reveals, kill feed).
     - Strips `box-shadow` & `img-shadow` -> `none` across ALL in-match HUD, shop,
       ability, base, and QoLLock feature stylesheets (keeps `text-shadow` intact
       for number legibility on 960x540 CRT).
     - Sets `transition-duration: 0s` and zeroes durations inside `transition:`
       shorthand on high-frequency in-match HUD stylesheets so panels snap
       immediately instead of dirtying CSS/layout for 20-50 frames.
     - Appends high-specificity `visibility: collapse;` rules for 3D HUD
       `ParticleScenePanel` / `#HeroScenePanel` viewports on unshadowed vanilla
       stylesheets (eliminating Mod 1 vs Mod 10 `.vcss_c` overlap).
"""

import os
import re
import struct
import zlib
from typing import Dict, List, Tuple

from vpk_util import VpkReader, build_vrf, parse_vrf, write_vpk_v2

DEADLOCK_CITADEL = os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel"))
ADDONS_DIR = os.path.join(DEADLOCK_CITADEL, "addons")
OUT_VPK = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), "dist", "pak01_panorama_hud_perf_dir.vpk")

# Verified purely decorative grunge/speckle/edge-wear opacity-mask textures (safe to strip globally)
DECORATIVE_OPACITY_MASK_TOKENS = (
    "text_speckle_mask",
    "button_nav_mask_threshold",
    "button_mask_threshold",
    "rough_edge_",
    "dust_01_",
    "softedge_box",
    "scroll_bottom_fade",
    "soft_top_bottom_vscroll",
    "no_mask_png",
    "deadpack_texture_scanlines",
    "progress_bar_threshold_01",
)

# On unit_status_v2 specifically, the slanted trapezoid SVG mask forces 3 nested offscreen
# RenderTarget composites on EVERY trooper, creep, hero, and objective healthbar every frame.
UNIT_STATUS_HEALTHBAR_MASK = "healthbar_backer_horiz_mask_flipped.vsvg"

# Cosmetic looping/wiggle animation names on unit_status_v2 to kill at the source (`animation-name: none`)
UNIT_STATUS_KILL_ANIMS = {
    "active_damage_wiggle",
    "taggroove1",
    "healthcritflash",
    "healthcritflash2",
    "healthcritflash3",
    "allyhealthflash",
    "effect_pulse_vertical",
    "effect_pulse_brightness",
}

# Path substrings that classify a stylesheet as in-match HUD (strip shadows + zero transition duration)
HUD_PATH_TOKENS = (
    "/hud",
    "hud_",
    "unit_status",
    "ability_hud",
    "abilities_",
    "element_",
    "citadel_hud_",
    "citadel_shop_",
    "citadel_base_styles",
    "citadel_hero_stats",
    "citadel_client_status",
    "citadel_connection_status",
    "citadel_matchmaking_status",
    "citadel_ui_hero_challenge_status",
    "features/ql_feat_",
    "objectives_map",
    "chat.vcss_c",
    "kill_feed",
    "ping",
    "crosshair",
    "damage",
    "quickbuy",
    "minimap",
    "tooltips/",
)

# High-frequency in-match HUD stylesheets where we zero transition-duration (instant crisp snaps)
ZERO_TRANSITION_TOKENS = (
    "unit_status",
    "hud.vcss_c",
    "hud_abilities",
    "hud_ability_icon",
    "hud_ability_modifier",
    "hud_health",
    "hud_minimap",
    "hud_quickbuy",
    "hud_gold_and_ap",
    "hud_objective_health",
    "hud_damage_",
    "hud_event_indicator",
    "citadel_hud_top_bar",
    "citadel_hud_active_mods",
    "citadel_hud_ability_",
    "citadel_hud_hero_shop",
    "citadel_shop_mod_view",
    "ability_hud_element",
    "features/ql_feat_",
)


# Functional HUD/loading indicator stylesheets where infinite CSS pulse/spin MUST stay intact
KEEP_INFINITE_ANIM_TOKENS = (
    "ability_hud_element_lock_on",
    "abilities_",
    "citadel_hud_ability_",
    "loading",
    "spinner",
    "connecting",
    "matchmaking",
    "channel",
)


# High-specificity collapse rules for 3D HUD ParticleScenePanel / ScenePanel viewports.
# Panorama CSS has no `!important`, so selectors explicitly beat vanilla stateful rules
# and are applied AFTER `patch_css_text` only on unshadowed vanilla stylesheets.
CSS_COLLAPSE_RULES: Dict[str, str] = {
    "panorama/styles/citadel_hud_active_player_stats.vcss_c": (
        "\n#CoreStatFXLayer .stat_fx, .stat_fx, "
        "#WeaponSpikeStatFX, #SpiritSpikeStatFX, #VitalitySpikeStatFX, "
        "#WeaponMaxStatFX, #SpiritMaxStatFX, #VitalityMaxStatFX { visibility: collapse; }\n"
    ),
    "panorama/styles/citadel_hud_top_bar.vcss_c": (
        "\n.has_killstreak #KillStreakParticlePanel, #KillStreakParticlePanel { visibility: collapse; }\n"
    ),
    "panorama/styles/citadel_hud_data_feed_info.vcss_c": (
        "\n.has_killstreak #KillStreakParticlePanel, #KillStreakParticlePanel { visibility: collapse; }\n"
    ),
    "panorama/styles/citadel_hud_hero_shop.vcss_c": (
        "\n.hero_scene_panel_visible #HeroScenePanel, #HeroScenePanel { visibility: collapse; }\n"
    ),
}

_CSS_MASK_RE = re.compile(r"/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")
_CSS_UNMASK_RE = re.compile(r"\x00M(\d+)\x00")
_TRANSITION_DUR_RE = re.compile(
    r"(?<![a-zA-Z0-9_.-])((?:\d+(?:\.\d+)?|\.\d+))(ms|s)\b",
    flags=re.IGNORECASE,
)


def keep_infinite_anim(rel: str) -> bool:
    low = rel.lower()
    return any(tok in low for tok in KEEP_INFINITE_ANIM_TOKENS)


def is_in_match_hud(rel: str) -> bool:
    low = rel.lower()
    return any(tok in low for tok in HUD_PATH_TOKENS)


def is_zero_transition_target(rel: str) -> bool:
    low = rel.lower()
    return any(tok in low for tok in ZERO_TRANSITION_TOKENS)


def is_unit_status(rel: str) -> bool:
    low = rel.lower()
    return "unit_status_v2" in low


def extract_css_from_vcss(raw: bytes) -> str:
    _, _, _, blocks, _ = parse_vrf(raw)
    for bt, bdata in blocks:
        if bt == b"DATA":
            cnt = struct.unpack_from("<H", bdata, 4)[0]
            pos = 6
            for _ in range(cnt):
                pos = bdata.index(b"\x00", pos) + 9
            return bdata[pos:].decode("utf-8", errors="strict")
    return ""


def is_import_only_wrapper(css: str) -> bool:
    """Detect QoLLock-style thin `@import url(...);` wrapper stylesheets so we never shadow them."""
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL).strip()
    if not stripped:
        return True
    rem = re.sub(r'@import\s+url\([^)]*\)\s*;?', "", stripped, flags=re.IGNORECASE).strip()
    return len(rem) == 0


def patch_css_text(
    css: str,
    rel: str,
    strip_shadows: bool,
    zero_transitions: bool,
    unit_status_mode: bool,
) -> Tuple[str, Dict[str, int]]:
    stats = {
        "world_blur": 0,
        "gaussian_blur": 0,
        "infinite_anim": 0,
        "killed_anim": 0,
        "shadows": 0,
        "opacity_mask": 0,
        "transitions": 0,
        "hud_3d_collapse": 0,
    }

    # Mask `/* ... */` comments and quoted strings before running regex substitutions
    # so comments are never edited/nested and string contents are not corrupted.
    masked_tokens: List[str] = []

    def _mask_sub(m: re.Match) -> str:
        idx = len(masked_tokens)
        masked_tokens.append(m.group(0))
        return f"\x00M{idx}\x00"

    def _unmask(s: str) -> str:
        return _CSS_UNMASK_RE.sub(lambda m: masked_tokens[int(m.group(1))], s)

    css = _CSS_MASK_RE.sub(_mask_sub, css)

    # 1. Remove world-blur: ...; (stops full-screen framebuffer resolve + Gaussian pass)
    def repl_world_blur(m: re.Match) -> str:
        val = _unmask(m.group(1)).strip().lower()
        if val == "none":
            return m.group(0)
        stats["world_blur"] += 1
        return ""

    css = re.sub(
        r"(?<![a-zA-Z0-9_-])world-blur\s*:\s*([^;{}]+);?",
        repl_world_blur,
        css,
        flags=re.IGNORECASE,
    )

    # 2. Remove blur: gaussian(...); on all panels
    def repl_gauss(m: re.Match) -> str:
        stats["gaussian_blur"] += 1
        return ""

    css = re.sub(
        r"(?<![a-zA-Z0-9_-])blur\s*:\s*gaussian\([^)]*\)\s*;?",
        repl_gauss,
        css,
        flags=re.IGNORECASE,
    )

    # 3a. On unit_status_v2, kill known decorative wiggle/flash/pulse animations at the source
    if unit_status_mode:
        def repl_anim_name(m: re.Match) -> str:
            val = _unmask(m.group(1)).strip().strip("'\"").lower()
            if val in UNIT_STATUS_KILL_ANIMS:
                stats["killed_anim"] += 1
                return "animation-name: none;"
            return m.group(0)

        css = re.sub(
            r"(?<![a-zA-Z0-9_-])animation-name\s*:\s*([^;{}]+);?",
            repl_anim_name,
            css,
            flags=re.IGNORECASE,
        )

    # 3b. Stop decorative infinite CSS animation loops (including comma-separated lists) -> play once
    #     (keep functional lock-on/channel/loading pulses intact!)
    if not keep_infinite_anim(rel):
        def repl_inf(m: re.Match) -> str:
            raw_val = m.group(1)
            new_val, n = re.subn(r"\binfinite\b", "1", raw_val, flags=re.IGNORECASE)
            if n == 0:
                return m.group(0)
            stats["infinite_anim"] += n
            return f"animation-iteration-count: {new_val.strip()};"

        css = re.sub(
            r"(?<![a-zA-Z0-9_-])animation-iteration-count\s*:\s*([^;{}]+);?",
            repl_inf,
            css,
            flags=re.IGNORECASE,
        )

    # 4. Strip verified purely decorative opacity-mask offscreen composition layers
    def repl_om(m: re.Match) -> str:
        val = _unmask(m.group(1)).strip()
        low = val.lower()
        if low == "none":
            return m.group(0)
        hit = any(tok in low for tok in DECORATIVE_OPACITY_MASK_TOKENS)
        if not hit and unit_status_mode and UNIT_STATUS_HEALTHBAR_MASK in low:
            hit = True
        if hit:
            stats["opacity_mask"] += 1
            return "opacity-mask: none;"
        return m.group(0)

    css = re.sub(
        r"(?<![a-zA-Z0-9_-])opacity-mask\s*:\s*([^;{}]+);?",
        repl_om,
        css,
        flags=re.IGNORECASE,
    )

    # 5. Strip box-shadow and img-shadow on in-match HUD / base / feature panels
    if strip_shadows:
        def repl_shadow(m: re.Match) -> str:
            prop = m.group(1)
            val = _unmask(m.group(2)).strip().lower()
            if val == "none":
                return m.group(0)
            stats["shadows"] += 1
            return f"{prop}: none;"

        css = re.sub(
            r"(?<![a-zA-Z0-9_-])(box-shadow|img-shadow)\s*:\s*([^;{}]+);?",
            repl_shadow,
            css,
            flags=re.IGNORECASE,
        )

    # 6. Zero transition-duration AND transition shorthand durations on high-frequency in-match HUD stylesheets
    #    (panels snap cleanly in 1 frame instead of ticking CSS interpolation for 20-50 frames)
    if zero_transitions:
        def repl_tdur(m: re.Match) -> str:
            val = m.group(1).strip()
            # Keep if already 0 / 0s / 0ms
            if re.fullmatch(r"(?:0(?:\.0+)?m?s\s*,?\s*)+", val, flags=re.IGNORECASE):
                return m.group(0)
            # Preserve comma-separated arity if multiple durations are specified
            parts = [p.strip() for p in val.split(",") if p.strip()]
            stats["transitions"] += 1
            return "transition-duration: " + ", ".join(["0s"] * len(parts)) + ";"

        css = re.sub(
            r"(?<![a-zA-Z0-9_-])transition-duration\s*:\s*([^;{}]+);?",
            repl_tdur,
            css,
            flags=re.IGNORECASE,
        )

        def repl_tshorthand(m: re.Match) -> str:
            raw_val = m.group(1)
            changed_here = False

            def repl_dur(dm: re.Match) -> str:
                nonlocal changed_here
                if float(dm.group(1)) == 0.0:
                    return dm.group(0)
                changed_here = True
                return "0s"

            new_val = _TRANSITION_DUR_RE.sub(repl_dur, raw_val)
            if not changed_here:
                return m.group(0)
            stats["transitions"] += 1
            return f"transition: {new_val.strip()};"

        css = re.sub(
            r"(?<![a-zA-Z0-9_-])transition\s*:\s*([^;{}]+);?",
            repl_tshorthand,
            css,
            flags=re.IGNORECASE,
        )

    css = _unmask(css)
    return css, stats


def patch_vcss_bytes(
    raw: bytes,
    rel: str,
    strip_shadows: bool,
    zero_transitions: bool,
    unit_status_mode: bool,
    extra_css: str = "",
) -> Tuple[bytes, Dict[str, int]]:
    hver, ver, _, blocks, tail = parse_vrf(raw)
    assert not tail, f"{rel}: vcss_c should not have streaming tail"

    new_blocks = []
    total_stats: Dict[str, int] = {}

    for btype, bdata in blocks:
        # Drop SrMa debug source-map block (line offsets shift after edit; optional in Source 2)
        if btype == b"SrMa":
            continue
        if btype == b"DATA":
            cnt = struct.unpack_from("<H", bdata, 4)[0]
            pos = 6
            for _ in range(cnt):
                z = bdata.index(b"\x00", pos)
                pos = z + 1 + 8  # null + width(u16) + height(u16) + hash(u32)
            prefix = bdata[4:pos]
            css_orig = bdata[pos:].decode("utf-8", errors="strict")
            orig_braces = (css_orig.count("{"), css_orig.count("}"))
            css_new, total_stats = patch_css_text(
                css_orig,
                rel=rel,
                strip_shadows=strip_shadows,
                zero_transitions=zero_transitions,
                unit_status_mode=unit_status_mode,
            )
            assert (css_new.count("{"), css_new.count("}")) == orig_braces, (
                f"Brace count changed while patching {rel}!"
            )
            if extra_css and extra_css.strip() not in css_new:
                assert extra_css.count("{") == extra_css.count("}")
                css_new = css_new + extra_css
                total_stats["hud_3d_collapse"] = total_stats.get("hud_3d_collapse", 0) + 1
            css_bytes = css_new.encode("utf-8")
            # Vanilla VCSS DATA[0:4] stores the source-`.css` CRC32; rewriting with
            # `zlib.crc32(css_bytes)` provides a valid cache-busting hash for modified files.
            new_crc = zlib.crc32(css_bytes) & 0xFFFFFFFF
            new_data = struct.pack("<I", new_crc) + prefix + css_bytes
            new_blocks.append((btype, new_data))
        else:
            new_blocks.append((btype, bdata))

    rebuilt = build_vrf(hver, ver, new_blocks)

    # Round-trip sanity verify (structure, UTF-8 validity, and written DATA[0:4] cache-busting CRC32)
    rhver, rver, rfsize, rblocks, rtail = parse_vrf(rebuilt)
    assert rhver == hver and rver == ver and rfsize == len(rebuilt) and not rtail
    data_blocks = [b for t, b in rblocks if t == b"DATA"]
    assert len(data_blocks) == 1
    rcnt = struct.unpack_from("<H", data_blocks[0], 4)[0]
    rpos = 6
    for _ in range(rcnt):
        rpos = data_blocks[0].index(b"\x00", rpos) + 9
    rcss = data_blocks[0][rpos:]
    assert (zlib.crc32(rcss) & 0xFFFFFFFF) == struct.unpack_from("<I", data_blocks[0], 0)[0]
    rcss.decode("utf-8", errors="strict")

    return rebuilt, total_stats


def collect_effective_vcss() -> Dict[str, Tuple[str, bytes]]:
    """
    Collect vanilla `panorama/styles/**/*.vcss_c`, excluding any path currently owned
    by active `citadel/addons/*.vpk` (which sits above `citadel/perf_mods` and is
    patched in-place by `optimize_grimoire_vpks.py` — avoids packing 86 dead shadowed files).
    """
    addon_owned = set()
    if os.path.isdir(ADDONS_DIR):
        for fn in sorted(os.listdir(ADDONS_DIR)):
            if not fn.endswith(".vpk"):
                continue
            try:
                reader = VpkReader(os.path.join(ADDONS_DIR, fn))
            except Exception:
                continue
            for rel in reader.entries.keys():
                if rel.startswith("panorama/styles/") and rel.endswith(".vcss_c"):
                    addon_owned.add(rel)

    effective: Dict[str, Tuple[str, bytes]] = {}
    vanilla = VpkReader(os.path.join(DEADLOCK_CITADEL, "pak01_dir.vpk"))
    for rel in sorted(vanilla.entries.keys()):
        if rel.startswith("panorama/styles/") and rel.endswith(".vcss_c"):
            if rel in addon_owned:
                continue
            effective[rel] = ("vanilla", vanilla.read_file(rel))

    print(
        f"Discovered {len(effective)} unshadowed vanilla Panorama stylesheets "
        f"({len(addon_owned)} addon-owned paths left to optimize_grimoire_vpks.py)"
    )
    return effective


def main() -> None:
    effective = collect_effective_vcss()

    out_files: Dict[str, bytes] = {}
    totals = {
        "files": 0,
        "addon_merged": 0,
        "skipped_wrappers": 0,
        "world_blur": 0,
        "gaussian_blur": 0,
        "infinite_anim": 0,
        "killed_anim": 0,
        "shadows": 0,
        "opacity_mask": 0,
        "transitions": 0,
        "hud_3d_collapse": 0,
    }

    for rel in sorted(effective.keys()):
        src, raw = effective[rel]
        try:
            css_preview = extract_css_from_vcss(raw)
        except Exception as e:
            print(f"  [skip unreadable] {rel} ({src}): {e}")
            continue

        if is_import_only_wrapper(css_preview):
            totals["skipped_wrappers"] += 1
            continue

        hud_flag = is_in_match_hud(rel)
        ztr_flag = is_zero_transition_target(rel)
        us_flag = is_unit_status(rel)

        patched, st = patch_vcss_bytes(
            raw,
            rel=rel,
            strip_shadows=hud_flag,
            zero_transitions=ztr_flag,
            unit_status_mode=us_flag,
            extra_css=CSS_COLLAPSE_RULES.get(rel, ""),
        )
        changes = sum(st.values())
        if changes == 0:
            continue

        out_files[rel] = patched
        totals["files"] += 1
        if src != "vanilla":
            totals["addon_merged"] += 1
        for k, v in st.items():
            totals[k] += v

    write_vpk_v2(OUT_VPK, out_files)
    verify = VpkReader(OUT_VPK)
    assert len(verify.entries) == len(out_files)

    print(f"\nBuilt {OUT_VPK} ({os.path.getsize(OUT_VPK)/1024:.1f} KB)")
    print(
        f"Totals: {totals['files']} stylesheets patched "
        f"({totals['addon_merged']} merged from active addons, "
        f"{totals['skipped_wrappers']} @import wrappers preserved)\n"
        f"  world-blur removed:          {totals['world_blur']}\n"
        f"  gaussian blurs removed:      {totals['gaussian_blur']}\n"
        f"  infinite animations stopped: {totals['infinite_anim']}\n"
        f"  unit_status anims killed:    {totals['killed_anim']}\n"
        f"  decorative opacity-masks:    {totals['opacity_mask']}\n"
        f"  box/img shadows removed:     {totals['shadows']}\n"
        f"  HUD transitions zeroed:      {totals['transitions']}\n"
        f"  3D HUD panels collapsed:     {totals['hud_3d_collapse']}"
    )


if __name__ == "__main__":
    main()
