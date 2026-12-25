"""The Strands Decider launcher's ASGI gate and its dtype choice.

Strands Decider's engine runs one inference at a time, and the launcher also
admits one decision at a time: it refuses one that cannot start in time and
stops one whose client has closed the connection. Kiro Crew sends ``null`` for
an option with no rubric, and the v2 server reads it as no rubric, so the body
reaches the app as sent. The launcher runs in the model's own environment and
imports torch and strands_decider at module level, so these tests load only its
definitions from source and drive them as plain ASGI with no server.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.decisions.impl_systemone import _to_wire
from kiro_crew.decisions.types import Choice
from kiro_crew.testing.wait import await_until

_LAUNCHER = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "decisions"
    / "local_servers"
    / "strands_decider_cpu.py"
)
_NAMES = {
    "_OneAtATime",
    "_SlotClock",
    "_disk_waits",
    "_log_disk_waits",
    "_x86_cpu_flags",
    "_float32_fits",
    "_float32_headroom",
    "_dtype",
}
_CONSTANTS = {"FLOAT32_PEAK_BYTES", "FLOAT32_RAM_FACTOR"}


def _load(namespace: dict | None = None) -> dict:
    tree = ast.parse(_LAUNCHER.read_text(encoding="utf-8"))
    defs: list[ast.stmt] = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in _NAMES
    ]
    assert {d.name for d in defs if isinstance(d, (ast.FunctionDef, ast.ClassDef))} == _NAMES
    defs += [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id in _CONSTANTS for t in node.targets)
    ]
    # The launcher's own imports are not lifted, so the names its definitions
    # use are seeded here; compiling with dont_inherit keeps this module's
    # __future__ flags from deciding whether its annotations evaluate.
    namespace = {
        "Any": Any,
        "asyncio": asyncio,
        "threading": threading,
        "contextlib": contextlib,
        "sys": sys,
        "time": time,
        "_HOLDS_KEPT": 32,
        **(namespace or {}),
    }
    code = compile(
        ast.Module(body=defs, type_ignores=[]), str(_LAUNCHER), "exec", dont_inherit=True
    )
    # Executes definitions parsed from a tracked repository file, no external input.
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return namespace


_NS = _load()
_Gate = _NS["_OneAtATime"]


def test_the_client_sends_an_option_with_no_rubric_as_null() -> None:
    wire = _to_wire({}, "strands-decider-2b", [Choice(id="q", prompt="Which?", options=["a", "b"])])

    assert wire["questions"]["q"]["criteria"] == {"a": None, "b": None}
    assert wire["model"] == "strands-decider-2b"


def _cpuinfo_open(cpuinfo: str | None) -> Any:
    def fake_open(path: str, *_args: Any, **_kwargs: Any) -> io.StringIO:
        if path != "/proc/cpuinfo" or cpuinfo is None:
            raise FileNotFoundError(path)
        return io.StringIO(cpuinfo)

    return fake_open


def _dtype(cpuinfo: str | None, float32_fits: bool = True) -> str:
    namespace = _load({"open": _cpuinfo_open(cpuinfo)})
    namespace["_float32_fits"] = lambda: float32_fits
    namespace["_float32_headroom"] = lambda: True
    return namespace["_dtype"]("cpu")


_AMX = "flags\t: avx2 amx_bf16 amx_tile\n"
_NO_BF16 = "flags\t: fpu sse2 avx2 avx512f avx512bw\n"


@pytest.mark.parametrize(
    "cpuinfo",
    [
        pytest.param(_AMX * 2, id="amx"),
        pytest.param("flags\t: avx2 avx512f avx512_bf16\n", id="avx512-bf16"),
    ],
)
def test_bfloat16_on_an_x86_cpu_with_native_bf16(cpuinfo: str) -> None:
    assert _dtype(cpuinfo, float32_fits=True) == "bfloat16"


@pytest.mark.parametrize(
    "cpuinfo",
    [
        pytest.param(_NO_BF16 * 2, id="no-bf16"),
        pytest.param(_AMX + _NO_BF16, id="hybrid"),
        pytest.param("flags\t:\n", id="empty-flags"),
        pytest.param("Features\t: fp asimd bf16\n", id="aarch64"),
        pytest.param(None, id="no-cpuinfo"),
    ],
)
def test_any_other_cpu_is_float32_when_it_fits_and_bfloat16_when_not(
    cpuinfo: str | None,
) -> None:
    assert _dtype(cpuinfo, float32_fits=True) == "float32"
    assert _dtype(cpuinfo, float32_fits=False) == "bfloat16"


@pytest.mark.parametrize(
    ("cpuinfo", "flags"),
    [
        pytest.param(
            _AMX + _NO_BF16,
            [{"avx2", "amx_bf16", "amx_tile"}, {"fpu", "sse2", "avx2", "avx512f", "avx512bw"}],
            id="hybrid",
        ),
        pytest.param("Features\t: fp asimd bf16\n", [], id="aarch64"),
        pytest.param(None, [], id="no-cpuinfo"),
    ],
)
def test_the_gateway_reads_each_cpus_flags(
    monkeypatch: pytest.MonkeyPatch, cpuinfo: str | None, flags: list[set[str]]
) -> None:
    from kiro_crew.decisions import local_dtype

    monkeypatch.setattr(local_dtype, "open", _cpuinfo_open(cpuinfo), raising=False)
    assert local_dtype._x86_cpu_flags() == flags


_GIB = 1 << 30
_ROOMY_CGROUP = {
    "/proc/self/cgroup": "0::/user.slice/strands.scope\n",
    "/sys/fs/cgroup/user.slice/strands.scope/cgroup.controllers": "memory pids\n",
    "/sys/fs/cgroup/user.slice/strands.scope/memory.max": "max\n",
}


def _host(ram_gib: float, files: dict[str, str], sysconf: bool) -> tuple[Any, Any]:
    def fake_open(path: str, mode: str = "r", **_kwargs: Any) -> Any:
        if path not in files:
            raise FileNotFoundError(path)
        raw = io.BytesIO(files[path].encode())
        return raw if "b" in mode else io.TextIOWrapper(raw, encoding="utf-8")

    pages = int(ram_gib * _GIB) // 4096
    fake_os: Any = SimpleNamespace()
    if sysconf:
        fake_os.sysconf = lambda name: {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": 4096}[name]
    return fake_open, fake_os


def _float32_fits(
    ram_gib: float, platform: str, files: dict[str, str], sysconf: bool = True
) -> bool:
    fake_open, fake_os = _host(ram_gib, files, sysconf)
    namespace = _load({"open": fake_open, "os": fake_os, "sys": SimpleNamespace(platform=platform)})
    return namespace["_float32_fits"]()


def _gateway_float32_fits(
    monkeypatch: pytest.MonkeyPatch,
    ram_gib: float,
    platform: str,
    files: dict[str, str],
    sysconf: bool = True,
) -> bool:
    from kiro_crew.decisions import local_dtype

    fake_open, fake_os = _host(ram_gib, files, sysconf)
    monkeypatch.setattr(local_dtype, "open", fake_open, raising=False)
    monkeypatch.setattr(local_dtype, "os", fake_os)
    monkeypatch.setattr(local_dtype, "sys", SimpleNamespace(platform=platform))
    return local_dtype._float32_fits()


@pytest.mark.parametrize(
    ("ram_gib", "platform", "files"),
    [
        pytest.param(31.3, "linux", _ROOMY_CGROUP, id="linux-32gb"),
        pytest.param(32, "darwin", {}, id="mac-32gb"),
        pytest.param(28, "darwin", {}, id="mac-28gib"),
    ],
)
def test_float32_fits_a_machine_that_holds_one_float32_peak(
    monkeypatch: pytest.MonkeyPatch, ram_gib: float, platform: str, files: dict[str, str]
) -> None:
    assert _float32_fits(ram_gib, platform, files)
    assert _gateway_float32_fits(monkeypatch, ram_gib, platform, files)


@pytest.mark.parametrize(
    ("ram_gib", "platform", "files"),
    [
        pytest.param(24, "darwin", {}, id="mac-24gb"),
        pytest.param(16, "darwin", {}, id="mac-16gb"),
        pytest.param(15.3, "linux", _ROOMY_CGROUP, id="linux-16gb"),
        pytest.param(27.9, "linux", _ROOMY_CGROUP, id="linux-just-under-28gib"),
        pytest.param(
            64,
            "linux",
            {
                **_ROOMY_CGROUP,
                "/sys/fs/cgroup/user.slice/memory.high": f"{20 * _GIB}\n",
            },
            id="parent-memory-high",
        ),
        pytest.param(
            64,
            "linux",
            {
                **_ROOMY_CGROUP,
                "/sys/fs/cgroup/user.slice/strands.scope/memory.max": f"{20 * _GIB}\n",
            },
            id="cgroup-limit",
        ),
        pytest.param(
            64,
            "linux",
            {
                **_ROOMY_CGROUP,
                "/sys/fs/cgroup/user.slice/strands.scope/memory.max": f"{26 * _GIB}\n",
            },
            id="cgroup-limit-under-28gib",
        ),
        pytest.param(64, "linux", {"/proc/self/cgroup": "4:memory:/docker/x\n"}, id="cgroup-v1"),
        pytest.param(64, "linux", {}, id="no-proc"),
    ],
)
def test_float32_does_not_fit_below_one_float32_peak_or_an_unread_limit(
    monkeypatch: pytest.MonkeyPatch, ram_gib: float, platform: str, files: dict[str, str]
) -> None:
    assert not _float32_fits(ram_gib, platform, files)
    assert not _gateway_float32_fits(monkeypatch, ram_gib, platform, files)


def test_float32_does_not_fit_where_memory_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not _float32_fits(64, "win32", {}, sysconf=False)
    assert not _float32_fits(64, "linux", _ROOMY_CGROUP, sysconf=False)
    assert not _gateway_float32_fits(monkeypatch, 64, "win32", {}, sysconf=False)
    assert not _gateway_float32_fits(monkeypatch, 64, "linux", _ROOMY_CGROUP, sysconf=False)


_SCOPE = "/sys/fs/cgroup/user.slice/strands.scope"
_ROOMY_HOST = {
    "/proc/meminfo": f"MemTotal: {64 << 20} kB\nMemAvailable: {50 << 20} kB\n",
    "/proc/self/cgroup": "0::/user.slice/strands.scope\n",
    f"{_SCOPE}/memory.max": f"{48 * _GIB}\n",
    f"{_SCOPE}/memory.current": f"{4 * _GIB}\n",
}


def _float32_headroom(platform: str, files: dict[str, str]) -> bool:
    def fake_open(path: str, mode: str = "r", **_kwargs: Any) -> Any:
        if path not in files:
            raise FileNotFoundError(path)
        raw = io.BytesIO(files[path].encode())
        return raw if "b" in mode else io.TextIOWrapper(raw, encoding="utf-8")

    namespace = _load({"open": fake_open, "sys": SimpleNamespace(platform=platform)})
    return namespace["_float32_headroom"]()


def test_float32_has_headroom_where_free_memory_holds_one_peak() -> None:
    assert _float32_headroom("linux", _ROOMY_HOST)
    assert _float32_headroom("linux", {k: v for k, v in _ROOMY_HOST.items() if "memory." not in k})
    assert _float32_headroom("darwin", {})
    assert _float32_headroom(
        "linux",
        {
            **_ROOMY_HOST,
            "/proc/self/cgroup": "0::/\n",
            "/sys/fs/cgroup/memory.max": f"{40 * _GIB}\n",
            "/sys/fs/cgroup/memory.current": f"{4 * _GIB}\n",
        },
    )


@pytest.mark.parametrize(
    "files",
    [
        pytest.param(
            {**_ROOMY_HOST, "/proc/meminfo": f"MemAvailable: {20 << 20} kB\n"}, id="busy-host"
        ),
        pytest.param(
            {**_ROOMY_HOST, f"{_SCOPE}/memory.current": f"{30 * _GIB}\n"}, id="busy-cgroup"
        ),
        pytest.param(
            {
                **_ROOMY_HOST,
                f"{_SCOPE}/memory.max": "max\n",
                "/sys/fs/cgroup/user.slice/memory.high": f"{40 * _GIB}\n",
                "/sys/fs/cgroup/user.slice/memory.current": f"{20 * _GIB}\n",
            },
            id="busy-parent",
        ),
        pytest.param(
            {k: v for k, v in _ROOMY_HOST.items() if not k.endswith("memory.current")},
            id="no-memory-current",
        ),
        pytest.param(
            {k: v for k, v in _ROOMY_HOST.items() if k != "/proc/meminfo"}, id="no-meminfo"
        ),
        pytest.param(
            {
                **_ROOMY_HOST,
                "/proc/self/cgroup": "0::/\n",
                "/sys/fs/cgroup/memory.max": f"{40 * _GIB}\n",
                "/sys/fs/cgroup/memory.current": f"{20 * _GIB}\n",
            },
            id="busy-namespace-root",
        ),
        pytest.param({**_ROOMY_HOST, "/proc/meminfo": "MemAvailable:\n"}, id="short-meminfo"),
    ],
)
def test_float32_has_no_headroom_where_others_hold_the_memory(files: dict[str, str]) -> None:
    assert not _float32_headroom("linux", files)


def test_the_gateway_predicts_float32_where_the_launcher_lacks_headroom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.decisions import local_dtype

    monkeypatch.setattr(local_dtype, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(local_dtype, "platform", SimpleNamespace(machine=lambda: "x86_64"))
    monkeypatch.setattr(local_dtype, "_x86_cpu_flags", lambda: [{"avx2"}])
    monkeypatch.setattr(local_dtype, "_float32_fits", lambda: True)
    namespace = _load()
    namespace["_x86_cpu_flags"] = lambda: [{"avx2"}]
    namespace["_float32_fits"] = lambda: True
    namespace["_float32_headroom"] = lambda: False

    assert local_dtype.strands_loads_float32() is True
    assert namespace["_dtype"]("cpu") == "bfloat16"


def test_the_launcher_needs_headroom_for_float32() -> None:
    namespace = _load()
    namespace["_x86_cpu_flags"] = lambda: [{"avx2"}]
    namespace["_float32_fits"] = lambda: True
    namespace["_float32_headroom"] = lambda: False
    assert namespace["_dtype"]("cpu") == "bfloat16"
    namespace["_float32_headroom"] = lambda: True
    assert namespace["_dtype"]("cpu") == "float32"


def _create_app_keywords() -> dict[str, str]:
    tree = ast.parse(_LAUNCHER.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "create_app"
    ]
    assert len(calls) == 1
    return {k.arg: ast.unparse(k.value) for k in calls[0].keywords if k.arg}


def test_the_launcher_serves_the_model_in_the_chosen_dtype() -> None:
    keywords = _create_app_keywords()

    assert keywords["device"] == "device"
    assert keywords["dtype"] == "dtype"
    assert keywords["queue_timeout"] == "QUEUE_WAIT_SECS"
    source = ast.unparse(ast.parse(_LAUNCHER.read_text(encoding="utf-8")))
    assert source.count("dtype = _dtype(device)") == 2


def _code_of(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    first = fn.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        fn.body = fn.body[1:]
    return ast.unparse(fn)


@pytest.mark.parametrize("name", ["_x86_cpu_flags", "_float32_fits", "_float32_headroom"])
def test_both_launchers_carry_the_same_cpu_and_memory_reads(name: str) -> None:
    plumb = _LAUNCHER.with_name("plumb_cpu.py")

    assert _code_of(_LAUNCHER, name) == _code_of(plumb, name)


@pytest.mark.parametrize("name", ["_x86_cpu_flags", "_float32_fits"])
def test_the_gateway_reads_the_host_as_the_launcher_does(name: str) -> None:
    from kiro_crew.decisions import local_dtype

    assert _code_of(Path(local_dtype.__file__), name) == _code_of(_LAUNCHER, name)
    assert (local_dtype.FLOAT32_PEAK_BYTES, local_dtype.FLOAT32_RAM_FACTOR) == (28 << 30, 1)


@pytest.mark.parametrize(
    ("platform", "machine", "flags", "fits", "float32"),
    [
        ("darwin", "arm64", [], True, False),
        ("darwin", "arm64", [], False, False),
        ("darwin", "x86_64", [], True, True),
        ("linux", "x86_64", [{"avx2"}], True, True),
        ("linux", "x86_64", [{"avx2"}], False, False),
        ("linux", "x86_64", [{"amx_bf16"}, {"avx512_bf16"}], True, False),
        ("linux", "x86_64", [{"amx_bf16"}, {"avx2"}], True, True),
        ("linux", "aarch64", [], True, True),
        ("win32", "AMD64", [], False, False),
    ],
)
def test_the_gateway_predicts_the_launchers_dtype(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    machine: str,
    flags: list[set[str]],
    fits: bool,
    float32: bool,
) -> None:
    from kiro_crew.decisions import local_dtype

    monkeypatch.setattr(local_dtype, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(local_dtype, "platform", SimpleNamespace(machine=lambda: machine))
    monkeypatch.setattr(local_dtype, "_x86_cpu_flags", lambda: flags)
    monkeypatch.setattr(local_dtype, "_float32_fits", lambda: fits)
    device = "mps" if (platform, machine) == ("darwin", "arm64") else "cpu"
    namespace = _load()
    namespace["_x86_cpu_flags"] = lambda: flags
    namespace["_float32_fits"] = lambda: fits
    namespace["_float32_headroom"] = lambda: True

    assert local_dtype.strands_loads_float32() is float32
    assert (namespace["_dtype"](device) == "float32") is float32


def test_the_gateway_predicts_bfloat16_on_a_mac_whose_cpu_would_run_float32(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.decisions import local_dtype

    monkeypatch.setattr(local_dtype, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(local_dtype, "platform", SimpleNamespace(machine=lambda: "arm64"))
    monkeypatch.setattr(local_dtype, "_float32_fits", lambda: True)
    namespace = _load()
    namespace["_x86_cpu_flags"] = lambda: []
    namespace["_float32_fits"] = lambda: True
    namespace["_float32_headroom"] = lambda: True

    assert local_dtype.strands_loads_float32() is False
    assert namespace["_dtype"]("cpu") == "float32"


def test_float32_needs_one_float32_peak() -> None:
    tree = ast.parse(_LAUNCHER.read_text(encoding="utf-8"))
    values = {
        t.id: ast.unparse(n.value)
        for n in tree.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name) and t.id in ("FLOAT32_RAM_FACTOR", "FLOAT32_PEAK_BYTES")
    }
    assert values == {
        "FLOAT32_RAM_FACTOR": "1",
        "FLOAT32_PEAK_BYTES": "28 << 30",
    }


#: Admission wait for a request that must be admitted. It only bounds a run that
#: has lost its release; every ordering below is driven by events, not by time.
_LOST_RUN_SECS = 30.0
#: How long a held decision waits for its release before failing the test, so a
#: gate that admits a second decision fails instead of blocking the run.
_HOLD_BOUND_SECS = 5.0
_DECIDE = "/v1/systemone"


class _Inference:
    """Stand-in app: a decision holds until ``release`` is set; other routes do not."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.now = 0
        self.peak = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        self.now += 1
        self.peak = max(self.peak, self.now)
        self.entered.set()
        try:
            if scope["path"] == _DECIDE:
                await await_until(self.release, what="release signal")
            if self.fail:
                raise RuntimeError("inference failed")
            await send({"type": "http.response.start", "status": 200, "headers": []})
        finally:
            self.now -= 1


