# Deadlock Competitive Remastered — Source 2 Binary Optimizer & Linux Perf Stack

A **100% online-safe**, programmatic Source 2 binary optimization suite for Valve's **Deadlock**, paired with a full Arch Linux + Mesa RADV + `sched_ext` eBPF + Linux 7.x `cgroup v2 dmem` tuning stack. Built for **native 1080p @ 141 FPS FreeSync** while preserving full visual fidelity (cloth simulation ON, hero outlines/telegraphs pristine, XeGTAO High + CMAA2, zero color-cast LUTs).

> **Online Safety Guarantee:** Never modifies `maps/*.vpk`, gameplay `.vdata_c`, game PE64 DLLs/EXEs, `surfaceproperties.vsurf_c` physics, or hero hitboxes/collision. This repository distributes **only source code and scripts**—never Valve assets. Every generated VPK resource passes `Source2Viewer-CLI --test` (**13,340 / 13,340 passed, 0 errors**) and 100% CRC32 verification.

---

## Highlights (What Makes This Different)

Most game optimization repos copy-paste unverified launch flags or redistribute pre-edited `gameinfo.gi`/`.vpk` blobs. Every item shipped here was profiled with hardware PMU `perf` and interleaved replay A/B benchmarks, and includes our full log of **falsified hypotheses** in [docs/CHANGELOG_AND_FINDINGS.md](docs/CHANGELOG_AND_FINDINGS.md).

1. **`scx_source2` — Game-Aware CO-RE eBPF `sched_ext` Scheduler** ([heroic_builds/scx_source2/](heroic_builds/scx_source2/README.md))
   - Auto-detects CPU `amd_pstate_prefcore_ranking` / `cpuinfo_max_freq`, L3 CCD grouping, and SMT sibling pairs at startup (works on 6C/12T, 8C/16T X3D, dual-CCD, and non-SMT CPUs).
   - Pins Source 2's `MainThrd` to the highest-ranked core with wakeup-only preemption + a dynamic 1-core SMT sibling guard (kicked only on `!runnable` block), routes `VKRenderThread`/`GlobPool/*` across remaining primary-CCD cores, and quarantines `AudioMixer` + browser/Steam noise to the lowest-ranked core.
   - Live `perf`: cuts kernel `cycles:k` share **`9.42% → 6.54%` (`-30.6%` relative)** vs `scx_lavd` by avoiding `futex_wake` BPF trampolines.
2. **Custom Mesa RADV Descriptor-Pool Patch + Warm-PGO/ThinLTO Recipe** ([heroic_builds/radv_patches/](heroic_builds/radv_patches/README.md))
   - Two spec-legal Mesa RADV patches: per-pool deduplicated `layout->vk.ref_cnt` cache for linear descriptor pools (eliminates cross-core atomic `lock addl/subl` cache-line bouncing) + hoisted-switch `radv_UpdateDescriptorSetWithTemplate` loop.
   - Rebuilt with Clang ThinLTO + `-march=native` + Warm-Cache Steady-State PGO (`popcnt: 0 → 394`, `endbr64: 6,881 → 5`, AVX2 `%ymm: 3,961 → 24,286`).
   - Confirmatory 3-round interleaved replay A/B (`N = 6,003` frames): **`+1.24%` mean FPS** (3/3 rounds), **P95 `-0.59 ms`**, **`Present_RenderDevice` P95 `-63.4%`** (`0.908 → 0.332 ms`).
3. **Linux 7.x `cgroup v2 dmem` VRAM QoS + Post-Match Diagnostics** (`deadlock_diag.py`, `apply-round6-heroic-system.sh`)
   - Top-level systemd `/deadlock-qos.slice` protecting 80% of discrete GPU VRAM (`dmem.min`) and 8 GiB RAM (`memory.min`) from compositor/browser eviction, with early 200 ms polling to catch Steam's `reaper` scope migration *before* Vulkan init.
   - Holds `/dev/cpu_dma_latency` at `15 µs` only while Deadlock runs (prevents Zen 3 `C2` sleep while keeping `C1` Boost) and logs per-match VRAM/GTT/RAM/Swap/PSI/VMA diagnostics to `diag_logs/`.
