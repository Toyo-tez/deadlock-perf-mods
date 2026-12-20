# deadlock-perf-mods

A set of Python scripts, a Mesa RADV patch, and a small `sched_ext` BPF scheduler I built to push Valve's Deadlock closer to 141 FPS on a Ryzen 5 5600 and an RX 6650 XT (8 GB) running Arch Linux. The goal was to keep the game looking like itself: cloth sim stays on, hero outlines and ability telegraphs stay intact, XeGTAO High and CMAA2 stay on, and there is no color-grading LUT tint.

This repo only ships scripts and source code. It reads your local Deadlock install and builds the modded VPK on your machine, so no Valve game files are bundled here. Nothing in here touches `maps/*.vpk`, gameplay `.vdata_c`, game DLLs, physics `surfaceproperties.vsurf_c`, or hitboxes. Every generated resource in the full 9-module build passes `Source2Viewer-CLI --test` (`13,340 / 13,340`, 0 errors) with full CRC32 checks.

---

## Quick start (AppImage, Windows EXE, or git clone)

### Option 1: Download a standalone release (easiest)

Grab the build for your OS from the [Releases](https://github.com/unkarelian/deadlock-perf-mods/releases/latest) page:

- **Linux (`Deadlock-Perf-Patcher-x86_64.AppImage`):**
  ```bash
  chmod +x Deadlock-Perf-Patcher-x86_64.AppImage
  ./Deadlock-Perf-Patcher-x86_64.AppImage
  ```
- **Windows (`Deadlock-Perf-Patcher-Windows-x64.exe`):**
  Download and double-click the `.exe`. It opens the local patcher UI in your browser, looks up your Steam library automatically, and disables Linux-only kernel/driver buttons.

Python, `numpy`, and LZ4/ZSTD support are bundled inside both releases, so you do not need to install any packages or clone this repo. Close Deadlock first, check the `citadel/` path, pick which modules you want, and hit **Apply Selected Patches**.

Before letting you run anything in the Linux Stack tab, the patcher checks your OS, GPU vendor, kernel (`sched_ext`, BTF, `dmem` cgroup), systemd/bootloader layout, and installed build tools, and locks out actions your setup does not support. On Linux AppImage runs, helper scripts and backups live in `~/.local/share/deadlock-perf-mods` so your Steam launch wrapper keeps working after you close the window.

### Option 2: Run from a git clone

```bash
./patcher_gui.py
```

The GUI only uses the Python 3 standard library (`build_vram_texture_mod.py` needs `numpy` and `liblz4`) and opens a loopback web UI on `127.0.0.1` in your browser. From that window you can also:
- Verify the installed VPK with `Source2Viewer-CLI --test` (if you have it installed)
- Uninstall everything cleanly and revert `gameinfo.gi`
- Build `scx_source2` and preview the CPU topology it picked for your chip
- Build the patched Mesa RADV library
- Apply the Linux `dmem` VRAM QoS slice via `pkexec`
- Copy the Steam Launch Options string with your real path filled in

To build the AppImage yourself from source:

```bash
bash ./packaging/build-appimage.sh
```

If you prefer the terminal, run:

```bash
bash ./rebuild-and-install.sh
```

Re-run either the GUI or `rebuild-and-install.sh` after big Deadlock patches. To undo everything:

```bash
bash ./uninstall.sh
```

---

## What is in here

### 1. Source 2 VPK optimizer (Linux & Windows)

The repo includes pure-Python Source 2 binary parsers (`kv3_util.py`, `vpk_util.py`, `vtex_opt.py`) that read Valve's `citadel/pak01_dir.vpk`, run 9 modular build scripts, and merge the output into one standard chunked VPK set (`citadel/perf_mods/pak01_dir.vpk` + 256 MiB data chunks, which avoids Source 2's 2 GiB signed 32-bit VPK offset bug).

