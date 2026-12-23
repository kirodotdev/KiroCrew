"""``runtime_ownership.table()``: the lease table callers use, chosen per call."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP, table
from kiro_crew.runtime_ownership_leases import RuntimeOwnership
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: What a Windows child cannot start without when the rest of its environment is the
#: test's (``ai_review_workflows_helpers._WINDOWS_CHILD_KEEP``): without ``SystemRoot``
#: it cannot load its socket layer. Empty off Windows.
_WINDOWS_CHILD_KEEP = {
    n: os.environ[n]
    for n in ("SystemRoot", "SYSTEMROOT", "COMSPEC", "SystemDrive", "TEMP", "TMP")
    if os.name == "nt" and n in os.environ
}


def test_off_the_table_is_mains_instance_of_mains_class(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert table() is RUNTIME_OWNERSHIP
    assert type(table()) is RuntimeOwnership
    assert runtime_ownership.table() is runtime_ownership.RUNTIME_OWNERSHIP


def test_on_the_table_is_the_fabrics_one_per_gateway(monkeypatch):
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    on = table()
    assert type(on) is FabricRuntimeOwnership and on is not RUNTIME_OWNERSHIP
    assert table() is on
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert table() is RUNTIME_OWNERSHIP


@pytest.mark.xdist_group(name="subprocess_spawn")
def test_off_the_kill_gate_and_table_load_no_fabric_module(tmp_path):
    probe = (
        "import sys\n"
        "from kiro_crew import runtime_ownership as ro\n"
        "ro.table()\n"
        "ro.authorize_runtime_kill(12345, reason='probe', caller='test')\n"
        "print(sorted(m for m in ('kiro_crew.runtime_ownership_leases_fabric',"
        " 'kiro_crew.runtime_spare', 'kiro_crew.runtime_spread') if m in sys.modules))\n"
    )
    env = {"KIROCREW_HOME": str(tmp_path), "KIROCREW_RUNTIME_FABRIC": "0", "PATH": "/usr/bin:/bin"}
    out = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        env={**_WINDOWS_CHILD_KEEP, **env, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    assert out.stdout.strip() == "[]"
