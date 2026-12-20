#!/usr/bin/env python3
"""
Idempotently merges our SearchPath (`Game citadel/perf_mods`) and
Sony PVM Noir Retro-Potato ConVars block (with cloth enabled!) into Valve's
latest `gameinfo.gi` without clobbering Valve patch additions or Grimoire paths.
"""

import os
import re
import shutil
import sys
import tempfile
import time

GAMEINFO = os.path.join(os.environ.get("DEADLOCK_CITADEL", os.path.expanduser("~/.local/share/Steam/steamapps/common/Deadlock/game/citadel")), "gameinfo.gi")

START_MARKER = "// ==== Sony PVM Noir Retro-Potato Profile"
END_MARKER = "// ==== End Sony PVM Noir Retro-Potato Profile ===="

PROFILE_BLOCK = """\t\t// ==== Sony PVM Noir Retro-Potato Profile (Round 2 — Disassembly-Verified Client ConVars) ====
\t\t// 100% native 1920x1080, 141 FPS FreeSync, cloth sim ON, hero drop shadows + XeGTAO High + CMAA2.
\t\t// Every single ConVar below is x86-64 objdump-verified: non-default, client-side, non-replicated!

\t\t// Low-latency tick-frame pacing & raw input
\t\t"engine_low_latency_sleep_after_client_tick"\t\t"true"
\t\t"engine_client_tick_pad_enable"\t\t\t\t\t\t"true"
\t\t"engine_accurate_input_processing_delta_time"\t\t"true"
\t\t"cl_input_enable_raw_keyboard"\t\t\t\t\t\t"1"

\t\t// Disable CPU-heavy CSM/spotlight dynamic shadows (baked lightmaps + hero drop shadows stay ON!)
\t\t"lb_enable_shadow_casting"\t\t\t\t\t\t\t"false"
\t\t"lb_time_sliced_shadow_map_rendering_enable"\t\t"0"
\t\t"csm_max_num_cascades_override"\t\t\t\t\t\t"0"
\t\t"csm_max_visible_dist"\t\t\t\t\t\t\t\t"0"
\t\t"lb_csm_override_staticgeo_cascades"\t\t\t\t"true"
\t\t"lb_csm_override_staticgeo_cascades_value"\t\t\t"0"
\t\t"lb_csm_draw_translucent"\t\t\t\t\t\t\t"false"
\t\t"lb_csm_draw_alpha_tested"\t\t\t\t\t\t\t"false"
\t\t"lb_mixed_shadows"\t\t\t\t\t\t\t\t\t"false"
\t\t"sc_disable_spotlight_shadows"\t\t\t\t\t\t"true"
\t\t"sparseshadowtree_enable_rendering"\t\t\t\t\t"false"
\t\t"r_citadel_distancefield_shadows"\t\t\t\t\t"false"
\t\t"r_particle_cables_cast_shadows"\t\t\t\t\t"false"
\t\t"r_hair_shadowtile"\t\t\t\t\t\t\t\t\t"false"

\t\t// 1080p visual clarity (16x AF, crisp hero hair & prop/LOD distance) + clutter/grass/rope physics OFF
\t\t"r_texturefilteringquality"\t\t\t\t\t\t\t"5"
\t\t"r_propsmaxdist"\t\t\t\t\t\t\t\t\t"2200"
\t\t"sc_instanced_mesh_lod_bias"\t\t\t\t\t\t"0"
\t\t"r_haircull_percent"\t\t\t\t\t\t\t\t"0"
\t\t"r_grass_quality"\t\t\t\t\t\t\t\t\t"0"
\t\t"r_grass_end_fade"\t\t\t\t\t\t\t\t\t"0"
\t\t"r_grass_start_fade"\t\t\t\t\t\t\t\t"0"
\t\t"sc_clutter_enable"\t\t\t\t\t\t\t\t\t"false"
\t\t"rope_collide"\t\t\t\t\t\t\t\t\t\t"0"
\t\t"rope_subdiv"\t\t\t\t\t\t\t\t\t\t"1"
\t\t"rope_wind_dist"\t\t\t\t\t\t\t\t\t"0"

\t\t// Client CPU animation & ragdoll trims (Mod 9 handles AnimGraph2 IK; cloth stays ON!)
\t\t// Note: keep cl_simulate_dormant_entities & net_skip_redundant_change_callbacks at Valve defaults
\t\t// so enemy fog-of-war/unknown healthbars and mob dormancy transitions always update cleanly.
\t\t"enable_boneflex"\t\t\t\t\t\t\t\t\t"false"
\t\t"r_smooth_morph_normals"\t\t\t\t\t\t\t\t"false"
\t\t"cl_ragdoll_limit"\t\t\t\t\t\t\t\t\t"2"

\t\t// Teamfight particle batching & impact-spam relief (Mod 3 v5 AST + depth feathering preserved)
\t\t"r_citadel_disable_particle_lights"\t\t\t\t\t"true"
\t\t"cl_retire_low_priority_lights"\t\t\t\t\t\t"1"
\t\t"r_particle_batch_in_fullsort"\t\t\t\t\t\t"1"
\t\t"cl_particle_sim_fallback_threshold_ms"\t\t\t\t"0.5"
\t\t"cl_particle_fallback_base"\t\t\t\t\t\t\t"1"
\t\t"cl_particle_fallback_multiplier"\t\t\t\t\t"1"
\t\t"r_particle_max_detail_level"\t\t\t\t\t\t"1"
\t\t"r_late_particle_job_sync"\t\t\t\t\t\t\t"1"
\t\t"r_limit_particle_job_duration"\t\t\t\t\t\t"true"
\t\t"r_update_particles_on_render_only_frames"\t\t\t"true"
\t\t"cl_impacteffects"\t\t\t\t\t\t\t\t\t"0"
\t\t"cl_show_splashes"\t\t\t\t\t\t\t\t\t"0"
\t\t"fx_drawmetalspark"\t\t\t\t\t\t\t\t\t"false"
\t\t"r_RainParticleDensity"\t\t\t\t\t\t\t\t"0"
\t\t"r_character_decal_resolution"\t\t\t\t\t\t"512"

\t\t// Panorama HUD CPU trims (Mod 1 v3 + Mod 10 v2 + QoLLock CSS/JS sync)
\t\t// Note: keep panorama_worldpanel_update_culling at Valve default (false) so overhead mob/hero healthbars never disappear or freeze.
\t\t// Note: panorama_js_minidumps is updated in-place on Valve's existing ConVars entry above.
\t\t"panorama_disable_blur"\t\t\t\t\t\t\t\t"true"
\t\t"panorama_disable_box_shadow"\t\t\t\t\t\t"true"

\t\t// Vulkan RenderPass batching, VRAM guard & SteamAudio HRTF efficiency
\t\t// Note: keep vulkan_unpause_workers_after_each_texture_deallocation at Valve default (false) —
\t\t// rendersystemvulkan.dll @ 0x180581730 explicitly warns true stalls the main thread on every texture deallocation!
\t\t// Keep vulkan_batch_size at Valve default (500) to avoid doubling GPU submit burstiness.
\t\t"r_vulkan_accurate_renderarea"\t\t\t\t\t\t"false"
\t\t"r_texture_budget_threshold"\t\t\t\t\t\t"0.85"
\t\t"snd_steamaudio_max_occlusion_samples"\t\t\t\t"4"
\t\t"snd_steamaudio_max_ambisonics_order"\t\t\t\t"1"
\t\t"snd_steamaudio_enable_ordertruncated_ambisonics_hrtf" "1"
\t\t// ==== End Sony PVM Noir Retro-Potato Profile ===="""


