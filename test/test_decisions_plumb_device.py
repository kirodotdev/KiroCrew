"""The Plumb-4B launcher's device (MPS when torch can use it) and dtype choice.

The launcher runs in the model's own environment and imports torch and jevk5 at
module level, so these tests read its source and load only the definitions they
need, with a stand-in torch and model class.
"""

from __future__ import annotations

import ast
import io
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any

import pytest

_PLUMB = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "decisions"
    / "local_servers"
    / "plumb_cpu.py"
)


def _tree() -> ast.Module:
    return ast.parse(_PLUMB.read_text(encoding="utf-8"))


def _load(names: set[str], namespace: dict, constants: tuple[str, ...] = ()) -> dict:
    defs: list[ast.stmt] = [
        node for node in _tree().body if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    assert {d.name for d in defs if isinstance(d, ast.FunctionDef)} == names
    defs += [
        node
        for node in _tree().body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id in constants for t in node.targets)
    ]
    code = compile(ast.Module(body=defs, type_ignores=[]), str(_PLUMB), "exec", dont_inherit=True)
    # Executes definitions parsed from a tracked repository file, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return namespace


def _torch(mps: Any) -> Any:
    def is_available() -> bool:
        if isinstance(mps, BaseException):
            raise mps
        return bool(mps)

    return SimpleNamespace(
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=is_available)),
        bfloat16="bf16",
        float32="f32",
    )


def _device(mps: Any) -> str:
    return _load({"_model_device"}, {"torch": _torch(mps)})["_model_device"]()


def test_mps_is_chosen_when_torch_can_use_it() -> None:
    assert _device(True) == "mps"


def test_cpu_without_mps() -> None:
    assert _device(False) == "cpu"


def test_cpu_when_the_mps_probe_raises() -> None:
    assert _device(RuntimeError("no Metal device")) == "cpu"


def test_cpu_when_this_torch_has_no_mps_backend() -> None:
    namespace = {"torch": SimpleNamespace(backends=SimpleNamespace())}
    assert _load({"_model_device"}, namespace)["_model_device"]() == "cpu"


class _Model:
    def __init__(self, fail_on: set[str], calls: list[dict]) -> None:
        self.fail_on = fail_on
        self.calls = calls

    def __call__(self, weights: str, **kwargs: Any) -> Any:
        self.calls.append({"weights": weights, **kwargs})
        if kwargs["device"] in self.fail_on:
            raise RuntimeError(f"cannot load on {kwargs['device']}")
        return SimpleNamespace(device=kwargs["device"])


_DTYPE_FNS = {"_cpu_lacks_native_bf16", "_float32_fits", "_dtype"}
_CONSTANTS = ("FLOAT32_PEAK_BYTES", "FLOAT32_RAM_FACTOR")
_GIB = 1 << 30
# The reporter's CPU: AVX-512 without bf16 (Xeon Platinum 8175M), two cores.
_NO_BF16 = "processor\t: 0\nflags\t\t: fpu sse2 avx2 avx512f avx512bw\n" * 2
# A machine that holds a float32 load: physical memory and a cgroup v2 scope.
_ROOMY = {
    "/proc/cpuinfo": _NO_BF16,
    "/proc/self/cgroup": "0::/user.slice/plumb.scope\n",
    "/sys/fs/cgroup/user.slice/plumb.scope/cgroup.controllers": "memory pids\n",
    "/sys/fs/cgroup/user.slice/plumb.scope/memory.max": f"{120 * _GIB}\n",
    "/sys/fs/cgroup/user.slice/plumb.scope/memory.high": f"{108 * _GIB}\n",
    "/sys/fs/cgroup/user.slice/memory.max": "max\n",
}


