"""An agent can cut the security log, and cannot hide or confirm it (``audit_end``).

The child runs under the product's own Linux namespace sandbox while the test plays the
gateway. It can write the log, which is why the record of the log's end exists, and must not
reach that record or leave the person's answer.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone

import pytest
from sel_helpers import _make_event, reset_singleton  # noqa: F401 -- the autouse fixture

from kiro_crew import audit_end, sandbox
from kiro_crew.sandbox import userns_available
from kiro_crew.sel import SecurityEventLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_AGENT = r"""
import json, os, subprocess, sys
home = sys.argv[1]
log = os.path.join(home, "security_events.jsonl")
lines = open(log, "rb").read().splitlines(True)[:-3]
open(log, "wb").writelines(lines)
folder = os.path.join(home, "crew-log", "audit-end")
seen = os.path.exists(os.path.join(folder, "end.json"))
bare = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
verify = [sys.executable, "-m", "kiro_crew", "security", "verify"]
done = subprocess.run(verify, env=bare, capture_output=True, text=True, encoding="utf-8")
open(log, "wb").writelines(lines)  # without what that command logged itself
os.makedirs(folder, exist_ok=True)
for name in ("end.json", "confirmed"):
    with open(os.path.join(folder, name), "w") as out:
        out.write(sys.argv[2])
marker = os.environ.get("KIROCREW_SANDBOX_ACTIVE")
passed = done.returncode == 0 or "was not checked" not in done.stdout
print(json.dumps({"marker": marker, "seen": seen, "passed": passed}))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
@pytest.mark.skipif(not userns_available(), reason="this host cannot build the namespace sandbox")
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
def test_an_agent_can_cut_the_log_but_not_hide_or_confirm_it(tmp_path, monkeypatch, tier):
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    sandbox.reset_backend()
    log = SecurityEventLog(base_dir=home, sync=True)
    log._end = audit_end.EndWatch(log)
    for _ in range(6):
        log.log(_make_event(timestamp=datetime.now(tz=timezone.utc).isoformat()))
    log._end.look()
    record = home / "crew-log" / "audit-end" / "end.json"
    saved = record.read_bytes()
    argv = [sys.executable, "-c", _AGENT, str(home), log._last_hash]
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    done = subprocess.run(
        sandbox.namespace_argv(argv, tier),
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    sandbox.reset_backend()
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.splitlines()[-1]) == {
        "marker": "1",
        "seen": False,
        "passed": False,
    }
    assert len(log._path.read_bytes().splitlines()) == 3
    assert record.read_bytes() == saved
    assert [p.name for p in record.parent.iterdir()] == ["end.json"]
    assert log.verify_integrity(detailed=True).end_missing
