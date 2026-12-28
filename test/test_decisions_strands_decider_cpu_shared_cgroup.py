from __future__ import annotations

from types import SimpleNamespace

from test_decisions_strands_launcher_wire import _GIB, _host, _load

_SCOPE = "/sys/fs/cgroup/user.slice/strands.scope"


def _shared_cgroup(used_gib: int) -> dict[str, str]:
    return {
        "/proc/cpuinfo": "processor\t: 0\nflags\t\t: fpu sse2 avx2\n",
        "/proc/meminfo": f"MemTotal: {64 << 20} kB\nMemAvailable: {48 << 20} kB\n",
        "/proc/self/cgroup": "0::/user.slice/strands.scope\n",
        f"{_SCOPE}/cgroup.controllers": "memory pids\n",
        f"{_SCOPE}/memory.max": f"{32 * _GIB}\n",
        f"{_SCOPE}/memory.current": f"{used_gib * _GIB}\n",
    }


def _launcher_dtype(files: dict[str, str]) -> str:
    fake_open, fake_os = _host(64, files, sysconf=True)
    namespace = _load({"open": fake_open, "os": fake_os, "sys": SimpleNamespace(platform="linux")})
    return namespace["_dtype"]("cpu")


def test_a_32_gib_cgroup_with_16_gib_in_use_keeps_bfloat16() -> None:
    assert _launcher_dtype(_shared_cgroup(used_gib=16)) == "bfloat16"


def test_the_same_cgroup_with_room_for_one_peak_loads_float32() -> None:
    assert _launcher_dtype(_shared_cgroup(used_gib=2)) == "float32"