async def _call(gate: Any, path: str) -> Any:
    sent: list = []

    async def send(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    try:
        await gate({"type": "http", "path": path, "headers": []}, None, send)
    except RuntimeError:
        return "raised"
    return sent[0]["status"]


async def _yield_to_others() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def test_a_decision_that_cannot_start_in_time_is_refused_with_503() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        # The first decision holds the gate until both others have been refused.
        refused = await await_until(
            asyncio.gather(_call(gate, _DECIDE), _call(gate, _DECIDE)), what="both refused"
        )
        app.release.set()
        return await await_until(first, what="first decision finished"), list(refused), app.peak

    first, refused, peak = asyncio.run(main())

    assert first == 200
    assert refused == [503, 503]
    assert peak == 1


def test_decisions_that_fit_in_the_wait_run_one_after_another() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, _LOST_RUN_SECS)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        second = asyncio.create_task(_call(gate, _DECIDE))
        await _yield_to_others()
        running_while_held = app.now
        app.release.set()
        both = await await_until(asyncio.gather(first, second), what="both decisions finished")
        return list(both), running_while_held, app.peak

    outcomes, running_while_held, peak = asyncio.run(main())

    assert outcomes == [200, 200]
    assert running_while_held == 1
    assert peak == 1


def test_a_failed_inference_releases_the_gate() -> None:
    async def main() -> list:
        app = _Inference(fail=True)
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        return [await _call(gate, _DECIDE), await _call(gate, _DECIDE)]

    assert asyncio.run(main()) == ["raised", "raised"]