def apply_to_file(gameinfo_path: str, create_backup: bool = True) -> None:
    with open(gameinfo_path, "rb") as f:
        raw = f.read()
    crlf = b"\r\n" in raw
    txt = raw.decode("utf-8")
    if crlf:
        txt = txt.replace("\r\n", "\n")

    # Backup fresh vanilla gameinfo if our block isn't in it yet
    if create_backup and START_MARKER not in txt and "Uncapped High-FPS" not in txt:
        stamp = time.strftime("%Y%m%d-%H%M")
        bak = os.path.join(os.environ.get("DEADLOCK_PERF_DATA_DIR", os.path.dirname(os.path.abspath(__file__))), f"gameinfo.gi.valve-{stamp}.bak")
        shutil.copy2(gameinfo_path, bak)
        print(f"Saved clean Valve gameinfo.gi backup to {bak}")

    # 1a. Remove any legacy `citadel/perf_hud` SearchPath (anchored to non-comment lines)
    if re.search(r"^[ \t]*Game[ \t]+citadel/perf_hud\b", txt, re.MULTILINE):
        txt = re.sub(r"^[ \t]*Game[ \t]+citadel/perf_hud[ \t]*\n", "", txt, flags=re.MULTILINE)
        print("Removed legacy `Game citadel/perf_hud` SearchPath (merged into citadel/perf_mods).")

    # 1b. Ensure SearchPath `Game citadel/perf_mods` right below citadel/addons (or above citadel)
    if not re.search(r"^[ \t]*Game[ \t]+citadel/perf_mods\b", txt, re.MULTILINE):
        if re.search(r"^[ \t]*Game[ \t]+citadel/addons\b", txt, re.MULTILINE):
            txt = re.sub(
                r"^([ \t]*Game[ \t]+citadel/addons[ \t]*\n)",
                r"\1\t\t\tGame\t\tcitadel/perf_mods\n",
                txt,
                count=1,
                flags=re.MULTILINE,
            )
        else:
            txt = re.sub(
                r"^([ \t]*Game[ \t]+citadel[ \t]*\n)",
                r"\t\t\tGame\t\tcitadel/perf_mods\n\1",
                txt,
                count=1,
                flags=re.MULTILINE,
            )
        print("Added `Game citadel/perf_mods` to SearchPaths.")

    # 1c. Ensure Mod/Write boot-path IDs are always declared for citadel & core.
    #     Stock gameinfo.gi has NO Mod/Write entries; the engine derives path IDs
    #     MOD and DEFAULT_WRITE_PATH from the FIRST "Game" entry. Putting
    #     `Game citadel/perf_mods` first makes MOD resolve to citadel/perf_mods,
    #     so LegacyUserSettingsPathID="MOD" can't find user_keys_default → fatal
    #     crash. Declaring explicit Mod/Write entries keeps the stock dirs active.
    def _insert_after_first(pattern: str, insertion: str) -> None:
        nonlocal txt
        if re.search(pattern, txt, re.MULTILINE):
            txt = re.sub(pattern, insertion, txt, count=1, flags=re.MULTILINE)

    # citadel: Mod then Write, directly after the plain "Game citadel" line.
    # Anchored to active (non-comment) lines with `[ \t]*$` so comment lines
    # like `// 3. If no "Mod" key...` and paths like `Mod citadel/perf_mods`
    # are never matched.
    if not re.search(r"^[ \t]*Mod[ \t]+citadel[ \t]*$", txt, re.MULTILINE):
        _insert_after_first(
            r"^([ \t]*Game[ \t]+citadel[ \t]*\n)",
            r"\1\t\t\tMod\t\tcitadel\n",
        )
    if not re.search(r"^[ \t]*Write[ \t]+citadel[ \t]*$", txt, re.MULTILINE):
        _insert_after_first(
            r"^([ \t]*Mod[ \t]+citadel[ \t]*\n)",
            r"\1\t\t\tWrite\t\tcitadel\n",
        )

    # core: Mod then Write, directly after the plain "Game core" line.
    if not re.search(r"^[ \t]*Mod[ \t]+core[ \t]*$", txt, re.MULTILINE):
        _insert_after_first(
            r"^([ \t]*Game[ \t]+core[ \t]*\n)",
            r"\1\t\t\tMod\t\tcore\n",
        )
    if not re.search(r"^[ \t]*Write[ \t]+core[ \t]*$", txt, re.MULTILINE):
        _insert_after_first(
            r"^([ \t]*Mod[ \t]+core[ \t]*\n)",
            r"\1\t\t\tWrite\t\tcore\n",
        )

    # 1d. Fail loudly if any of the four required boot-path lines are still
    #     missing. When `Game citadel` / `Game core` are absent from a
    #     malformed gameinfo.gi, the _insert_after_first guards silently skip
    #     insertion, leaving the file worse than stock with no indication.
    missing_boot = [
        f"{kind} {key}"
        for kind, key in (("Mod", "citadel"), ("Write", "citadel"), ("Mod", "core"), ("Write", "core"))
        if not re.search(rf"^[ \t]*{kind}[ \t]+{key}[ \t]*$", txt, re.MULTILINE)
    ]
    if missing_boot:
        raise RuntimeError(
            f"Could not ensure boot paths {missing_boot} in {gameinfo_path} "
            f"(malformed gameinfo.gi: missing 'Game citadel' or 'Game core'?)"
        )

    # 2. Update existing Valve ConVars in place (avoid duplicate keys)
    txt = re.sub(r'^([ \t]*"fps_max"[ \t]+)"[^"]+"', r'\1"141"', txt, count=1, flags=re.MULTILINE)
    txt = re.sub(r'^([ \t]*"fps_max_ui"[ \t]+)"[^"]+"', r'\1"141"', txt, count=1, flags=re.MULTILINE)
    txt = re.sub(r'^([ \t]*"panorama_js_minidumps"[ \t]+)"[^"]+"', r'\1"0"', txt, count=1, flags=re.MULTILINE)

    # 2b. M1a (disassembly-verified scenesystem.dll): shrink phantom startup shadow atlas
    #     allocated BEFORE lb_enable_shadow_casting=false takes effect (saves VRAM & shadow sort CPU;
    #     keeps VolumetricFog=1 and DistanceField=1 untouched so fog=1 / DFAO stay 100% intact!)
    txt = re.sub(r"^([ \t]*GrassCastsShadows[ \t]+)\d+", r"\g<1>0", txt, count=1, flags=re.MULTILINE)
    txt = re.sub(r"^([ \t]*CSMCascadeResolution[ \t]+)\d+", r"\g<1>256", txt, count=1, flags=re.MULTILINE)
    txt = re.sub(r"^([ \t]*DefaultShadowTextureWidth[ \t]+)\d+", r"\g<1>256", txt, count=1, flags=re.MULTILINE)
    txt = re.sub(r"^([ \t]*DefaultShadowTextureHeight[ \t]+)\d+", r"\g<1>256", txt, count=1, flags=re.MULTILINE)
    if re.search(r"^[ \t]*ShadowTextureImageFormat_D16\b", txt, re.MULTILINE):
        txt = re.sub(
            r"^([ \t]*ShadowTextureImageFormat_D16[ \t]+)\d+[^\n]*",
            r"\g<1>1 // [deadlock-perf-mods]",
            txt,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        txt = re.sub(
            r"^([ \t]*DefaultShadowTextureHeight[ \t]+\d+[^\n]*\n)",
            r"\1\t\tShadowTextureImageFormat_D16 1 // [deadlock-perf-mods]\n",
            txt,
            count=1,
            flags=re.MULTILINE,
        )
    if re.search(r"^[ \t]*DisableShadowFullSort\b", txt, re.MULTILINE):
        txt = re.sub(
            r"^([ \t]*DisableShadowFullSort[ \t]+)\d+[^\n]*",
            r"\g<1>1 // [deadlock-perf-mods]",
            txt,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        txt = re.sub(
            r"^([ \t]*ShadowTextureImageFormat_D16[ \t]+\d+[^\n]*\n)",
            r"\1\t\tDisableShadowFullSort 1 // [deadlock-perf-mods]\n",
            txt,
            count=1,
            flags=re.MULTILINE,
        )

    # 3. Strip any existing managed profile block + ALL surrounding blank lines, then insert cleanly
    txt = re.sub(
        r"\n+\t*// ==== (?:Sony PVM Noir Retro-Potato|Uncapped High-FPS Readable) Profile.*?// ==== End (?:Sony PVM Noir Retro-Potato|Uncapped High-FPS Readable) Profile ====[ \t]*\n*",
        "\n",
        txt,
        flags=re.DOTALL,
    )
    txt = re.sub(r"\n+(\n\t\}\n\n\tMemory\n\t\{)", r"\1", txt, count=1)

    m = re.search(r"(\n\t\}\n\n\tMemory\n\t\{)", txt)
    if not m:
        raise RuntimeError("Could not locate end of ConVars block above Memory section in gameinfo.gi")
    txt = txt[: m.start()] + "\n\n" + PROFILE_BLOCK + txt[m.start() :]

    open_braces = txt.count("{")
    close_braces = txt.count("}")
    if open_braces != close_braces:
        raise RuntimeError(f"Brace mismatch after merging gameinfo.gi: {open_braces} vs {close_braces}")

    out = txt.replace("\n", "\r\n") if crlf else txt
    out_bytes = out.encode("utf-8")

    target_dir = os.path.dirname(os.path.abspath(gameinfo_path))
    st_mode = os.stat(gameinfo_path).st_mode
    fd, tmp_path = tempfile.mkstemp(prefix=".gameinfo.", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(out_bytes)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, st_mode)
        os.replace(tmp_path, gameinfo_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    print(f"Merged Sony PVM Noir Retro-Potato profile into {gameinfo_path} (braces={open_braces}/{close_braces}).")


def main() -> None:
    if len(sys.argv) > 2:
        print(f"Usage: {sys.argv[0]} [path/to/gameinfo.gi]", file=sys.stderr)
        sys.exit(2)
    target = sys.argv[1] if len(sys.argv) == 2 else GAMEINFO
    apply_to_file(target, create_backup=(os.path.abspath(target) == os.path.abspath(GAMEINFO)))


if __name__ == "__main__":
    main()
