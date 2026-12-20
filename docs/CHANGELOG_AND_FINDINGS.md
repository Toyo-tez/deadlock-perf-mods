# Engineering Log, Adversarial Audits & Empirical Findings

A chronological record of every optimization round, critical bug caught and fixed, red-team trap avoided, and empirical profiling result.

---

## Round 1 — Core Binary Mod Stack & Visual Recovery
- Built custom pure-Python Source 2 VPK v2 (`vpk_util.py`), binary KV3 v3/v4/v5 (`kv3_util.py`), and `.vtex_c` lossless mip-truncation (`vtex_opt.py`) engines.
- Returned from legacy 540p CRT downscaling to **100% native 1920×1080 @ 141 FPS FreeSync** (`3 FPS` below DP-3 144Hz VRR ceiling) with **cloth simulation ON**, **XeGTAO High (3)**, and **Intel CMAA2 (2)**.
- **Critical catches by Round-1 Visual + Adversarial Subagents**:
  - **Mod 7 v1 green color cast (-16% R/B dimming)**: Removed Rec.709 LUT distortion; restored `m_bHasColorCorrection = False`.
  - **Mod 3 v3 unanchored substring pruning**: Accidentally pruned Seven's Ult, Smoke Bomb, Pocket's Ult, and Unicorn trails → replaced with strict suffix-anchored regex + explicit protected ability tokens + `RERL` pruning.
  - **Inverted/no-op ConVars**: x86-64 `objdump` audit across all 86 Deadlock DLLs caught inverted values (`r_aoproxy_cull_dist 1800`, `r_character_decal_resolution 0.75 → 0`, `r_citadel_upscaling 4 = DLSS`) and pruned 70+ C++-default/`FCVAR_REPLICATED` no-ops.
  - **Mod 8 (Blender + CSDK multi-LOD) dropped**: `dl_midtown.vpk` bakes 97.7% of static world geometry into map-local worldnode aggregates (only 0–9/66 models used).

## Round 2 — Deep Source 2 & Arch Linux Cleanup
- Added KV3 type `26` (`T_UINT32_ZERO`) to `kv3_util.py` → enabled **Mod 9 (AnimGraph2 `.vnmgraph_c` surgical IK/LookAt short-circuiting)** across 72 graphs (1,980/1,980 round-trips verified; hero `hand_L/R` weapon IK and `t3_watcher` eye tracking preserved).
- Built **Mod 10** + QoLLock sync (`optimize_grimoire_vpks.py`): nulled 7 HUD 3D particle panels, collapsed `#HeroScenePanel`/`#KillStreakParticlePanel`/`.stat_fx` in both vanilla & QoLLock `pak04_dir.vpk` `base/` CSS, throttled 7 hot QoLLock JS pollers, pruned `112.9 MB` of dev/backup junk from `pak15_dir.vpk`.
- Migrated unified mod output (`merge_perf_vpk.py`) to standard multi-archive **256 MiB chunked VPK** (`pak01_dir.vpk` + `pak01_000..007.vpk`) to avoid Source 2's 2 GiB signed int32 VPK archive limit.
- **Mod 4 v5 protection**: Preserved `F_BIPLANAR_PROJECTION` on `projected_decals.vfx` (23 hero AoE decals) and protected Shrine/Golden Statue/Powerup Tome outlines.
- **Mod 6 v3 safety**: Excluded `models/npc_units/` (troopers/neutrals) — pure static props/breakables only.
- **Arch Linux user-space cleanup**: Disabled 144Hz Hyprland `borderangle` loop (Hyprland live CPU `31% → 0.8%`), converted `c64-sfx` and Waybar keyboard layout to event-driven (0 idle CPU/forks), fixed PipeWire limiter key & Bluetooth quantum, fixed `kdeconnect-xcb.service` boot coredumps.
- Installed **`GE-Proton11-11-deadlock`** (`GE-Proton11-11` + HoppCX v1 5 patched binaries, SHA-512/SHA-256 verified) with fresh prefix (resolving `win32u.NtGdiDdDDIQueryFSEBlock` crash caused by downgrading an existing `Proton - Experimental` prefix).

