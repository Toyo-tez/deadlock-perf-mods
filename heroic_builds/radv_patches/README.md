# Mesa RADV Deadlock Descriptor-Pool Patch & Warm-PGO Build Recipe

License: **MIT** (matching upstream [Mesa 3D](https://gitlab.freedesktop.org/mesa/mesa)).

## What `radv-deadlock-descriptor-opt.patch` Does

Two spec-legal Vulkan RADV optimizations targeting Source 2's hot multi-threaded `VKRenderThread` descriptor path (tested on Mesa `26.3.1`):

1. **Per-Pool Deduplicated `layout->vk.ref_cnt` Cache (`radv_descriptor_pool.{h,c}`, `radv_descriptor_set.c`)**
   - For linear descriptor pools (`pool->host_memory_base != NULL`), avoids repeated cross-core atomic `lock addl`/`lock subl` on `radv_descriptor_set_layout->vk.ref_cnt` every time thousands of transient sets share the same layout.
   - Instead, each linear pool acquires one reference per distinct layout (deduplicated per pool) and releases them cleanly on pool reset/destroy.
   - Completely spec-legal under `VK_KHR_maintenance1` / linear pool lifetime guarantees.

2. **Hoisted-Switch Descriptor Update Template Loop (`radv_descriptor_update_template.c`)**
   - Hoists the descriptor-type branch out of the per-descriptor inner loop in `radv_update_descriptor_set_with_template` and provides `assume(set != NULL)`, eliminating repeated per-element switch dispatch and dead null-checks in the hot template update path.

## Why Build With Clang ThinLTO + `-march=native` + Warm-Cache PGO?

Stock Arch Linux `/usr/lib/libvulkan_radeon.so` is compiled with GCC baseline `x86-64` (no `popcnt`, `libgcc_s:__popcountdi2` calls, `6,881` `endbr64` CET NOPs, minimal AVX2).

Rebuilding with Clang ThinLTO + `-march=native` + Warm-Cache Steady-State PGO (training on steady-state gameplay, not cold shader compiles):
- `popcnt`: `0 -> 394`, `endbr64`: `6,881 -> 5`, AVX2 `%ymm` ops: `3,961 -> 24,286`, `__popcountdi2`: `1 -> 0`
- Live `perf`: `__memcmp_avx2_movbe` dropped `2.57% -> 0.04%`, `radv_get_user_sgpr_*` inlined to `0%`
- Confirmatory 3-round interleaved Deadlock replay A/B (`N = 6,003` paired frames):
  - **Mean FPS:** `71.78 -> 72.68 FPS` (`+1.24%`, 3/3 rounds, `-0.171 ms/f`)
  - **P95 frametime:** `18.41 -> 17.82 ms` (`-0.59 ms`, 3/3 rounds)
  - **`Present_RenderDevice` P95:** `0.908 -> 0.332 ms` (`-63.4%`)
  - Negative control (`Client Simulation` `ActiveAvg`): unchanged (`+0.042 ms`)

## Quick Build

```bash
chmod +x build-radv-heroic.sh
# Fast ThinLTO + -march=native build (no PGO):
./build-radv-heroic.sh --no-pgo

# Full 2-stage Warm-Cache PGO + ThinLTO build:
./build-radv-heroic.sh
```