def _host(files: Mapping[str, str | bytes], ram_gib: float = 184.7, sysconf: bool = True) -> dict:
    """``open`` and ``os`` for the launcher's reads: *files* by path, nothing else.

    A text-mode open decodes and translates newlines the way ``open`` does.
    """

    def fake_open(path: str, mode: str = "r", **kwargs: Any) -> IO[Any]:
        if path not in files:
            raise FileNotFoundError(path)
        value = files[path]
        raw = io.BytesIO(value if isinstance(value, bytes) else value.encode())
        if "b" in mode:
            return raw
        return io.TextIOWrapper(raw, encoding=kwargs.get("encoding"), errors=kwargs.get("errors"))

    pages = int(ram_gib * _GIB) // 4096
    fake_os: Any = SimpleNamespace()
    if sysconf:
        fake_os.sysconf = lambda name: {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": 4096}[name]
    return {"open": fake_open, "os": fake_os, "sys": SimpleNamespace(platform="linux")}


def _dtype(device: str, files: Mapping[str, str | bytes], **host: Any) -> str:
    return _load(_DTYPE_FNS, _host(files, **host), _CONSTANTS)["_dtype"](device)


def test_float32_on_a_cpu_without_native_bf16_that_holds_it() -> None:
    assert _dtype("cpu", _ROOMY) == "float32"


@pytest.mark.parametrize(
    ("files", "host"),
    [
        pytest.param(
            {**_ROOMY, "/proc/cpuinfo": _NO_BF16 + "flags\t: avx512_bf16\n"}, {}, id="bf16-core"
        ),
        pytest.param(
            {**_ROOMY, "/proc/cpuinfo": "flags\t: avx2 amx_bf16 amx_tile\n"}, {}, id="amx"
        ),
        pytest.param({**_ROOMY, "/proc/cpuinfo": "Features\t: fp asimd\n"}, {}, id="aarch64"),
        pytest.param(
            {k: v for k, v in _ROOMY.items() if k != "/proc/cpuinfo"}, {}, id="no-cpuinfo"
        ),
        pytest.param(_ROOMY, {"ram_gib": 64}, id="small-machine"),
        pytest.param(_ROOMY, {"sysconf": False}, id="no-sysconf"),
        pytest.param(
            {**_ROOMY, "/sys/fs/cgroup/user.slice/memory.high": f"{20 * _GIB}\n"},
            {},
            id="parent-high",
        ),
        pytest.param(
            {**_ROOMY, "/sys/fs/cgroup/user.slice/plumb.scope/memory.max": "junk\n"},
            {},
            id="unreadable-limit",
        ),
        pytest.param({**_ROOMY, "/proc/self/cgroup": "4:memory:/docker/x\n"}, {}, id="cgroup-v1"),
        pytest.param(
            {k: v for k, v in _ROOMY.items() if not k.endswith("cgroup.controllers")},
            {},
            id="no-cgroup2-dir",
        ),
    ],
)
def test_bfloat16_unless_every_condition_holds(files: dict[str, str], host: dict) -> None:
    assert _dtype("cpu", files, **host) == "bfloat16"


#: Each kind of name a group's path can hold. The kernel prints the path raw, so a
#: newline, which would end the line, is left out.
_GROUP_NAMES = {
    "plain": b"ab",
    "space": b"a b",
    "tab": b"a\tb",
    "backslash": b"a\\b",
    "carriage return": b"a\rb",
    "vertical tab": b"a\x0bb",
    "form feed": b"a\x0cb",
    "next line": "a\u0085b".encode(),
    "no-break space": "a\u00a0b".encode(),
    "line separator": "a\u2028b".encode(),
    "not UTF-8": b"a\xffb",
}


@pytest.mark.parametrize("kind", list(_GROUP_NAMES))
def test_a_group_path_holding_each_kind_of_byte_is_read(kind: str) -> None:
    group = b"/user.slice/" + _GROUP_NAMES[kind] + b"/plumb.scope"
    scope = "/sys/fs/cgroup" + group.decode(errors="surrogateescape")
    files: dict[str, str | bytes] = {
        "/proc/cpuinfo": _NO_BF16,
        "/proc/self/cgroup": b"0::" + group + b"\n",
        f"{scope}/cgroup.controllers": "memory pids\n",
        f"{scope}/memory.max": f"{120 * _GIB}\n",
    }
    assert _dtype("cpu", files) == "float32"
    files[f"{scope}/memory.high"] = f"{20 * _GIB}\n"
    assert _dtype("cpu", files) == "bfloat16"


def _job_limit_reader(job_limit: Any) -> Any:
    """A stand-in for the ctypes job read: a limit in GiB, ``None``, or an error to raise."""

    def read() -> int | None:
        if isinstance(job_limit, BaseException):
            raise job_limit
        return None if job_limit is None else int(job_limit * _GIB)

    return read


def _windows_dtype(
    monkeypatch: pytest.MonkeyPatch,
    *,
    machine: str = "AMD64",
    bf16: bool = False,
    amx: bool = False,
    ram_gib: float = 128,
    psutil: str = "ok",
    probes: str = "ok",
    job_limit: Any = None,
) -> str:
    cpu = SimpleNamespace(
        _is_avx512_bf16_supported=lambda: bf16, _is_amx_tile_supported=lambda: amx
    )
    if probes == "missing":
        cpu = SimpleNamespace()
    elif probes == "raise":
        cpu._is_avx512_bf16_supported = lambda: (_ for _ in ()).throw(RuntimeError("cpuinfo"))
    namespace = {
        **_host({}, sysconf=False),
        "sys": SimpleNamespace(platform="win32"),
        "platform": SimpleNamespace(machine=lambda: machine),
        "torch": SimpleNamespace(cpu=cpu),
        "_windows_job_memory_limit": _job_limit_reader(job_limit),
    }
    total = int(ram_gib * _GIB)
    fake_psutil = SimpleNamespace(virtual_memory=lambda: SimpleNamespace(total=total))
    if psutil == "raise":
        fake_psutil.virtual_memory = lambda: (_ for _ in ()).throw(RuntimeError("psutil"))
    monkeypatch.setitem(sys.modules, "psutil", None if psutil == "missing" else fake_psutil)
    return _load(_DTYPE_FNS, namespace, _CONSTANTS)["_dtype"]("cpu")


@pytest.mark.parametrize(
    "host",
    [
        pytest.param({"ram_gib": 96}, id="96-gib-no-job-limit"),
        pytest.param({"ram_gib": 128}, id="128-gib-no-job-limit"),
        pytest.param({"job_limit": 24}, id="job-limit-at-the-peak"),
        pytest.param({"job_limit": 83.2}, id="default-job-limit"),
    ],
)
def test_windows_x86_without_native_bf16_that_holds_it_loads_float32(
    monkeypatch: pytest.MonkeyPatch, host: dict[str, Any]
) -> None:
    assert _windows_dtype(monkeypatch, **host) == "float32"


@pytest.mark.parametrize(
    "host",
    [
        pytest.param({"bf16": True}, id="bf16-core"),
        pytest.param({"amx": True}, id="amx"),
        pytest.param({"machine": "ARM64"}, id="arm64"),
        pytest.param({"ram_gib": 95.9}, id="small-machine"),
        pytest.param({"psutil": "missing"}, id="no-psutil"),
        pytest.param({"psutil": "raise"}, id="psutil-raises"),
        pytest.param({"probes": "missing"}, id="torch-without-probes"),
        pytest.param({"probes": "raise"}, id="probe-raises"),
        pytest.param({"job_limit": 20}, id="job-limit-below-the-peak"),
        pytest.param({"job_limit": OSError("QueryInformationJobObject")}, id="job-unreadable"),
    ],
)
def test_windows_keeps_bfloat16_unless_every_condition_holds(
    monkeypatch: pytest.MonkeyPatch, host: dict[str, Any]
) -> None:
    assert _windows_dtype(monkeypatch, **host) == "bfloat16"


def test_the_apple_gpu_keeps_bfloat16() -> None:
    assert _dtype("mps", _ROOMY) == "bfloat16"


def test_the_float32_factor_is_the_presets_recommendation_factor() -> None:
    from kiro_crew.decisions.local_models import RECOMMEND_RAM_FACTOR

    assert _load(set(), {}, _CONSTANTS)["FLOAT32_RAM_FACTOR"] == RECOMMEND_RAM_FACTOR


def _load_model(
    mps: Any, fail_on: set[str], files: dict[str, str] | None = None
) -> tuple[Any, list[dict], str]:
    calls: list[dict] = []
    log = io.StringIO()
    namespace = {
        "torch": _torch(mps),
        "JevK5": _Model(fail_on, calls),
        **_host(files or {}),
        "sys": SimpleNamespace(platform="linux", stderr=log),
    }
    loaded = _load(_DTYPE_FNS | {"_model_device", "_load_model"}, namespace, _CONSTANTS)
    return loaded["_load_model"]("/weights"), calls, log.getvalue()


def test_model_loads_on_mps_in_bfloat16_without_graphs() -> None:
    model, calls, log = _load_model(True, set())

    assert model.device == "mps"
    assert calls == [{"weights": "/weights", "device": "mps", "dtype": "bf16", "graphs": False}]
    assert "device=mps" in log


def test_model_loads_on_cpu_without_mps() -> None:
    model, calls, log = _load_model(False, set())

    assert model.device == "cpu"
    assert [c["device"] for c in calls] == ["cpu"]
    assert "device=cpu" in log


def test_a_cpu_load_without_native_bf16_is_float32_and_says_so() -> None:
    model, calls, log = _load_model(False, set(), _ROOMY)

    assert [c["dtype"] for c in calls] == ["f32"]
    assert "device=cpu dtype=float32" in log


def test_a_failed_mps_load_falls_back_to_cpu() -> None:
    model, calls, log = _load_model(True, {"mps"})

    assert model.device == "cpu"
    assert [c["device"] for c in calls] == ["mps", "cpu"]
    assert all(c["graphs"] is False for c in calls)
    assert "device=cpu" in log


def test_a_failed_cpu_load_is_not_retried() -> None:
    with pytest.raises(RuntimeError, match="cannot load on cpu"):
        _load_model(False, {"cpu"})


def test_the_launcher_builds_its_model_through_the_device_choice() -> None:
    source = ast.unparse(_tree())
    assert "model = _load_model(args.weights)" in source
    assert "device='cpu', dtype=torch.bfloat16" not in source.replace('"', "'")


def test_the_job_limit_read_uses_the_kernel_layout_platform_compat_uses() -> None:
    """The launcher's copy of ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION`` matches the shared one."""
    import ctypes
    from ctypes import wintypes

    from kiro_crew.platform_compat_native import _JobObjectExtendedLimitInformation

    reader = next(
        node
        for node in _tree().body
        if isinstance(node, ast.FunctionDef) and node.name == "_windows_job_memory_limit"
    )
    classes = [node for node in reader.body if isinstance(node, ast.ClassDef)]
    namespace: dict[str, Any] = {"ctypes": ctypes, "wintypes": wintypes}
    code = compile(ast.Module(body=classes, type_ignores=[]), str(_PLUMB), "exec")
    # Executes class definitions parsed from a tracked repository file, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    ours, shared = namespace["_Extended"], _JobObjectExtendedLimitInformation
    assert ctypes.sizeof(ours) == ctypes.sizeof(shared)
    for field in ("ProcessMemoryLimit", "JobMemoryLimit"):
        assert getattr(ours, field).offset == getattr(shared, field).offset
    assert ours.BasicLimitInformation.offset == shared.BasicLimitInformation.offset
