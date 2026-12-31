"""The gateway loads numpy with a one-thread BLAS pool and leaves the environment as found.

numpy's OpenBLAS starts its worker threads when the library loads, so the OS
thread count of a process that has run one product is the pool size. Every
pool scenario here runs the real entry point or the real loader in a fresh
interpreter: the warm test process loaded numpy long ago, so nothing in it can
show how a pool gets sized. What the loader leaves in the environment needs no
fresh numpy, and the last test checks it in this process, the only one the
coverage report measures.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from kiro_crew.numpy_blas_pool import load_numpy_single_threaded
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

# One worker runs this module, and its fixture starts the interpreter children
# one after another, so no two of them (or their thread pools) start together.
pytestmark = pytest.mark.xdist_group(name="gateway_blas_pool_children")

#: Every name OpenBLAS reads its pool size from, in the order it reads them.
_POOL_VARS = ("OPENBLAS_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS")

#: Defines ``report(label)``: run one product large enough for OpenBLAS to
#: spread over its pool, then print the OS thread count (``na`` where procfs
#: does not list threads) and the pool variables left in the environment.
_REPORT = f"""
import os

def threads():
    return len(os.listdir("/proc/self/task")) if os.path.isdir("/proc/self/task") else "na"

def report(label):
    import numpy as np

    np.ones((2048, 1024), dtype=np.float32) @ np.ones(1024, dtype=np.float32)
    left = ",".join(f"{{v}}={{os.environ[v]}}" for v in {_POOL_VARS!r} if v in os.environ)
    print(label, threads(), left or "-")
"""

#: A plain import: the pool this host gives numpy when nothing sizes it.
_PLAIN = 'report("PLAIN")'

#: The real ``kirocrew gateway`` entry, stopped at the loader call.
_GATEWAY_ENTRY = """
    import sys
    from kiro_crew import cli, numpy_blas_pool

    real = numpy_blas_pool.load_numpy_single_threaded

    def spy():
        print("BEFORE", threads(), "numpy" in sys.modules)
        real()
        report("AFTER")
        raise SystemExit(0)

    def missed():
        raise SystemExit("the gateway entry went past the numpy loader without calling it")

    numpy_blas_pool.load_numpy_single_threaded = spy
    # The entry's next step after the loader: stops a child that never reached
    # the spy before it goes on to start a gateway.
    cli.ensure_data_home = missed
    sys.argv = ["kirocrew", "gateway"]
    cli.main()
"""

#: The loader alone, in an environment where the operator sized the pool.
_OPERATOR = """
    from kiro_crew.numpy_blas_pool import load_numpy_single_threaded

    load_numpy_single_threaded()
    report("OPERATOR")
"""


def _run_child(code: str, home: Path, **pool_env: str) -> dict[str, list[str]]:
    """Run *code* after ``_REPORT`` in a fresh interpreter; its lines by label.

    A child that exits non-zero yields one ``FAILED`` line with its stderr, so
    the test that reads the missing label fails and shows why.
    """
    env = {k: v for k, v in os.environ.items() if k not in _POOL_VARS}
    env["KIROCREW_HOME"] = str(home / "home")
    env["KIRO_HOME"] = str(home / "kiro")
    env.update(pool_env)
    try:
        res = subprocess.run(
            [sys.executable, "-c", _REPORT + textwrap.dedent(code)],
            capture_output=True,
            check=False,
            timeout=default_timeout(),
            cwd=home,
            env=env,
            **UTF8_TEXT,
        )
    except subprocess.TimeoutExpired as exc:
        pytest.fail(
            f"interpreter child still running at its {exc.timeout}s ceiling: {exc.stdout!r}"
        )
    if res.returncode != 0:
        return {"FAILED": [res.stderr[-2000:]]}
    return {line.split()[0]: line.split()[1:] for line in res.stdout.splitlines() if line}


@pytest.fixture(scope="module")
def scenarios(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """Every scenario's report lines, from children started one after another.

    Each scenario needs its own interpreter, because a pool is sized once per
    process. They run once for the module and every test reads the result.
    """
    home = tmp_path_factory.mktemp("blas-pool")
    lines = _run_child(_PLAIN, home)
    lines.update(_run_child(_GATEWAY_ENTRY, home))
    for name in _POOL_VARS:
        lines[name] = _run_child(_OPERATOR, home, **{name: "2"}).get("OPERATOR", [])
    return lines


def _per_core_pool_size(scenarios: dict[str, list[str]]) -> int:
    """The pool a plain ``import numpy`` gets on this host; skips when it is one thread."""
    assert "PLAIN" in scenarios, scenarios
    count = scenarios["PLAIN"][0]
    if count == "na" or int(count) < 2:
        pytest.skip("numpy starts no per-core thread pool on this host")
    return int(count)


def test_gateway_entry_runs_numpy_on_one_thread(scenarios: dict[str, list[str]]) -> None:
    """The real ``kirocrew gateway`` entry leaves numpy loaded with no worker thread.

    Run up to the loader call, then one product: on a host where a plain import
    starts a per-core pool, the gateway's process still has a single OS thread.
    """
    _per_core_pool_size(scenarios)
    assert scenarios.get("AFTER") == ["1", "-"], scenarios


def test_gateway_entry_reaches_the_loader_first_and_alone(scenarios: dict[str, list[str]]) -> None:
    """Nothing imports numpy, starts a thread or keeps a pool variable around the call.

    A numpy loaded earlier has its per-core pool already, and a thread could
    start a child that inherits the variable while it is set.
    """
    assert "BEFORE" in scenarios and "AFTER" in scenarios, scenarios
    assert scenarios["BEFORE"][1] == "False", scenarios
    assert scenarios["BEFORE"][0] in ("1", "na"), scenarios
    assert scenarios["AFTER"][1] == "-", scenarios


@pytest.mark.parametrize("name", _POOL_VARS)
def test_operator_pool_size_wins_and_stays(scenarios: dict[str, list[str]], name: str) -> None:
    """A pool size the operator set is the one numpy uses, and it is not removed."""
    if _per_core_pool_size(scenarios) < 3:
        pytest.skip("needs three cores to tell a pool of two from the per-core one")
    assert scenarios[name] == ["2", f"{name}=2"], scenarios


@pytest.mark.parametrize("operator", [None, "OPENBLAS_NUM_THREADS"], ids=["unset", "operator"])
def test_loader_takes_back_its_variable_and_keeps_the_operators(
    monkeypatch: pytest.MonkeyPatch, operator: str | None
) -> None:
    """In this process, the loader removes what it set and leaves an operator's value alone.

    ``OPENBLAS_NUM_THREADS`` is the operator value at risk: it is the name the
    loader sets and then removes. An ``mcp-*`` command run in-process earlier on
    this worker sets two of the names, so all three are cleared first.
    """
    for name in _POOL_VARS:
        monkeypatch.delenv(name, raising=False)
    if operator:
        monkeypatch.setenv(operator, "2")

    load_numpy_single_threaded()

    left = {name: os.environ[name] for name in _POOL_VARS if name in os.environ}
    assert left == ({operator: "2"} if operator else {})
