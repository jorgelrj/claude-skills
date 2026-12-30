"""The machine reading and the hold on new starts, for a campaign's nodes and a fleet's new workers (#392).
$TEMPO_CAMPAIGN_MACHINE (tests) names a JSON file that replaces the probes."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import tempo_os
import tempo_procs

# the `campaign.*` keys a hold reads, with defaults.yaml's values: a campaign's settings and a fleet's record
DEFAULTS = {"min_free_pct": 10, "swap_growth_mb": 512, "max_swap_pct": 60, "critical_swap_pct": 100,
            "max_load": 1.5, "hold_max_minutes": 30}

EMULATOR_RE = re.compile(r"qemu-system|emulator\s+-avd|/emulator(\s|$)|Simulator\.app|xcrun\s+simctl\s+boot")


def machine(emulators=True):
    """{"free_pct", "swap_mb", "ram_mb", "load_per_cpu", "emulators"}; a signal that cannot be read is null (no hold from it).
    $TEMPO_CAMPAIGN_MACHINE names a JSON file that replaces the probes."""
    f = os.environ.get("TEMPO_CAMPAIGN_MACHINE")
    if f:
        try:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            return {"free_pct": d.get("free_pct"), "swap_mb": d.get("swap_mb"), "ram_mb": d.get("ram_mb"),
                    "load_per_cpu": d.get("load_per_cpu"), "emulators": int(d.get("emulators") or 0)}
        except (OSError, ValueError):
            pass
    out = {"free_pct": None, "swap_mb": None, "ram_mb": None, "load_per_cpu": None, "emulators": 0}

    def sh(cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    try:
        if sys.platform == "darwin":
            # free + inactive + speculative pages over the installed memory, as tempo_run.free_mb reads it (not
            # memory_pressure's "free percentage", the kernel's distance from killing processes)
            vm, total = sh(["vm_stat"]), sh(["sysctl", "-n", "hw.memsize"]).strip()
            ps = re.search(r"page size of (\d+) bytes", vm)
            pages = [re.search(rf"Pages {k}:\s*(\d+)", vm) for k in ("free", "inactive", "speculative")]
            if total.isdigit() and int(total) > 0:
                out["ram_mb"] = int(total) // (1024 * 1024)
            if ps and total.isdigit() and int(total) > 0 and all(pages):
                out["free_pct"] = int(100 * sum(int(x.group(1)) for x in pages) * int(ps.group(1)) / int(total))
            m = re.search(r"used\s*=\s*([\d.]+)([MG])", sh(["sysctl", "vm.swapusage"]))
            if m:
                out["swap_mb"] = int(float(m.group(1)) * (1024 if m.group(2) == "G" else 1))
        elif sys.platform == "win32":  # no swap and no load average there: their holds stay off
            total, free = tempo_os.memory() or (0, 0)
            if total:
                out["ram_mb"], out["free_pct"] = total, int(100 * free / total)
        elif Path("/proc/meminfo").exists():
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, v = line.partition(":")
                info[k] = int(v.split()[0]) if v.split() else 0
            if info.get("MemTotal"):
                out["ram_mb"] = info["MemTotal"] // 1024
                out["free_pct"] = int(100 * info.get("MemAvailable", 0) / info["MemTotal"])
            if "SwapTotal" in info:
                out["swap_mb"] = (info["SwapTotal"] - info.get("SwapFree", 0)) // 1024
        if hasattr(os, "getloadavg") and os.cpu_count():
            out["load_per_cpu"] = round(os.getloadavg()[0] / os.cpu_count(), 2)
    except (OSError, ValueError):
        pass
    if not emulators:
        return out
    try:
        out["emulators"] = sum(1 for p in tempo_procs.snapshot().values() if EMULATOR_RE.search(p.get("command") or ""))
    except Exception:  # no process table: no emulator hold
        pass
    return out


def swap_pct(m):
    """Used swap as a percent of installed memory (macOS grows its swap files, so their total says nothing), else
    None."""
    if m.get("swap_mb") is None or not m.get("ram_mb"):
        return None
    return int(100 * m["swap_mb"] / m["ram_mb"])


def swap_over(m, settings, key):
    """The reason used swap is at or over settings[key] percent, else None."""
    top, got = int(settings.get(key) or 0), swap_pct(m)
    if not top or got is None or got < top:
        return None
    return f"swap: {m['swap_mb']} MB used, {got}% of memory (max {top})"


def machine_hold(m, settings, samples, t):
    """The reason the machine holds new starts, else None. samples: [[t, swap_mb], ...] kept by the caller."""
    lo = int(settings.get("min_free_pct") or 0)
    if lo and m.get("free_pct") is not None and m["free_pct"] < lo:
        return f"memory: {m['free_pct']}% free (min {lo})"
    full = swap_over(m, settings, "max_swap_pct")
    if full:
        return full
    grow = int(settings.get("swap_growth_mb") or 0)
    if grow and m.get("swap_mb") is not None:
        old = [s for s in samples if s[0] <= t - 300]
        if old and m["swap_mb"] - old[-1][1] >= grow:
            return f"swap: grew {m['swap_mb'] - old[-1][1]} MB in {int((t - old[-1][0]) // 60)} min (max {grow})"
    top = float(settings.get("max_load") or 0)
    if top and m.get("load_per_cpu") is not None and m["load_per_cpu"] > top:
        return f"load: {m['load_per_cpu']:g} per CPU (max {top:g})"
    return None