def test_other_routes_bypass_the_gate() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        held = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        # The decision still holds the gate, so a gated health check could only 503.
        health = await _call(gate, "/health")
        app.release.set()
        return await await_until(held, what="held decision finished"), health, app.peak

    held, health, peak = asyncio.run(main())

    assert (held, health) == (200, 200)
    assert peak == 2


class _Connection:
    """The server's side of one request: its body in three chunks, each after
    a suspension as a socket read has, then a disconnect once the client closes."""

    def __init__(self) -> None:
        self.pending = [
            {"type": "http.request", "body": b"{", "more_body": True},
            {"type": "http.request", "body": b" ", "more_body": True},
            {"type": "http.request", "body": b"}", "more_body": False},
        ]
        self.closed = asyncio.Event()
        self.told = asyncio.Event()
        self.sent: list = []

    async def receive(self):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0)
        if self.pending:
            return self.pending.pop(0)
        await await_until(self.closed, what="client close")
        self.told.set()
        return {"type": "http.disconnect"}

    async def send(self, message):  # type: ignore[no-untyped-def]
        self.sent.append(message)


class _Layers:
    """Stand-in Strands app: reads the body, then runs two model layers on a
    worker thread as its framework does, each after the launcher's layer hook."""

    def __init__(self) -> None:
        self.hook: Any = None
        self.entered = asyncio.Event()
        self.left = threading.Event()
        self.finished = 0

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        while (await receive()).get("more_body"):
            pass
        self.entered.set()
        await asyncio.to_thread(self._layers)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    def _layers(self) -> None:
        self.hook(None, ())
        # The first layer computes until the client has gone.
        assert self.left.wait(_HOLD_BOUND_SECS), "the client never left"
        self.hook(None, ())
        self.finished += 1


