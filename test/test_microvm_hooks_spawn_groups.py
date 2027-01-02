"""The MicroVM listener's drop to ``crew`` also resets the supplementary groups.

The listener runs as root (PID 1 writes ``/etc/machine-id`` and registers SSM)
and starts the crew supervisor with ``spawn(..., as_user="crew")``. CPython's
``Popen`` calls ``setgroups()`` only when ``extra_groups`` is given, so without
it the crew tree keeps root's group list. ``spawn`` now passes crew's own list
(``os.getgrouplist``), the groups ``USER crew`` would give, and a root helper
started without ``as_user`` is unchanged.

Run the way the guest runs it, in a child interpreter from the ``container``
directory, so guest-only code stays out of this process. ``Popen`` is replaced
there, so nothing is started and no uid changes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = ROOT / "src" / "kiro_crew" / "crew_image" / "runtime" / "container"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the guest is Linux"),
    # One worker runs all three, so the module-scoped probe starts one interpreter.
    pytest.mark.xdist_group("microvm_hooks_spawn_probe"),
]

_PROBE = """
import json, os, pwd, subprocess, sys
from types import SimpleNamespace
from microvm import hooks

seen = []
class _Popen:
    def __init__(self, argv, **kwargs):
        seen.append({k: v for k, v in kwargs.items() if k in ("user", "group", "extra_groups")})

subprocess.Popen = _Popen
pwd.getpwnam = lambda name: SimpleNamespace(pw_gid=4242)
asked = []
def _grouplist(name, gid):
    asked.append([name, gid])
    return [gid, 27, 100]
os.getgrouplist = _grouplist
hooks.log = lambda *a, **k: None

hooks.spawn("supervisor", ["true"], env={}, as_user="crew")
hooks.spawn("ssm-agent", ["true"], env={})
print(json.dumps({"seen": seen, "asked": asked}))
"""


@pytest.fixture(scope="module")
def probe() -> dict:
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=CONTAINER,
        env={**os.environ},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_crew_child_gets_crews_own_supplementary_groups(probe) -> None:
    out = probe
    crew = out["seen"][0]
    assert crew["extra_groups"] == [4242, 27, 100]
    assert out["asked"] == [["crew", 4242]]


def test_the_crew_child_still_drops_uid_and_gid_to_crew(probe) -> None:
    crew = probe["seen"][0]
    assert crew["user"] == "crew" and crew["group"] == "crew"


def test_a_root_helper_started_without_as_user_is_unchanged(probe) -> None:
    helper = probe["seen"][1]
    assert helper == {}