## Critical Bug Postmortems
1. **Hideout Red Wireframe (`materials/overlays/drip_a.vmat_c`)**:
   - Stripping the sole `F_*` flag left `m_intParams = []`. `kv3_util.py` serialized empty `typed_array` as `T_ARRAY_TYPED` (`10`) with count `0`, which Source 2 strictly rejects (`Typed KV3 arrays can not be empty`).
   - **Fix**: Updated `node_type_id()` in `kv3_util.py` so empty `typed_array` always encodes as untyped `T_ARRAY` (`8`). Rebuilt all KV3 modules; **13,281 / 13,281 passed `Source2Viewer-CLI --test` with 0 errors**.
2. **Stale Unknown Enemy Healthbars & Disappearing Mob Healthbars**:
   - Caused by 3 Round-2 ConVars in `gameinfo.gi`:
     - `cl_simulate_dormant_entities "false"` (Valve's own `client.dll` string literally says *"Experimental optimization. If you are reading this in 2026, please delete this convar"*) stopped updating fog-of-war/dormant enemy visibility so top-bar `.HealthVisible` never cleared.
     - `panorama_worldpanel_update_culling "true"` culled overhead `C_PointClientUIWorldPanel` mob healthbars.
     - `net_skip_redundant_change_callbacks "true"` risked suppressing HUD state refreshes on dormancy exit.
   - **Fix**: Removed all three from `apply_gameinfo.py` → `gameinfo.gi` and reverted to Valve defaults.
3. **`user_keys_default` fatal crash after patching `gameinfo.gi` (Dec 2026)**:
   - Stock `gameinfo.gi` `FileSystem/SearchPaths` has NO `Mod`/`Write` entries. The engine derives path IDs `MOD` and `DEFAULT_WRITE_PATH` from the FIRST `Game` entry, then honors `LegacyUserSettingsPathID = "MOD"` to locate `user_keys_default`.
   - `apply_gameinfo.py` inserted `Game citadel/perf_mods` directly before `Game citadel` (fallback branch, since stock has no `Game citadel/addons`), making `citadel/perf_mods` the first `Game` entry → `MOD` resolved to `citadel/perf_mods` → `user_keys_default` not found → fatal "unable to read default keybindings configuration".
   - **Fix**: `apply_gameinfo.py` now also declares explicit active `Mod citadel` / `Write citadel` (after `Game citadel`) and `Mod core` / `Write core` (after `Game core`) lines, so the stock dirs stay the active path IDs regardless of where custom `Game` paths land. Detection regexes are anchored to active (non-comment) lines with `[ \t]*$` so comment lines (`// 3. If no "Mod" key...`) and paths like `Mod citadel/perf_mods` are never matched. Idempotent: re-running is a no-op, and a repair pass restores any missing boot paths.
   - Uninstallers (`uninstall_mods.py`, `uninstall.sh`) strip the same four lines on revert, but conservatively keep them if any other non-stock `Game` entry (e.g. `Game citadel/addons` from another mod manager) remains — otherwise that third-party mod would hit the same crash.

## Round 3 — Frontier Research Panel & Ruthless Adversarial Red-Team Audit
3 parallel research subagents generated **22 novel proposals**; an independent Adversarial Red-Team Auditor verified every single one against PE64 disassembly, `INSG` hashes, `.vnmskel_c` bone arrays, `Source2Viewer-CLI`, `sysfs`, and `hyprctl`:

### Shipped Breakthroughs (7 Survivors)
1. **`V5` (`VTEX_EXTRA_DATA_METADATA` unlock)**: `Source2Viewer-CLI` proved `extra_type == 3` is `METADATA` (not `FILL_TO_POWER_OF_TWO`, which is `4`). Unlocked +210 live textures (`11.27 GB → 1.88 GB`, **9.39 GB saved**, `panorama/` excluded).
2. **`M1a` (`SceneSystem` startup shadow-atlas shrink)**: `scenesystem.dll @ 0x1801d8462..e5` proved the shadow atlas allocates `6144×6144 D32_FLOAT` at init before `lb_enable_shadow_casting false` takes effect. Shrunk to `256×256 D16` + `DisableShadowFullSort 1` + `GrassCastsShadows 0` (kept `VolumetricFog 1` & `DistanceField 1`).
3. **`V1` (Zero-cost Hable HDR unclipping + tight neon bloom)**: Fixed `basepostprocess_deadlock.vpost_c` clipping at `2.0×` linear (`2^0.8992` vs `WhitePoint=4.0`) and 44.9% mip-4 haze bloom.
4. **`V4 + V6a` (35+ untouched `dl_midtown` materials, 100% `INSG`-verified)**: `environment_parallax_layered.vfx` `-F_OVERRIDE_BLOOM_AMOUNT` (25 mats), `cables.vfx` `-F_NORMAL_MAP` (11 mats), `refract.vfx` `-F_BLUR` (7 mats).
5. **`L2a + L3a` (`zswap` vs `zram0` bug + `iommu=pt` + `khugepaged/defrag=0`)**: Live `/proc/swaps` vs `/sys/block/zram0/mm_stat` caught `zswap` secretly intercepting 1.37 GB in front of `zram0` (`orig_data_size = 4 KB`) while `khugepaged/defrag=1` caused 2,538 live `compact_stall`s.
6. **`L4a` (USB bus isolation + NIC Pause off)**: Corsair Scimitar mouse sat behind a chipset hub (59.8M IRQs shared with webcam/audio/BT) while CPU-direct Matisse USB `0b:00.3` sat idle (32K IRQs); `enp5s0` Pause RX/TX disabled.
7. **`L1` (`WINE_QPC_TSC_UNORDERED=1`)**: Woke up HoppCX's dormant `rdtsc` fast-path compiled in `ntdll.dll @ 0x17006a8a8`.

### Major Traps Killed by Red-Team Audit (Do Not Re-Attempt!)
- **`.vnmskel_c` Low-LOD bone trimming (`M3`)**: Unmasked skeletons (`trooper_melee`, `mirage`, `yamato_v2`, `mid_boss`, `watcher`) store legs, weapons, and IK targets at the tail of DFS order (`[80..89]`, `[116..125]`, `[110..111]`) — lowering `m_numBonesToSampleAtLowLOD` freezes limbs/weapons in midair.
- **`surfaceproperties.vsurf_c` (`M7`)**: Contains `physics: ['density','elasticity','friction','dampening']` — unsafe for multiplayer.
- **Toksvig world normal mip baking (`V3`)**: Exported `g_tNormalRoughness` stores Normal Z in Blue (`~253`) and Roughness in Alpha, not Blue.
- **`MESA_VK_ENABLE_SUBMIT_THREAD=1` + experimental RADV flags (`L6`)**: Fights `VK_AMD_anti_lag` (`vkAntiLagUpdateAMD`) and risks RDNA2 SDMA hangs / DCC corruption.
- **Global THP `madvise` (`L2c`)**: `GE-Proton11-11-deadlock`'s `ntdll.so` makes zero `MADV_HUGEPAGE` calls; keeping global THP `[always]` preserves 2 MB hugepages for Deadlock's heap.
- **Hyprland `render:direct_scanout = 2` (`L8b`)**: Known AMDGPU/Aquamarine VRR atomic-commit freeze on this rig (`direct_scanout = 0` is intentional).
- **Combat SFX MP3 → PCM16 transcoding (`M2`)**: `libmpg123` uses only ~1.5–3% of one core at the cost of 3.5–4 GB VPK bloat and patch-shadowing 7,411 files.

## Round 4 — Live Hardware PMU (`perf`) Proton Investigation & Falsified MXCSR Hypothesis
- Captured **121,177 hardware `cycles:u` samples** during live uncapped `+timedemo replays/154798950` playback (6.11 active cores, `/dev/ntsync` verified with 18,190 fds):
  - **Deadlock native PE64 DLLs**: `90.03%` global (`95.08%` on `MainThrd`, `98.42%` on `GlobPool`, `97.17%` on `AudioMixer`)
  - **Mesa RADV + `libdrm_amdgpu`**: `4.92%` global (`33.00%` of `VKRenderThread`)
  - **All Proton / Wine combined**: **`2.74%` global** (`1.45%` on `MainThrd`, **`0.07%` `wineserver`**, `0.01%` `winewayland.so`, `0.02%` `lsteamclient`)
  - **`VKRenderThread`** was the single hottest thread (`14.73%` global), with `10.80%` inside `ntdll.so`'s `__wine_unix_call_dispatcher` (`85.46%` attributed to `4cad0` right after `4cac9: ldmxcsr`).
- **A/B Experiment (`patch_ntdll_mxcsr.py`, `run_mxcsr_ab.sh`)**:
  - Built a semantically exact binary patch skipping both `ldmxcsr` instructions whenever `(win_mxcsr ^ unix_mxcsr) & 0xffc0 == 0` (cold stubs at `0x86280`/`0x86298` had `0` samples — skipped on ~100% of calls, 0 crashes).
  - **Falsified**: Total `__wine_unix_call_dispatcher` cycles did not drop (`orig_1`: `1,768` samples / `2.12%`, `fast_1`: `1,857` samples / `2.22%`); the `84.06%` stall simply shifted 1 instruction to `4cad8` (right after `4cad0: movdqa %xmm6`), proving it is the irreducible Zen 3 FP-pipe Win64↔Unix ABI boundary rather than `ldmxcsr`.
  - Restored original HoppCX `ntdll.so` byte-for-byte. Conclusion: `GE-Proton11-11-deadlock` + `/dev/ntsync` + `PROTON_ENABLE_WAYLAND=1` + `WINE_QPC_TSC_UNORDERED=1` is already at the practical Wine ceiling (~2.7% total overhead).

## Round 5 — Multi-Game Progressive Stutter Forensics, Heroic A/B & Post-Match Diagnostics
3 parallel forensic subagents + 2 independent hostile Adversarial Red-Team Auditors investigated multi-game progressive stuttering and remaining "heroic"-tier optimizations against raw PE64 disassembly, VPKs, Mesa 26.3.1, and live kernel state.

### Multi-Game Progressive Stutter Root Causes & Fixes
1. **Inverted Vulkan Stall ConVar (`apply_gameinfo.py:89` — CRITICAL)**: `vulkan_unpause_workers_after_each_texture_deallocation "true"` was inverted from Valve's `false` default. `rendersystemvulkan.dll @ 0x180581730` explicitly warns `true` stalls the main thread around every texture deallocation (`0x180115f30` `CThreadRWLock_FastRead` write-lock + `ThreadAtomicNotifyAll` per texture). Dormant in Match 1; detonates in Matches 2–3 when VRAM eviction runs. **Fixed**: removed override (reverted to Valve default `false`) and reverted `vulkan_batch_size` to default `500`.
2. **32 GiB RAM Oversubscription + `watermark_scale_factor=10` (CRITICAL)**: Systemd cgroups proved Deadlock peaks `12.3–13.8 GiB` in multi-game sessions and gets **`1.0–1.9 GiB` swapped into `zstd`-`zram0`** (with `Hyprland` `55 MiB` swapped, `53,275` `allocstall`s, `26,901` `compact_stall`s, `33.65s` PSI full memory freeze). **Fixed**: added `vm.watermark_scale_factor = 125` and `kernel.sched_autogroup_enabled = 0` to `apply-arch-system-cleanup.sh` (kept `compaction_proactiveness = 0` and `zram0` `zstd` `3.82×` per Adversarial Audit).
3. **Dec 17 Unoptimized Addons + Stale Backup Bug (HIGH / FATAL script bug)**: Swapped `pak03_dir.vpk` (559 MB, 33 × 4K textures) and `pak02_dir.vpk` (132.5 MB) bypassed `perf_mods`, and `optimize_grimoire_vpks.py:261` risked overwriting `pak03` without backing up due to a stale Dec-12 Paige backup in that slot. **Fixed**: added SHA-256 stale-backup archiving in `optimize_grimoire_vpks.py`, then re-optimized (`991.3 MB → 468.0 MB`, **-523.4 MB** + 248 particles).
4. **Post-Match Diagnostics Logger (`deadlock_diag.py`, `deadlock-diag-wrap.sh`)**: Added 100% online-safe session telemetry logging VRAM/GTT, desktop VRAM, `deadlock.exe` RSS/Swap/`renderD128` VMAs, `wineserver` FDs, `Hyprland` Swap, per-match `/proc/vmstat` + PSI deltas, buddy high-order blocks, `zram0`, and `console.log` VMA defrag counters into `diag_logs/`.

### Round-5 Shipped Heroic Survivors & Empirical A/B Results
- **`H3a` (Mod 2 v3 `SHEET v8` particle flipbook unlock @ 1024px + world `_blend`/`_height` @ 1024px)**: `70/70` `SHEET v8` UVs verified normalized; saved an additional **-183.5 MB** (`2,184` textures, `11.49 GB → 1.92 GB`, **-9.57 GB** total). All `13,340 / 13,340` resources pass `Source2Viewer-CLI --test` with 0 errors.
- **`H2` (Mod 5 v3 scoped SOS pruning)**: `soundsystem.dll @ 0x1801bf470` executes `memcpy` *before* `input_execute <= 0`; stripped 38 internal reverb ops in child stacks (keeping `public` intact) + 2 dead debug sphere ops in `citadel_base_3d`.
- **`H8` (scoped `/dev/cpu_dma_latency` `15 µs` C2 guard)**: Held open inside `deadlock_diag.py --watch` only while Deadlock runs (user in `realtime` group).
- **`H4a` (`radv_prefer_2d_swizzle_for_3d_storage = true`, REVERTED in `~/.drirc`)**: Initial unfiltered `tick>5` A/B appeared positive (`-0.204 ms/f`), but strict in-window `40000..42000` tick-filtered A/B proved P99.9 regressed `+3.28–4.40 ms` across 3/3 rounds and block-bootstrap mean CI crossed zero. Reverted cleanly in `~/.drirc`.
- **`H1` (`r_vulkan_sw_cmd_lists "0"`, FALSIFIED & REJECTED)**: Interleaved `+timedemoquit` A/B proved **`-18.44%` FPS regression** (`73.13 → 59.65 FPS`, `+2.932 ms/f`, 95% CI `[+2.870, +2.991] ms`, `p = 0.0002`) as scattering Vulkan calls across `GlobPool` inflated `libvulkan_radeon.so` 3.3× (`5.6% → 18.4%`).
- **Additional Round-5 Traps Killed by Adversarial Audit**: `vm.compaction_proactiveness=20`, `zram0 zstd→lz4`, stripping QoLLock `QOLStorageBridge`, deleting `foz_cache.foz` (135K unique shaders), `RADV_PERFTEST=pswave32,cswave32` & disabling Steam Fossilize, `sc_mesh_mesh_shaders 1` (0 `_ms` shaders shipped), `sc_layer_batch_threshold_fullsort 64` (inverted), `sc_use_clear_subrect 1` (breaks DCC/HTILE fast clears), `VertexBufferPoolSizeMB 128` (pins 128 MiB VRAM), `VulkanUseExternalSubpassDependency 1` (adds pure extra barriers), `amdgpu.vm_update_mode=3`, `PIPEWIRE_LATENCY=256/48000`, `snd_report_audio_nan 0`, `panorama_enable_secondary_layout_pass false`, Mod 4 v6 `dl_midtown` bloom/env_blend strips.

---

## Round 6 — Multi-Auditor Heroic Research, Gate #0, Custom PGO+ThinLTO RADV, `scx_source2` eBPF & Linux 7.3.8 `dmem` QoS

### Gate #0 Empirical Bottleneck Proofs (`bench_gate0.sh`, 10 Hz AMDGPU/CPU Telemetry)
- **GPU Bottleneck Falsified ($H_C$ rejected):** During active rendering (`gpu_busy >= 30%`, `n=292` samples) in heavy `40000..42000` teamfight replay, RX 6650 XT averaged **`67.8%` GPU busy (`P50 70%`, `P95 89%`), `4.6%` mem busy, `1,600 MHz` SCLK (of `2,765 MHz` DPM max), `41.6 W` (of `150 W` cap max)** — proving Deadlock is decisively **CPU-bound** on this rig. Combined with Round 4's `perf_profile/perf_samples.txt` 3-TID decomposition (`MainThrd` `12.53%` #1 single thread + 3× `VKRenderThread` `7.95%/3.40%/3.38%` + 11× `GlobPool` `64.75%` + `AudioMixer` `6.60%` = 16 hot threads on 6 physical cores; Gate #0's own `perf record` was blocked by `perf_event_paranoid=2`), ACO shader/VRS compiler forks (`H-4`) were cleanly aborted.
- **QoLLock v4.1.1 JS P99 Cost Isolated (`n=1` exploratory):** Removing `pak04_dir.vpk` dropped `Javascript` (`744` samples @ `3.258 ms` P99) to `0`, cut `PanoramaUI` P99 **`6.961 → 4.305 ms (-2.656 ms)`**, and improved total frametime `71.97 → 72.79 FPS (+1.14%)`, `P95 18.63 → 17.87 ms`, **`P99 21.46 → 20.21 ms (-1.25 ms)`**.
- **`-threads` Sweep (`n=1` exploratory):** `-threads 6` regressed `-3.7%` (`69.31 FPS`, proving `GlobPool` cannot be starved to 6 threads); `-threads 8` (`-0.36%`) and `-threads 10` (`-0.23%`) were flat on mean with slightly tighter P99/P99.9.