def test_a_decision_whose_client_left_stops_at_its_next_layer_and_frees_the_gate() -> None:
    async def main() -> tuple:
        app = _Layers()
        gate = _Gate(app, 0.01)
        assert hasattr(gate, "stop_if_client_gone"), "the gate has no check to run before a layer"
        app.hook = gate.stop_if_client_gone
        scope = {"type": "http", "path": _DECIDE, "headers": []}
        abandoned = _Connection()
        task = asyncio.create_task(gate(scope, abandoned.receive, abandoned.send))
        await await_until(app.entered, what="first layer")
        # The caller gives up while its decision is computing.
        abandoned.closed.set()
        await await_until(abandoned.told, what="disconnect delivered")
        app.left.set()
        await await_until(task, what="abandoned decision")
        # The next decision is admitted at once and, its client still there,
        # runs every layer.
        kept = _Connection()
        await gate(scope, kept.receive, kept.send)
        return abandoned.sent, kept.sent[0]["status"], app.finished, gate.lock.locked()

    abandoned, status, finished, locked = asyncio.run(main())

    assert abandoned == []
    assert status == 200 and finished == 1
    assert not locked


def test_a_decision_that_waited_for_disk_is_logged_and_other_routes_are_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The counters before and after the one decision; a second reading pair would
    # raise, so the ungated route takes none.
    readings = iter([(10, 0), (35_710, 5 << 30)])
    monkeypatch.setitem(_NS, "_disk_waits", lambda: next(readings))

    async def main() -> list:
        app = _Inference()
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        return [await _call(gate, "/health"), await _call(gate, _DECIDE)]

    assert asyncio.run(main()) == [200, 200]
    log = capsys.readouterr().err
    assert log.startswith("strands-decider-2b: decision took ")
    assert log.endswith(" s, 35700 major page faults, 5120 MiB read from disk\n")