| Module | Script | Scope | What it changes |
|---|---|---|---|
| **Mod 1** | `build_panorama_hud_mod.py` | 128 `.vcss_c` | Strips Gaussian world-blur, decorative CSS loops, and HUD shadows. Functional lock-on, channel, and loading states stay untouched. |
| **Mod 2** | `build_vram_texture_mod.py` | 2,184 `.vtex_c` (`11.49 GB -> 1.92 GB`) | Lossless mip-chain truncation and flat `4x4` collapse: 4K world albedos down to 2K, normals to 1K (with a 256px short-axis guard for trim sheets), PBR masks and non-sheet particles to 512px, `SHEET v8` flipbooks and `_blend`/`_height` maps to 1024px, Panorama BGRA UI to 1080p Lanczos. Saves 9.57 GB of VRAM texture weight. |
| **Mod 3** | `build_particle_perf_mod.py` | 10,301 `.vpcf_c` (9,552 rewritten) | Prunes decorative particle leaves (Seven's ult, Smoke Bomb, Pocket's ult, trails, and ability telegraphs are protected), drops 1,059 dead `RERL` refs, sets `m_flDiffuseAmount = 0.0` on 4,514 self-lit renderers, and coarsens 25 marching-cubes `C_OP_RenderBlobs` by `1.45x`. |
| **Mod 4** | `build_material_perf_mod.py` | 533 `.vmat_c` (`pbr.vfx` `673 -> 612` pipelines) | Consolidates shader static combos strictly to Valve-shipped `(shader, F_combo, INSG)` triples, byte-verified against `INSG` so there are no red wireframes. Heroes, Shrine, Golden Statues, Powerup Tomes, and ability AoE decals stay untouched. |
| **Mod 5** | `build_audio_perf_mod.py` | 46 `.vmix_c` / `.vsndstck_c` / `.vsndevts_c` | Strips 775 dead DSP meter/debug nodes and 38 dead internal reverb ops, skips per-gunshot and OBB ambient SteamAudio dimension probes, bypasses 2D UI HRTF, and adjusts `Base.Mod.StatusEffect` (22) and `occlusion_interval` (0.25). |
| **Mod 6** | `build_model_perf_mod.py` | 58 `.vmdl_c` (15.2 MB) | Static world prop and breakable debris LOD tweaks only. Zero heroes, lane troopers, or neutral camps. |
| **Mod 7** | `build_postprocess_mod.py` | 8 `.vpost_c` | Removes the `-0.585` edge vignette, keeps `m_bHasColorCorrection = False`, raises the Hable white point to `8.5` at zero GPU cost, and tightens bloom so neon glows stay crisp. |
| **Mod 9** | `build_animgraph2_mod.py` | 72 `.vnmgraph_c` | Short-circuits 46 NPC IK, 14 NPC LookAt, 102 hero foot IK, and 51 hero head LookAt nodes while keeping hero weapon `hand_L/R` IK and watcher eye tracking. |
| **Mod 10** | `build_hud_3d_strip_mod.py` | 11 files | Nulls 7 decorative HUD 3D particle panels and collapses `#HeroScenePanel` (shop 3D stutter), `#KillStreakParticlePanel`, and `.stat_fx`. |

Three helper scripts tie the VPK stack together:
- `apply_gameinfo.py` adds `Game citadel/perf_mods` below `citadel/addons`, sets verified client-only ConVars (`fps_max 141`, dynamic shadow casts off, grass/clutter off), and shrinks the startup `SceneSystem` shadow atlas to 256px D16. It also declares explicit `Mod`/`Write` entries for `citadel` and `core` in the SearchPaths block — the engine derives path IDs `MOD` and `DEFAULT_WRITE_PATH` from the first `Game` entry, so without these explicit lines the patched `Game citadel/perf_mods` would become `MOD` and the engine would fail to find `user_keys_default` (fatal "unable to read default keybindings configuration"). It backs up your original `gameinfo.gi` first.
- `optimize_grimoire_vpks.py` runs lossless 1080p caps, particle compilation, and QoLLock CSS/JS trims on any active `citadel/addons/*.vpk` files you use, storing backups in `grimoire-orig-backups/`.
- `merge_perf_vpk.py` packs whatever modules were built into the single chunked VPK under `citadel/perf_mods/`.

### 2. `scx_source2` BPF scheduler (Linux 6.12+)

Located in [heroic_builds/scx_source2/](heroic_builds/scx_source2/README.md). Deadlock splits its work across 16 hot threads (`MainThrd`, three `VKRenderThread`s, `AudioMixer`, and 11 `GlobPool` workers). `scx_source2` reads your CPU's `amd_pstate_prefcore_ranking` (falling back to max clock), L3 cache/CCD IDs, and SMT sibling pairs at startup, then pins `MainThrd` to the top core, guards its SMT sibling only while `MainThrd` is actually running, spreads render and pool threads across the rest of the CCD, and parks `AudioMixer` plus noisy desktop apps (browsers, `steamwebhelper`, Discord) on the lowest-ranked core.

In live gameplay `perf` captures, switching from `scx_lavd` to `scx_source2` dropped kernel `cycles:k` from `9.42%` to `6.54%` (`-30.6%` relative), mostly because it avoids `futex_wake` BPF trampolines.

```bash
make -C heroic_builds/scx_source2
./heroic_builds/scx_source2/scx_source2 --print-topology
```

