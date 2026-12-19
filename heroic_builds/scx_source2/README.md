# scx_source2

License: **GPL-2.0** (required for Linux kernel BPF `sched_ext` programs).

A small CO-RE eBPF `sched_ext` scheduler written for Source 2's threading layout in Deadlock (`MainThrd`, three `VKRenderThread`s, 11 `GlobPool/*` workers, and `AudioMixer`).

## How it works

When you start `scx_source2`, the userspace loader scans `/sys/devices/system/cpu/` for `amd_pstate_prefcore_ranking` (falling back to `cpuinfo_max_freq`), L3 cache / CCD IDs, and `thread_siblings_list`. It fills the BPF `.rodata` tables before loading the program, so the same binary adapts to 6C/12T, 8C/16T (including X3D), dual-CCD, and non-SMT CPUs.

- `MainThrd` goes to the highest-ranked physical core, with preemption only on wakeup (`SCX_ENQ_WAKEUP`). On slice rollover it joins the tail so per-CPU kworkers on that core cannot starve.
- While `MainThrd` is running on that core, its SMT sibling is deferred so `MainThrd` keeps the full core to itself. The sibling gets kicked when `MainThrd` blocks (`!runnable`), leaving it free during idle gaps.
- `VKRenderThread` and `GlobPool/*` prefer the remaining physical cores on the same L3 CCD before spilling onto SMT siblings.
- While Deadlock is active (within a 2-second window of `MainThrd`/`VKRenderThread` activity), `AudioMixer` and noisy background apps (`firefox`, `chrome`, `steamwebhelper`, `Discord`, `spotify`, `ckb-next`, etc.) are quarantined to the lowest-ranked core (or secondary CCD if present).
- Per-CPU dispatch counters guarantee `DSQ_SYS` and `DSQ_BG` keep making progress under 100% combat load.

In live gameplay `perf` captures on Arch Linux 7.3.8, `scx_source2` lowered kernel `cycles:k` from `9.42%` (under `scx_lavd`) down to `6.54%` (`-30.6%` relative), mostly by skipping `futex_wake` BPF trampolines and `bpf_task_storage_get`.

## Requirements

- Linux 6.12+ with `CONFIG_SCHED_CLASS_EXT=y` and `/sys/kernel/btf/vmlinux`
- `clang`, `bpftool`, `libbpf`, `libelf`, `zlib`

## Build and run

```bash
make
# Check what topology it picked for your CPU before attaching:
./scx_source2 --print-topology

# Stop any active scx scheduler first (e.g. sudo systemctl stop scx), then attach:
sudo ./scx_source2
```
