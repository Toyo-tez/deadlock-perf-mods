# Mesa RADV descriptor-pool patch and build recipe

License: **MIT** (matches upstream [Mesa 3D](https://gitlab.freedesktop.org/mesa/mesa)).

## What the patch changes

`radv-deadlock-descriptor-opt.patch` applies cleanly to Mesa `26.3.1` and makes two spec-legal changes in RADV's descriptor hot path:

1. **Per-pool deduplicated `layout->vk.ref_cnt` cache** (`radv_descriptor_pool.{h,c}`, `radv_descriptor_set.c`): for linear descriptor pools (`pool->host_memory_base != NULL`), each pool takes one reference per distinct layout and releases them on pool reset or destroy. That avoids hammering `layout->vk.ref_cnt` with cross-core atomic `lock addl`/`lock subl` across thousands of transient descriptor sets.
2. **Hoisted switch in `radv_UpdateDescriptorSetWithTemplate`** (`radv_descriptor_update_template.c`): lifts the descriptor-type switch out of the inner per-descriptor loop and adds `assume(set != NULL)`.

## Why rebuild with Clang ThinLTO + `-march=native` + warm PGO

Arch Linux's stock `/usr/lib/libvulkan_radeon.so` is built with GCC baseline `x86-64`: zero `popcnt` instructions, `libgcc_s:__popcountdi2` calls, and `6,881` `endbr64` NOPs.

Rebuilding the patched RADV with Clang ThinLTO, `-march=native`, and warm-cache gameplay PGO changed the binary and live profile as follows:
- `popcnt`: `0 -> 394`, `endbr64`: `6,881 -> 5`, AVX2 `%ymm` ops: `3,961 -> 24,286`, `__popcountdi2`: `1 -> 0`
- Live `perf`: `__memcmp_avx2_movbe` fell from `2.57%` to `0.04%`, and `radv_get_user_sgpr_*` inlined away completely
- 3-round interleaved Deadlock replay A/B (`N = 6,003` paired frames):
  - Mean FPS: `71.78 -> 72.68 FPS` (`+1.24%`, 3/3 rounds, `-0.171 ms/f`)
  - P95 frametime: `18.41 -> 17.82 ms` (`-0.59 ms`, 3/3 rounds)
  - `Present_RenderDevice` P95: `0.908 -> 0.332 ms` (`-63.4%`)
  - Negative control (`Client Simulation` `ActiveAvg`): flat (`+0.042 ms`)

## Build

```bash
chmod +x build-radv-heroic.sh

# Fast ThinLTO + -march=native build (no PGO):
./build-radv-heroic.sh --no-pgo

# Full 2-stage warm-cache PGO + ThinLTO build:
./build-radv-heroic.sh
```
