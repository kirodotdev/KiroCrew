from __future__ import annotations

import os
import platform
import sys

LAUNCHER = "strands_decider_cpu.py"
FLOAT32_PEAK_BYTES = 28 << 30
FLOAT32_RAM_FACTOR = 1


def _x86_cpu_flags() -> list[set[str]]:
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as f:
            return [
                set(value.split())
                for key, _, value in (line.partition(":") for line in f)
                if key.strip() == "flags"
            ]
    except OSError:
        return []


def _float32_fits() -> bool:
    try:
        if os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") < (
            FLOAT32_RAM_FACTOR * FLOAT32_PEAK_BYTES
        ):
            return False
        if sys.platform == "darwin":
            return True
        with open("/proc/self/cgroup", "rb") as f:
            group = next(line[3:] for line in f.read().split(b"\n") if line.startswith(b"0::"))
        cgroup = "/sys/fs/cgroup" + group.decode(errors="surrogateescape").rstrip("/")
        with open(cgroup + "/cgroup.controllers", encoding="utf-8"):
            pass
        while True:
            for name in ("memory.max", "memory.high"):
                try:
                    with open(f"{cgroup}/{name}", encoding="utf-8") as f:
                        limit = f.read().strip()
                except FileNotFoundError:
                    continue
                if limit != "max" and int(limit) < FLOAT32_PEAK_BYTES:
                    return False
            if cgroup == "/sys/fs/cgroup":
                return True
            cgroup = cgroup.rsplit("/", 1)[0]
    except (AttributeError, OSError, StopIteration, ValueError):
        return False


def strands_loads_float32() -> bool:
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return False
    cpus = _x86_cpu_flags()
    if cpus and all(cpu & {"avx512_bf16", "amx_bf16"} for cpu in cpus):
        return False
    return _float32_fits()
