"""The cron server loads its gate only for the tools that run it, and fails closed without it.

``mcp_cron_vet`` and ``mcp_cron_shell_scan`` are lazy owners of the ``mcp_cron`` facade:
``cron_list`` and the other reads never import them, ``cron_add`` and ``cron_update`` do
(``mcp_cron._gate``). The import checks run in a fresh interpreter, because
``sys.modules`` in the test process already holds both.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import mcp_cron
from kiro_crew.cron import CronService
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import default_timeout

SRC = str(Path(mcp_cron.__file__).resolve().parents[1])
GATE = ("kiro_crew.mcp_cron_shell_scan", "kiro_crew.mcp_cron_vet")
pytestmark = pytest.mark.xdist_group(name="mcp_cron_first_call_imports")
_HOST_VARS = ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP")


#: One child for every import check: ``cron_list``, then a gate read, then the facade
#: imported again with both owners loaded, so the install checks each lazy name list.
_PROBE = """
import json, sys
GATE = %r
def mark():
    print(json.dumps([m for m in GATE if m in sys.modules]))
from kiro_crew import mcp_cron
mark()
reply = mcp_cron._call_tool_inner("cron_list", {})
assert reply == "No cron jobs.", reply
mark()
mcp_cron._vet_shell_command
mark()
del sys.modules["kiro_crew.mcp_cron"]
import kiro_crew.mcp_cron
mark()
""" % (GATE,)


@pytest.fixture(scope="module")
def marks(tmp_path_factory: pytest.TempPathFactory) -> list[list[str]]:
    """The gate modules loaded at each ``mark()`` of :data:`_PROBE`, in a fresh interpreter."""
    home = tmp_path_factory.mktemp("first-call")
    env = {k: os.environ[k] for k in _HOST_VARS if k in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin")
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        KIROCREW_HOME=str(home / "home"),
        KIROCREW_SESSION_KEY="dashboard:first-call",
        PYTHONPATH=SRC,
        PYTHONDONTWRITEBYTECODE="1",
    )
    out = subprocess.run(
        [sys.executable, "-c", _PROBE],
        env=env,
        cwd=str(home),
        capture_output=True,
        **UTF8_TEXT,
        timeout=default_timeout(),
        check=False,
    )
    assert out.returncode == 0, out.stderr[-4000:]
    return [json.loads(line) for line in out.stdout.splitlines() if line.startswith("[")]


def test_cron_list_does_not_load_the_gate_and_a_gate_read_does(marks: list[list[str]]) -> None:
    assert marks[:3] == [[], [], list(GATE)]


def test_the_lazy_owner_lists_match_what_the_owners_bind(marks: list[list[str]]) -> None:
    """The facade imported with both owners loaded: the install accepted each list."""
    assert marks[3:] == [list(GATE)]


def test_cron_add_fails_closed_when_the_gate_cannot_load(
    named_cron_caller, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "kiro_crew.mcp_cron_vet", None)  # its import raises
    with pytest.raises(ImportError):
        mcp_cron._call_tool_inner("cron_add", {"name": "gated", "command": "echo hi", "every": 120})
    assert CronService(base_dir=tmp_path).list_jobs(include_disabled=True) == []
