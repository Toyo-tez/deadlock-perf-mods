# `scx_source2` — Game-Aware `sched_ext` BPF Scheduler for Source 2 / Deadlock

License: **GPL-2.0** (required for Linux kernel BPF `sched_ext` programs).

## Overview

A minimal, zero-trampoline CO-RE eBPF `sched_ext` scheduler tailored to Source 2's 16-hot-thread architecture (`MainThrd`, 3× `VKRenderThread`, 11× `GlobPool/*`, `AudioMixer`).

At startup, the userspace loader auto-detects your CPU's physical cores, `amd_pstate_prefcore_ranking` (falling back to `cpuinfo_max_freq`), L3/CCD grouping, and SMT sibling pairs from `/sys/devices/system/cpu/`, so it adapts automatically to 6C/12T, 8C/16T (including X3D), dual-CCD, and non-SMT CPUs.

### Scheduling Policy
- **`MainThrd`:** Pinned to the highest-ranked (`prefcore`) physical core with wakeup-only preemption (`SCX_ENQ_WAKEUP` only, so per-CPU kworkers never starve on slice rollover).
- **Dynamic 1-Core SMT Guard:** While `MainThrd` is actively executing on its golden core, its SMT sibling is deferred so `MainThrd` gets 100% of core execution resources; the sibling is kicked **only** when `MainThrd` actually blocks (`!runnable`), never on 4 ms slice ticks.
- **`VKRenderThread` & `GlobPool/*`:** Placed across the remaining highest-ranked physical cores on the same L3 CCD before spilling to SMT siblings.
- **Background Quarantine:** While Deadlock is active (2 s idle timeout), `AudioMixer` and noisy desktop processes (`firefox`, `chrome`, `steamwebhelper`, `Discord`, `spotify`, `ckb-next`, etc.) are quarantined to the lowest-ranked core (on the secondary CCD if dual-CCD).
- **Bounded Anti-Starvation:** Per-CPU dispatch counters guarantee system tasks (`DSQ_SYS`) and quarantined tasks (`DSQ_BG`) can never starve even under 100% combat load.
- **Measured Kernel Overhead vs. `scx_lavd`:** Live `perf` during active Deadlock gameplay showed kernel `cycles:k` drop **`9.42% -> 6.54%` (`-30.6%` relative)** by avoiding `futex_wake` BPF trampolines and `bpf_task_storage_get`.

## Requirements
- Linux kernel 6.12+ with `CONFIG_SCHED_CLASS_EXT=y` and BTF (`/sys/kernel/btf/vmlinux`)
- `clang`, `bpftool`, `libbpf`, `libelf`, `zlib`

## Build & Run

```bash
make
# Preview detected CPU topology without attaching:
./scx_source2 --print-topology

# Attach (stop any existing scx scheduler first, e.g., sudo systemctl stop scx):
sudo ./scx_source2
```
