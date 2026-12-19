"""With the runtime fabric off, the liveness oracle and its consult guard are main's.

Main builds a plain :class:`~kiro_crew.acp.liveness.LivenessOracle` that walks every
subtree for itself, and its consult guard tracks the executor future itself. The
fabric's shared readings (``fabric_liveness``, ``fabric_liveness_proc``,
``fabric_liveness_owner``) and its rerun loop (``fabric_liveness_consult``) load only on.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiro_crew.acp import liveness
from kiro_crew.acp.liveness import VERDICT_WORKING, LivenessOracle

#: What a Windows child cannot start without when the rest of its environment is the
#: test's (``ai_review_workflows_helpers._WINDOWS_CHILD_KEEP``): without ``SystemRoot``
#: it cannot load its socket layer. Empty off Windows.
_WINDOWS_CHILD_KEEP = {
    n: os.environ[n]
    for n in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "SystemDrive", "TEMP", "TMP")
    if os.name == "nt" and n in os.environ
}

_FABRIC_MODULES = (
    "kiro_crew.acp.fabric_liveness_consult",
    "kiro_crew.acp.fabric_liveness",
    "kiro_crew.acp.fabric_liveness_owner",
    "kiro_crew.acp.fabric_liveness_proc",
)


def _loaded_after_oracle(fabric: str, home: Path) -> list[str]:
    code = (
        "import json, sys\n"
        "from kiro_crew.acp.liveness import LivenessOracle\n"
        "oracle = LivenessOracle(); oracle.fresh()\n"
        "print(type(oracle).__name__)\n"
        f"print(json.dumps([m for m in {_FABRIC_MODULES!r} if m in sys.modules]))\n"
    )
    env = {"KIROCREW_HOME": str(home), "KIROCREW_RUNTIME_FABRIC": fabric, "PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={
            **_WINDOWS_CHILD_KEEP,
            **env,
            "PYTHONPATH": str(Path(liveness.__file__).resolve().parents[2]),
        },
        check=True,
        timeout=120,  # flake-ok: a bound on a child interpreter, not a wait
    ).stdout.splitlines()
    return [out[0], *json.loads(out[1])]


def test_off_an_oracle_is_mains_class_and_loads_no_fabric_module(tmp_path):
    assert _loaded_after_oracle("0", tmp_path) == ["LivenessOracle"]


def test_on_an_oracle_shares_readings(tmp_path):
    assert _loaded_after_oracle("1", tmp_path) == [
        "SharingLivenessOracle",
        "kiro_crew.acp.fabric_liveness",
        "kiro_crew.acp.fabric_liveness_owner",
        "kiro_crew.acp.fabric_liveness_proc",
    ]


def test_off_fresh_and_a_subclass_keep_mains_class(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    oracle = LivenessOracle()
    assert type(oracle) is LivenessOracle and type(oracle.fresh()) is LivenessOracle

    class Own(LivenessOracle):
        pass

    assert type(Own()) is Own


class _Holder:
    _consult_future = None


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_consult_future_is_mains_off_and_the_rerun_task_on(monkeypatch, fabric):
    """Off, the guard tracks the executor future itself, as main did; on, a Task that
    reruns the consult after a shared walk."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    holder = _Holder()
    pool = ThreadPoolExecutor(max_workers=1)

    async def consult() -> tuple[str, str]:
        return await liveness.consult_offloaded(
            holder, lambda: (VERDICT_WORKING, "ok"), (), executor_factory=lambda: pool
        )

    try:
        assert asyncio.run(consult()) == (VERDICT_WORKING, "ok")
    finally:
        pool.shutdown(wait=True)
    assert isinstance(holder._consult_future, asyncio.Task) is (fabric == "1")