def test_the_launcher_hooks_every_decoder_layer_before_it_serves() -> None:
    source = _LAUNCHER.read_text(encoding="utf-8")
    gate = source.find("gate = _OneAtATime(app, QUEUE_WAIT_SECS)")
    layers = source.find("for layer in app.state.engine.backend.model.model.language_model.layers:")
    hook = source.find("layer.register_forward_pre_hook(gate.stop_if_client_gone)")
    serve = source.find("uvicorn.run(gate,")
    assert -1 < gate < layers < hook < serve


def test_the_slot_clock_times_the_admitted_decision_and_attest_is_not_gated() -> None:
    async def main() -> tuple:
        app = _Inference()
        gate = _Gate(app, 0.01)
        first = asyncio.create_task(_call(gate, _DECIDE))
        await await_until(app.entered, what="first inference entered")
        busy_while_held = gate.clock.since is not None
        refused = await await_until(
            asyncio.ensure_future(_call(gate, _DECIDE)), what="second decision refused"
        )
        attest = await _call(gate, "/kirocrew-attest")
        holds_while_held = list(gate.clock.holds)
        app.release.set()
        await await_until(first, what="first decision finished")
        return busy_while_held, refused, attest, holds_while_held, gate.clock

    busy_while_held, refused, attest, holds_while_held, clock = asyncio.run(main())

    assert busy_while_held
    assert (refused, attest) == (503, 200)
    assert holds_while_held == []
    assert clock.since is None and len(clock.holds) == 1
    assert clock.headers()["X-KiroCrew-Busy-Ms"] == "0"


def test_the_slot_clock_stops_when_inference_fails() -> None:
    async def main() -> Any:
        app = _Inference(fail=True)
        app.release.set()
        gate = _Gate(app, _LOST_RUN_SECS)
        await _call(gate, _DECIDE)
        return gate.clock

    clock = asyncio.run(main())

    assert clock.since is None and len(clock.holds) == 1