### Shipped Heroic Builds & Confirmatory A/B Results
1. **Heroic #1 — Custom Deadlock-Specialized Mesa RADV `26.3.1` (`VK_DRIVER_FILES`-scoped via `deadlock-diag-wrap.sh`):**
   - Arch's stock `/usr/lib/libvulkan_radeon.so` shipped GCC 16 baseline `x86-64` with **`0` `popcnt` instructions**, `6,881` `endbr64` NOPs, and `libgcc_s:__popcountdi2`.
   - Applied two upstream-grade spec-legal RADV patches (`radv_descriptor_pool.{h,c}` + `radv_descriptor_set.c` **per-pool deduplicated `layout->vk.ref_cnt` cache** eliminating cross-core atomic `lock addl/subl` contention in linear pools; `radv_descriptor_update_template.c` **hoisted-switch descriptor template loop** — independently verified bug-free by Final Verification Auditor A), then built with **Clang 23 ThinLTO + `-march=znver3` + `-fcf-protection=none` + Warm-Cache Steady-State Instrumented PGO** (`2.70B` live Deadlock counts; top profiled functions: `#1 radv_AllocateDescriptorSets 63.1M`, `#2/#3 radv_get_user_sgpr_loc/info 56.2M`, `#7 radv_UpdateDescriptorSetWithTemplate 22.5M`).
   - Binary verification (`radv_heroic/libvulkan_radeon.so` vs `/usr/lib/libvulkan_radeon.so`): `popcnt: 0 → 394`, `endbr64: 6,881 → 5`, `%ymm` AVX2 instructions: `3,961 → 24,286` (`vp*`: `5,341 → 20,971`), `__popcountdi2: 1 → 0`.
   - **Confirmatory 3-Round Interleaved A/B (`bench_heroic_radv_ab.sh`, `N = 6,003` paired frames, tick-filtered `40000..42000`):**
     - **AVG FPS:** `71.78 → 72.68 FPS` (**`+1.24%`**, won **3/3** rounds)
     - **Paired Mean Delta:** **`-0.171 ms/f`**, Moving-Block Bootstrap (`blk=50`) 95% CI **`[-0.302, -0.045] ms`**, **`p = 0.0088`** (true Politis-Romano stationary bootstrap `E[L]=50`: `[-0.323, -0.031] ms`, `p = 0.0172`). *Caveat:* per-round mean deltas attenuated across `ABABAB` order (`-0.310 → -0.131 → -0.072 ms`; run-pair `n=3` `t = -2.38, p = 0.140`), while reverse-order `BA` pairs remained negative (`-0.298 / -0.061 ms`) and **P95** wins held rock-steady across all 3 rounds (`-0.631, -0.590, -0.549 ms`).
     - **P95 & VProf Rendering Specificity:** P95 `18.41 → 17.82 ms` (**`-0.59 ms`**, 3/3 rounds); VProf `Client Rendering` P95 `-0.831 ms`, `Frame Boundary` P95 `-0.892 ms`, `Present_RenderDevice` P95 `0.908 → 0.332 ms` (`-63.4%`); negative control `Client Simulation` `ActiveAvg` unchanged (`+0.042 ms`, `ActiveP95 -0.069 ms`). P99/P99.9 flat (`+0.33 / +1.00 ms`, 1/3 each).