4. **Programmatic 9-Module Source 2 Binary Optimizer** (`kv3_util.py`, `vpk_util.py`, `vtex_opt.py`, `build_*_mod.py`)
   - Pure-Python KV3 v3/v4/v5 AST compiler, VPK v2 chunked packer (`256 MiB` chunks avoiding Source 2's 2 GiB int32 offset cliff), and lossless `.vtex_c` mip-chain truncator (`11.49 GB → 1.92 GB`, **-9.57 GB / -83.3%** VRAM texture footprint across `2,184` textures).
5. **Blueprint for `winevulkan` Win64 Batched Ring** ([heroic_builds/winevulkan_ring/README.md](heroic_builds/winevulkan_ring/README.md))
   - Architecture blueprint for eliminating per-call Wine Unix thunks on `vkUpdateDescriptorSetWithTemplate` / `vkCmdDrawIndexed` (requires `mingw-w64-gcc`).

---

## The 9 Unified Source 2 Mod Modules (`13,340` resources, `2,026.4 MB`)

| Mod | Script | Scope & Count | What It Does |
|---|---|---|---|
| **Mod 1** | `build_panorama_hud_mod.py` | `128` `.vcss_c` | Strips `world-blur`, `blur: gaussian(...)`, decorative infinite loops, shadows, and transition thrash on vanilla CSS while keeping functional lock-on/channel/loading indicators. |
| **Mod 2** | `build_vram_texture_mod.py` | `2,184` `.vtex_c` (`11.49 GB → 1.92 GB`) | Semantic per-class lossless mip trimming + flat `4×4` collapse: 4K world albedos → 2K, normals → 1K (256px short-axis guard), PBR masks & non-sheet particles → 512px, `SHEET v8` flipbooks & world `_blend`/`_height` → 1024px, Panorama BGRA UI → 1080p Lanczos. |
| **Mod 3** | `build_particle_perf_mod.py` | `10,301` `.vpcf_c` (`9,552` AST-rewritten) | Suffix-anchored decorative leaf pruning (protects hero ultimates & ability telegraphs), `1,059` pruned `RERL` refs, `4,514` self-lit renderers given `m_flDiffuseAmount = 0.0`, `25` marching-cubes `C_OP_RenderBlobs` coarsened `1.45×`. |
| **Mod 4** | `build_material_perf_mod.py` | `533` `.vmat_c` (`pbr.vfx` `673 → 612` VkPipelines) | Consolidates shader static combos (`F_*`) strictly to Valve-shipped `(shader, F_combo, INSG)` triples (byte-for-byte `INSG` verified = zero red wireframes). Heroes, Shrine, Golden Statues, Powerup Tomes, and ability decals 100% protected. |
| **Mod 5** | `build_audio_perf_mod.py` | `46` `.vmix_c` / `.vsndstck_c` / `.vsndevts_c` | Strips `775` dead DSP meter/debug nodes + `38` dead internal reverb ops, skips per-gunshot & OBB ambient dimension probes, bypasses 2D UI HRTF, tunes `Base.Mod.StatusEffect` & `occlusion_interval`. |
| **Mod 6** | `build_model_perf_mod.py` | `58` `.vmdl_c` (`15.2 MB`) | Static world props & breakable debris LOD optimization only (0 heroes, 0 troopers, 0 neutral camps). |
| **Mod 7** | `build_postprocess_mod.py` | `8` gameplay `.vpost_c` | Removes `-0.585` edge vignette, keeps `m_bHasColorCorrection = False`, unclips Valve's Hable HDR curve (`m_flWhitePoint=8.5`, `0.00 ms` GPU cost), shifts bloom from mip-4 haze to tight neon cores. |
| **Mod 9** | `build_animgraph2_mod.py` | `72` `.vnmgraph_c` | Short-circuits 46 NPC IK + 14 NPC LookAt + 102 hero foot IK + 51 hero head LookAt nodes while preserving all hero `hand_L/R` weapon IK and watcher eye tracking. |
| **Mod 10** | `build_hud_3d_strip_mod.py` | `11` files | Nulls 7 HUD 3D particle panels and collapses `#HeroScenePanel` (shop 3D stutter), `#KillStreakParticlePanel`, and `.stat_fx`. |

### Companion Scripts
- **`apply_gameinfo.py`**: Idempotently injects `Game citadel/perf_mods` (below `citadel/addons`), disassembly-verified client-only non-default ConVars (`fps_max 141`, dynamic shadow casts off, grass/clutter off), and `SceneSystem` startup shadow-atlas shrink (`256px` D16) while preserving `VolumetricFog`, `DistanceField`, and worldpanel healthbars.
- **`optimize_grimoire_vpks.py`**: Optimizes active `citadel/addons/*.vpk` cosmetic/UI addons locally (lossless 1080p caps, particle AST compilation, QoLLock CSS/JS sync; backs up originals to `grimoire-orig-backups/`).
- **`merge_perf_vpk.py`**: Packs all 9 modules into standard multi-archive chunked VPK (`256 MiB` chunks) with 100% CRC32 verification.

---

## Linux System & Kernel Stack

Developed and verified on **Arch Linux 7.3.8** (AMD Ryzen 5 5600 + RX 6650 XT 8 GB + Hyprland + GE-Proton11), generalized to auto-detect CPU topology, GPU PCI slot/VRAM, and default Ethernet interface:

- **`apply-arch-system-cleanup.sh`**: Enables `fstrim.timer` and applies `/etc/sysctl.d/99-gaming-latency.conf` (`vm.dirty_bytes`, `vm.watermark_scale_factor=125`, `compaction_proactiveness=0`, `kernel.sched_autogroup_enabled=0`, `split_lock_mitigate=0`, `nmi_watchdog=0`, `fq_codel + bbr`).
- **`apply-frontier-linux-tuning.sh`**: Adds `iommu=pt zswap.enabled=0` (fixes `zswap` secretly intercepting `zram0`), disables `khugepaged/defrag` (kills synchronous `compact_stall`s while keeping global THP), and disables Ethernet RX/TX Pause frames via `ethtool` + udev rule.
- **`apply-round6-heroic-system.sh`**:
  - Enables Zen 3 hardware-coalesced mTHP (`32kB/64kB/128kB = inherit`).
  - Installs `/etc/systemd/system/deadlock-qos.slice`, auto-detected GPU `dmem.min`/`dmem.low` VRAM QoS service, strictly validated `/usr/local/bin/deadlock-join-qos`, and hierarchical desktop `MemoryLow=512M` drop-ins.
  - Installs `/usr/local/bin/scx_source2` + `scx-source2.service` (pass `--enable-scx-source2` to activate).
  - Creates a **separate, optional** `arch-gaming.conf` boot entry leaving default `arch.conf` untouched. *(Note: `arch-gaming.conf` disables optional CPU speculative mitigations `tsa=off spec_rstack_overflow=off vmscape=off` and `init_on_alloc=0` — treat as an opt-in tradeoff for dedicated gaming machines only.)*
- **`deadlock-gamemode.sh`**: Optional Hyprland session toggle disabling a secondary monitor (`DEADLOCK_SECONDARY_MONITOR=HDMI-A-1`) and pausing blur/shadows/animations.

### Steam Launch Options
```bash
LD_PRELOAD="" DISABLE_VK_LAYER_VALVE_steam_overlay_1=1 PROTON_USE_XALIA=0 MESA_SHADER_CACHE_MAX_SIZE=12G PROTON_ENABLE_WAYLAND=1 WINE_QPC_TSC_UNORDERED=1 gamemoderun ~/deadlock-perf-mods/deadlock-diag-wrap.sh %command% -vulkan -nojoy -condebug +exec autoexec
```

---

## Quick Usage

### 1. Build & Install Source 2 Binary Mods (Re-run After Any Deadlock Patch)
Close Deadlock, then run:
```bash
bash ./rebuild-and-install.sh
```
Validate every resource with `Source2Viewer-CLI`:
```bash
Source2Viewer-CLI --test --threads 6 -i ~/.local/share/Steam/steamapps/common/Deadlock/game/citadel/perf_mods/pak01_dir.vpk
```

### 2. Optional: Build `scx_source2` and Custom Mesa RADV
```bash
# Build topology-auto-detecting sched_ext scheduler:
make -C heroic_builds/scx_source2
./heroic_builds/scx_source2/scx_source2 --print-topology

# Build patched Mesa RADV (ThinLTO + -march=native, optional Warm-PGO):
./heroic_builds/radv_patches/build-radv-heroic.sh --no-pgo

# Apply system QoS / mTHP / scx_source2 service (review script before running):
sudo bash ./apply-round6-heroic-system.sh --enable-scx-source2
```

### 3. Uninstall VPK Mods
```bash
bash ./uninstall.sh
```

---

## Documentation & Licenses

- Full empirical log, A/B benchmark tables, adversarial audit catches, and falsified myths: [docs/CHANGELOG_AND_FINDINGS.md](docs/CHANGELOG_AND_FINDINGS.md)
- **Licenses:** MIT for Python/shell tooling and [heroic_builds/radv_patches/](heroic_builds/radv_patches/); **GPL-2.0** for [heroic_builds/scx_source2/](heroic_builds/scx_source2/). See [LICENSE](LICENSE).