### 3. Mesa RADV descriptor-pool patch + PGO recipe (Linux / AMD)

Located in [heroic_builds/radv_patches/](heroic_builds/radv_patches/README.md). Two small spec-legal patches against Mesa `26.3.1`: a per-pool deduplicated `layout->vk.ref_cnt` cache for linear descriptor pools (cuts cross-core atomic cache-line bouncing) and a hoisted-switch loop in `radv_UpdateDescriptorSetWithTemplate`.

Stock Arch `/usr/lib/libvulkan_radeon.so` builds with baseline `x86-64` (`0` `popcnt` instructions, `6,881` `endbr64` NOPs). Building the patched library with Clang ThinLTO, `-march=native`, and warm-cache PGO gave `+1.24%` average FPS (3/3 interleaved replay rounds, `N = 6,003` frames), `-0.59 ms` P95 frametime, and `-63.4%` on `Present_RenderDevice` P95 (`0.908 -> 0.332 ms`).

```bash
./heroic_builds/radv_patches/build-radv-heroic.sh --no-pgo
```

### 4. Linux 7.x `cgroup v2 dmem` VRAM QoS & diagnostics

- `apply-round6-heroic-system.sh` sets up a top-level `/deadlock-qos.slice` protecting 80% of your discrete GPU's VRAM (`dmem.min`) and 8 GiB of RAM (`memory.min`) from browser/compositor eviction, enables Zen 3 mTHP (`32kB/64kB/128kB`), and installs `/usr/local/bin/scx_source2` if compiled. It also writes a separate `arch-gaming.conf` boot entry without touching your default `arch.conf`. Read that script before running it: `arch-gaming.conf` turns off optional CPU speculative mitigations (`tsa=off`, `spec_rstack_overflow=off`, `vmscape=off`, `init_on_alloc=0`), which is a tradeoff meant only for a dedicated gaming box.
- `apply-arch-system-cleanup.sh` and `apply-frontier-linux-tuning.sh` hold the sysctl latency settings (`vm.watermark_scale_factor=125`, `compaction_proactiveness=0`, `fq_codel + bbr`), `iommu=pt zswap.enabled=0`, `khugepaged/defrag=0`, and Ethernet Pause-frame disable.
- `deadlock-diag-wrap.sh` and `deadlock_diag.py` automatically load the patched RADV ICD (if built), migrate Deadlock out of Steam's `reaper` scope into `/deadlock-qos.slice` before Vulkan initializes, hold `/dev/cpu_dma_latency` at `15 us` while the game is open (keeps Zen 3 out of `C2` sleep), and drop post-match VRAM/GTT/RAM/swap/PSI logs into `diag_logs/`.
- `deadlock-gamemode.sh` is an optional Hyprland toggle that disables a secondary display (`DEADLOCK_SECONDARY_MONITOR=HDMI-A-1`) and pauses compositor blur, shadows, and animations while you play.

### 5. `winevulkan` batched command-ring notes

[heroic_builds/winevulkan_ring/README.md](heroic_builds/winevulkan_ring/README.md) documents our `perf` findings on `winevulkan.dll` / `ntdll.so` Unix thunk overhead (`95.1%` batchable void calls) and the ring-buffer patch layout if you have `mingw-w64-gcc` and Wine source handy.

---

## Steam launch options (Linux / Proton)

```bash
LD_PRELOAD="" DISABLE_VK_LAYER_VALVE_steam_overlay_1=1 PROTON_USE_XALIA=0 MESA_SHADER_CACHE_MAX_SIZE=12G PROTON_ENABLE_WAYLAND=1 WINE_QPC_TSC_UNORDERED=1 gamemoderun ~/deadlock-perf-mods/deadlock-diag-wrap.sh %command% -vulkan -nojoy -condebug +exec autoexec
```

Adjust `~/deadlock-perf-mods` if you cloned somewhere else (or copy it straight from the Patcher GUI).

---

## Findings & licenses

All A/B numbers, bug postmortems, and failed experiments (like `-threads 6` losing `3.7%`, `r_vulkan_sw_cmd_lists=0` losing `18.44%`, and the inverted `vulkan_unpause_workers_after_each_texture_deallocation` stall) are logged in [docs/CHANGELOG_AND_FINDINGS.md](docs/CHANGELOG_AND_FINDINGS.md).

- Python/shell tooling and [heroic_builds/radv_patches/](heroic_builds/radv_patches/): **MIT**
- [heroic_builds/scx_source2/](heroic_builds/scx_source2/): **GPL-2.0** (required for Linux kernel BPF `sched_ext`)
- Full text in [LICENSE](LICENSE).