2. **Heroic #2 — Linux 7.3.8 `cgroup v2 dmem` VRAM QoS + `memory.min` + Hyprland Gaming Toggle (`apply-round6-heroic-system.sh`, `deadlock-diag-wrap.sh`, `deadlock-gamemode.sh`):**
   - Root-caused `19,261` persistent `renderD128` VMAs (`80/160/320/640 KiB`) to `radv_amdgpu_cs_get_initial_size = 20*1024*4 = 80 KiB` + 2× IB growth.
   - Uses a top-level systemd slice `/etc/systemd/system/deadlock-qos.slice` (direct child of root -> zero parent clamping of `dmem.min`/`memory.min`, immune to `user.slice` systemd reconciliation!) with `dmem.min = 6.4 GiB`, `dmem.low = 7.0 GiB`, `memory.min = 8 GiB`, `memory.low = 12 GiB` + strictly-validated `/usr/local/bin/deadlock-join-qos` helper (and hierarchical `MemoryLow=512M` systemd drop-ins for Hyprland). Targets Match 3's `3,319 MiB` PCIe 3.0 x8 GTT spill (`session_20261218_132752.log`) and `955 MiB` `DEADLOCK_SWAPPED` / `1,918 ms` `PSI_MEM_FREEZE` (`session_20261218_232842.log`).
