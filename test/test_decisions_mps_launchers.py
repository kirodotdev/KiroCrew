from __future__ import annotations

import ast
import io
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_SERVERS = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "decisions" / "local_servers"
_STRANDS = _SERVERS / "strands_decider_cpu.py"
_LAYA = _SERVERS / "laya_cpu.py"


def _function(path: Path, name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1
    return found[0]


def _load(path: Path, names: set[str], namespace: dict) -> dict:
    defs: list[ast.stmt] = [_function(path, name) for name in sorted(names)]
    code = compile(ast.Module(body=defs, type_ignores=[]), str(path), "exec", dont_inherit=True)
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return namespace


class _Mps:
    def __init__(self, available: Any, empty_raises: bool = False) -> None:
        self.available = available
        self.empty_raises = empty_raises
        self.emptied = 0
        self.calls: list[str] = []

    def is_available(self) -> bool:
        if isinstance(self.available, BaseException):
            raise self.available
        return bool(self.available)

    def empty_cache(self) -> None:
        self.calls.append("empty_cache")
        if self.empty_raises:
            raise RuntimeError("no MPS allocator")
        self.emptied += 1


def _torch(mps: Any, empty_raises: bool = False) -> Any:
    if mps is None:
        return SimpleNamespace(backends=SimpleNamespace())
    state = _Mps(mps, empty_raises)
    return SimpleNamespace(backends=SimpleNamespace(mps=state), mps=state)


def _without_docstring(fn: ast.FunctionDef) -> str:
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    return ast.dump(ast.Module(body=body, type_ignores=[]))


@pytest.mark.parametrize("name", ["_model_device", "_release_mps"])
def test_the_launchers_share_one_copy_of_each_device_helper(name: str) -> None:
    strands = _without_docstring(_function(_STRANDS, name))
    assert _without_docstring(_function(_LAYA, name)) == strands


_PROBES = [
    pytest.param(True, "mps", id="mps"),
    pytest.param(False, "cpu", id="no-mps"),
    pytest.param(RuntimeError("no Metal device"), "cpu", id="probe-raises"),
    pytest.param(None, "cpu", id="no-mps-backend"),
]


class _Loads:
    def __init__(self, fail_on: set[str], torch: Any) -> None:
        self.fail_on = fail_on
        self.torch = torch
        self.devices: list[str] = []
        self.dtypes: list[str] = []
        self.during_exception: list[bool] = []
        self.emptied_before: list[int] = []

    def load(self, device: str) -> None:
        self.devices.append(device)
        self.during_exception.append(sys.exc_info()[0] is not None)
        self.emptied_before.append(getattr(getattr(self.torch, "mps", None), "emptied", 0))
        if device in self.fail_on:
            raise RuntimeError(f"cannot load on {device}")


def _launcher_namespace(torch: Any, stderr: io.StringIO, **names: Any) -> dict:
    calls = getattr(getattr(torch, "mps", None), "calls", [])
    return {
        "torch": torch,
        "gc": SimpleNamespace(
            collect=lambda: calls.append(
                "collect during exception" if sys.exc_info()[0] is not None else "collect"
            )
        ),
        "sys": SimpleNamespace(stderr=stderr),
        "Any": Any,
        **names,
    }


def _strands(
    mps: Any,
    fail_on: frozenset[str] = frozenset(),
    empty_raises: bool = False,
    float32_fits: bool = False,
) -> tuple[Any, _Loads, str]:
    torch = _torch(mps, empty_raises)
    loads = _Loads(set(fail_on), torch)
    stderr = io.StringIO()

    def create_app(
        weights: str, *, device: str, dtype: str, model_name: str, queue_timeout: float
    ) -> Any:
        assert (weights, model_name, queue_timeout) == ("/w", "strands-decider-2b", 1.0)
        loads.dtypes.append(dtype)
        loads.load(device)
        return SimpleNamespace(device=device)

    namespace = _launcher_namespace(
        torch,
        stderr,
        create_app=create_app,
        QUEUE_WAIT_SECS=1.0,
        _x86_cpu_flags=lambda: [],
        _float32_fits=lambda: float32_fits,
        _float32_headroom=lambda: True,
    )
    names = {"_model_device", "_release_mps", "_dtype", "_create", "_load_app"}
    load = _load(_STRANDS, names, namespace)["_load_app"]
    return load("/w"), loads, stderr.getvalue()


@pytest.mark.parametrize(("mps", "device"), _PROBES)
def test_strands_loads_on_the_device_torch_can_use(mps: Any, device: str) -> None:
    app, loads, log = _strands(mps)
    assert app.device == device
    assert loads.devices == [device]
    assert log == f"strands-decider device={device} dtype=bfloat16\n"


def test_strands_retries_a_failed_mps_load_on_the_cpu_after_releasing_it() -> None:
    app, loads, log = _strands(True, fail_on=frozenset({"mps"}))
    assert app.device == "cpu"
    assert loads.devices == ["mps", "cpu"]
    assert loads.during_exception == [False, False]
    assert loads.emptied_before == [0, 1]
    assert loads.torch.mps.calls == ["collect", "empty_cache"]
    assert "loading on mps failed" in log
    assert log.endswith("strands-decider device=cpu dtype=bfloat16\n")


def test_strands_keeps_the_gpu_on_bfloat16_where_the_cpu_would_run_float32() -> None:
    app, loads, log = _strands(True, float32_fits=True)
    assert (app.device, loads.dtypes) == ("mps", ["bfloat16"])
    assert log == "strands-decider device=mps dtype=bfloat16\n"


def test_strands_picks_the_cpu_dtype_again_after_a_failed_mps_load() -> None:
    app, loads, log = _strands(True, fail_on=frozenset({"mps"}), float32_fits=True)
    assert (app.device, loads.dtypes) == ("cpu", ["bfloat16", "float32"])
    assert log.endswith("strands-decider device=cpu dtype=float32\n")


def test_strands_still_retries_on_the_cpu_when_emptying_the_cache_raises() -> None:
    app, loads, _ = _strands(True, fail_on=frozenset({"mps"}), empty_raises=True)
    assert app.device == "cpu"
    assert loads.devices == ["mps", "cpu"]


@pytest.mark.parametrize(
    ("mps", "fail_on"),
    [pytest.param(False, {"cpu"}, id="cpu-only"), pytest.param(True, {"mps", "cpu"}, id="both")],
)
def test_strands_raises_when_the_cpu_load_fails(mps: bool, fail_on: set[str]) -> None:
    with pytest.raises(RuntimeError, match="cannot load on cpu"):
        _strands(mps, fail_on=frozenset(fail_on))


class _Router:
    def __init__(
        self, loads: _Loads, lands_on: str | None, *, models: dict, device: str, max_loaded: int
    ) -> None:
        assert (models, max_loaded) == ({"english": "/w"}, 1)
        self.loads = loads
        self.asked = device
        self.lands_on = lands_on or device
        self._agents: dict = {}

    def preload(self, names: list[str]) -> None:
        assert names == ["english"]
        self.loads.load(self.asked)
        if self.lands_on != "unreadable":
            self._agents["english"] = SimpleNamespace(device=SimpleNamespace(type=self.lands_on))


def _laya(
    mps: Any, lands_on: str | None = None, fail_on: frozenset[str] = frozenset()
) -> tuple[_Router, _Loads, str]:
    torch = _torch(mps)
    loads = _Loads(set(fail_on), torch)
    stderr = io.StringIO()

    def router(**kwargs: Any) -> _Router:
        return _Router(loads, lands_on, **kwargs)

    def router_agent(r: _Router, name: str) -> Any:
        return r._agents.get(name)

    def agent_device(agent: Any) -> str | None:
        return agent.device.type if agent is not None else None

    namespace = _launcher_namespace(
        torch, stderr, Router=router, router_agent=router_agent, agent_device=agent_device
    )
    names = {"_model_device", "_release_mps", "_build_router", "_load_router"}
    load = _load(_LAYA, names, namespace)["_load_router"]
    return load("/w"), loads, stderr.getvalue()


@pytest.mark.parametrize(("mps", "device"), _PROBES)
def test_laya_asks_for_the_device_torch_can_use(mps: Any, device: str) -> None:
    router, loads, log = _laya(mps)
    assert router.asked == device
    assert loads.devices == [device]
    assert log == f"laya device={device}\n"


def test_laya_releases_the_gpu_and_logs_the_cpu_after_its_own_fallback() -> None:
    router, loads, log = _laya(True, lands_on="cpu")
    assert router.asked == "mps"
    assert loads.devices == ["mps"]
    assert router.loads.torch.mps.emptied == 1
    assert router.loads.torch.mps.calls == ["collect", "empty_cache"]
    assert log == "laya device=cpu\n"


def test_laya_on_the_gpu_keeps_its_cache() -> None:
    router, _, _ = _laya(True)
    assert router.loads.torch.mps.emptied == 0


def test_laya_retries_a_failed_mps_build_on_the_cpu_after_releasing_it() -> None:
    router, loads, log = _laya(True, fail_on=frozenset({"mps"}))
    assert router.asked == "cpu"
    assert loads.devices == ["mps", "cpu"]
    assert loads.during_exception == [False, False]
    assert loads.emptied_before == [0, 1]
    assert loads.torch.mps.calls == ["collect", "empty_cache"]
    assert "loading on mps failed" in log
    assert log.endswith("laya device=cpu\n")


@pytest.mark.parametrize(
    ("mps", "fail_on"),
    [pytest.param(False, {"cpu"}, id="cpu-only"), pytest.param(True, {"mps", "cpu"}, id="both")],
)
def test_laya_raises_when_the_cpu_build_fails(mps: bool, fail_on: set[str]) -> None:
    with pytest.raises(RuntimeError, match="cannot load on cpu"):
        _laya(mps, fail_on=frozenset(fail_on))


def test_laya_logs_the_asked_device_when_it_cannot_read_where_it_landed() -> None:
    _, _, log = _laya(True, lands_on="unreadable")
    assert log == "laya device=mps\n"


@pytest.mark.parametrize(
    ("path", "target", "call"),
    [
        pytest.param(_STRANDS, "app", "_load_app", id="strands"),
        pytest.param(_LAYA, "router", "_load_router", id="laya"),
    ],
)
def test_each_launcher_builds_its_model_through_the_device_helper(
    path: Path, target: str, call: str
) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    built = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and [t.id for t in node.targets if isinstance(t, ast.Name)] == [target]
    ]
    assert len(built) == 1
    assert isinstance(built[0], ast.Call) and getattr(built[0].func, "id", None) == call
