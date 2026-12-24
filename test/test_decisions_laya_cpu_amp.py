from __future__ import annotations

import ast
import io
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any

import pytest

_LAYA = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "decisions"
    / "local_servers"
    / "laya_cpu.py"
)

_NO_BF16 = "processor\t: 0\nflags\t\t: fpu sse2 avx2 avx512f avx512bw\n" * 2
_AMX = (
    "processor\t: 0\nflags\t\t: fpu avx512f avx512_bf16 amx_bf16 amx_tile\n"
    "vmx flags\t: vnmi preemption_timer\n"
) * 2


def _is_amp_switch(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Call)
        and isinstance(node.test.func, ast.Name)
        and node.test.func.id == "_cpu_has_amx_bf16"
    )


def _is_amp_log(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "print"
        and "laya cpu_amp=" in ast.unparse(node)
    )


def _run(cpuinfo: str | None, environ: dict[str, str]) -> tuple[dict[str, str], str]:
    def fake_open(path: str, mode: str = "r", **kwargs: Any) -> IO[Any]:
        if path != "/proc/cpuinfo" or cpuinfo is None:
            raise FileNotFoundError(path)
        raw = io.BytesIO(cpuinfo.encode())
        return io.TextIOWrapper(raw, encoding=kwargs.get("encoding"), errors=kwargs.get("errors"))

    tree = ast.parse(_LAYA.read_text(encoding="utf-8"))
    body = [
        node
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name == "_cpu_has_amx_bf16")
        or _is_amp_switch(node)
        or _is_amp_log(node)
    ]
    assert len(body) == 3
    code = compile(ast.Module(body=body, type_ignores=[]), str(_LAYA), "exec", dont_inherit=True)
    stderr = io.StringIO()
    namespace = {"open": fake_open, "os": SimpleNamespace(environ=environ)}
    namespace["sys"] = SimpleNamespace(stderr=stderr)
    # nosemgrep: python.lang.security.audit.exec-detected.exec-detected
    exec(code, namespace)  # noqa: S102
    return environ, stderr.getvalue()


@pytest.mark.parametrize(
    "cpuinfo",
    [
        pytest.param(_AMX, id="amx"),
        pytest.param("flags\t: fpu amx_bf16 amx_tile\n", id="amx-without-avx512-bf16"),
    ],
)
def test_bf16_autocast_on_a_cpu_with_amx(cpuinfo: str) -> None:
    assert _run(cpuinfo, {}) == ({"LAYA_CPU_AMP": "bf16"}, "laya cpu_amp=bf16\n")


@pytest.mark.parametrize(
    "cpuinfo",
    [
        pytest.param(_NO_BF16, id="no-bf16"),
        pytest.param("flags\t: avx2 avx512f avx512vl avx512_bf16\n", id="avx512-bf16-without-amx"),
        pytest.param(_NO_BF16 + "flags\t: amx_bf16 amx_tile\n", id="one-core-of-three"),
        pytest.param("flags\t: amx_bf16 amx_tile\n" + _NO_BF16, id="amx-core-first"),
        pytest.param("Features\t: fp asimd\n", id="aarch64"),
        pytest.param(None, id="no-cpuinfo"),
    ],
)
def test_float32_everywhere_else(cpuinfo: str | None) -> None:
    assert _run(cpuinfo, {}) == ({}, "laya cpu_amp=off\n")


@pytest.mark.parametrize(
    ("cpuinfo", "value"),
    [pytest.param(_AMX, "0", id="off-on-amx"), pytest.param(_NO_BF16, "bf16", id="on-without-amx")],
)
def test_an_owner_set_value_is_kept(cpuinfo: str, value: str) -> None:
    assert _run(cpuinfo, {"LAYA_CPU_AMP": value}) == (
        {"LAYA_CPU_AMP": value},
        f"laya cpu_amp={value}\n",
    )


def test_an_empty_owner_value_is_kept_and_logged_as_off() -> None:
    assert _run(_AMX, {"LAYA_CPU_AMP": ""}) == ({"LAYA_CPU_AMP": ""}, "laya cpu_amp=off\n")


def _first_import(body: list[ast.stmt], package: str) -> int:
    return next(
        i
        for i, node in enumerate(body)
        if (isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == package)
        or (
            isinstance(node, ast.Import)
            and any(a.name.split(".")[0] == package for a in node.names)
        )
    )


def test_the_switch_runs_before_torch_and_laya_are_imported() -> None:
    body = ast.parse(_LAYA.read_text(encoding="utf-8")).body
    switch = next(i for i, node in enumerate(body) if _is_amp_switch(node))
    assert switch < min(_first_import(body, "torch"), _first_import(body, "laya"))