3. **Heroic #4 — Custom CO-RE eBPF Scheduler `scx_source2` (Post-Audit Hardened v2, `heroic_builds/scx_source2/scx_source2`):**
   - Compiled cleanly against Linux `7.3.8` BTF (`vmlinux.h`): `MainThrd` → golden `Core 1 (cpu1, prefcore=186)` (wakeup-only preemption so CPU 1 kworkers never starve), dynamic 1-core SMT guard on `cpu7` (tracked by `mainthrd_pid` + CPU 1 check; kicked ONLY on `!runnable` block), bounded anti-starvation for `SCX_DSQ_GLOBAL` & `DSQ_BG`, cpumask-checked Core 0 quarantine, idle-CPU wakeup kicks, and `.exit` kernel-ejection reporting.
4. **Heroic #3 (`winevulkan` Win64 Batched Ring + `vkUpdateDescriptorSetWithTemplate`):** Documented full blueprint in `heroic_builds/winevulkan_ring/README.md` (`BLOCKED_ON_MINGW_SYSROOT` until `mingw-w64-gcc` is installed).
5. **Unified Sudo Apply Script (`apply-round6-heroic-system.sh`):** Packages the Zen 3 gaming boot entry (`spectre_v2_user=prctl tsa=off spec_rstack_overflow=off vmscape=off init_on_alloc=0` + `bootctl set-oneshot` note for `timeout 0`), Zen 3 hardware-coalesced mTHP (`32/64/128 KiB = inherit`), top-level `deadlock-qos.slice` + `deadlock-join-qos`, `/etc/gamemode.ini` `pin_cores=0-11` fix, B450 xHCI IRQ 41 isolation to `cpu0`, stdlib-only optional `--apply-lact-gpu`, and `scx_source2` systemd unit.
