#!/usr/bin/env python3
"""
Summarize & compare MangoHud CSV replay benchmark logs from ~/deadlock-perf-mods/bench_logs/.
Reports AVG FPS, 1% low, 0.1% low, P99/P99.9 frametime (ms), GPU load %, CPU load %, and VRAM (GB).
"""

import csv
import glob
import os
import statistics
import sys

LOG_DIR = os.path.expanduser("~/deadlock-perf-mods/bench_logs")


def percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolation percentile matching numpy.percentile (pure stdlib)."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * (p / 100.0)
    lo = int(k)
    hi = min(lo + 1, n - 1)
    frac = k - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def analyze_csv(path: str) -> None:
    ft: list[float] = []
    gpu: list[float] = []
    cpu: list[float] = []
    vram_gib: list[float] = []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        # Skip MangoHud 2-line hardware metadata header
        lines = [l for l in f if l.strip()]
    hdr_idx = next(
        (i for i, l in enumerate(lines) if l.lstrip().lower().startswith(("fps,", "frametime,"))),
        None,
    )
    if hdr_idx is None:
        print(f"Skipping unreadable log: {path}")
        return
    rdr = csv.DictReader(lines[hdr_idx:])
    for row in rdr:
        try:
            ms = float(row.get("frametime") or 0)
            if ms > 0.1:
                ft.append(ms)
            if row.get("gpu_load"):
                gpu.append(float(row["gpu_load"]))
            if row.get("cpu_load"):
                cpu.append(float(row["cpu_load"]))
            # MangoHud v0.8.4 writes `gpu_vram_used` in GiB; older logs wrote `vram` in MiB.
            raw_vram = row.get("gpu_vram_used")
            if raw_vram:
                val = float(raw_vram)
                vram_gib.append(val / 1024.0 if val > 64.0 else val)
            elif row.get("vram"):
                val = float(row["vram"])
                vram_gib.append(val / 1024.0 if val > 64.0 else val)
        except ValueError:
            continue
    if not ft:
        print(f"No frametime samples in {path}")
        return
    s = sorted(ft)
    avg_ms = statistics.fmean(s)
    p99_ms = percentile(s, 99.0)
    p999_ms = percentile(s, 99.9)
    n1 = max(1, int(len(s) * 0.01))
    n01 = max(1, int(len(s) * 0.001))
    low1_fps = 1000.0 / statistics.fmean(s[-n1:])
    low01_fps = 1000.0 / statistics.fmean(s[-n01:])
    avg_fps = 1000.0 / avg_ms

    if gpu:
        gpu_sorted = sorted(gpu)
        g_str = f"GPU {statistics.fmean(gpu_sorted):4.1f}% (p95 {percentile(gpu_sorted, 95.0):4.1f}%)"
    else:
        g_str = "GPU n/a"
    c_str = f"CPU {statistics.fmean(cpu):4.1f}%" if cpu else "CPU n/a"
    v_str = f"VRAM {max(vram_gib):.2f} GB" if vram_gib else "VRAM n/a"
    print(f"{os.path.basename(path)} ({len(s)} frames):")
    print(f"  FPS : AVG {avg_fps:6.1f} | 1% low {low1_fps:6.1f} | 0.1% low {low01_fps:6.1f}")
    print(f"  FT  : AVG {avg_ms:5.2f} ms | P99 {p99_ms:5.2f} ms | P99.9 {p999_ms:5.2f} ms")
    print(f"  HW  : {g_str} | {c_str} | {v_str}")


def main() -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    files = sys.argv[1:] if len(sys.argv) > 1 else sorted(glob.glob(os.path.join(LOG_DIR, "*.csv")))
    if not files:
        print(f"No CSV logs found in {LOG_DIR}. Press Shift+F2 during a Deadlock replay to record a 60s log.")
        return
    for p in files:
        analyze_csv(p)


if __name__ == "__main__":
    main()
