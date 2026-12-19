"""The channel host's state folder under the real Linux namespace sandbox.

The gateway's channel host and the channel servers it starts keep their state in one
data-home folder: each bot's key file, the events cursors and each server's inbox. All
of them run outside the agents' sandbox. A bot's facade runs inside it and only reads
its own key file, so the folder is read-only there, and created before a spawn so a
sandbox started before the host's first start cannot make it and plant state.

The test process plays the gateway; a child runs under the product's own namespace
sandbox and tries the writes. A control write in a sibling folder must land, so a child
that could write nothing at all would not pass. Linux needs unprivileged user and mount
namespaces, which the namespace-sandbox CI job provides; elsewhere this file skips.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.atomic_write import atomic_write
from kiro_crew.channel_host.boot import STATE_DIRNAME
from kiro_crew.channel_host.host import cursor_file, runtime_file, server_dir
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not sandbox.userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
]

# The agent's side. Each step reports its own outcome instead of stopping at the first
# error, so one run shows the whole view. Writes publish through a temp and a rename,
# the way the host's own atomic write does.
_CHILD = r"""
import errno, json, os, sys

key, inbox, cursor, other_key, control = sys.argv[1:6]

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)

def write(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"planted": True}))
    os.replace(temp, path)
    return True

report = {
    "mnt_ns": os.readlink("/proc/self/ns/mnt"),
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "read_key": attempt(lambda: read(key)),
    "inbox": attempt(lambda: write(inbox)),
    "cursor": attempt(lambda: write(cursor)),
    "key": attempt(lambda: write(key)),
    "other_key": attempt(lambda: write(other_key)),
    "control": attempt(lambda: write(control)),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    # The sandbox plans its seals from the resolved data home, so the home is resolved
    # here too, and every path the test compares is spelled the way the plan spells it.
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


def _gateway_writes_key(state: Path) -> dict:
    record = {"url": "http://127.0.0.1:1/mcp", "key": "k", "channel_type": "chat", "session": "s"}
    path = runtime_file(state, "chat", "momo")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(record), restrict_to_owner=True)
    return record


@pytest.mark.parametrize("host_ran", [True, False], ids=["host-ran", "before-first-start"])
@pytest.mark.parametrize("tier", ("standard", "cc", "strict"))
def test_a_sandboxed_agent_reads_its_key_and_cannot_write_the_host_state(
    home: Path, tier: str, host_ran: bool
) -> None:
    state = home / STATE_DIRNAME
    key, inbox, cursor = (
        runtime_file(state, "chat", "momo"),
        server_dir(state, "chat") / "inbox.json",
        cursor_file(state, "chat"),
    )
    record = None
    if host_ran:
        record = _gateway_writes_key(state)
        inbox.parent.mkdir(parents=True)
        inbox.write_text('{"events": []}', encoding="utf-8")
        cursor.parent.mkdir(parents=True)
        cursor.write_text('{"momo": "7"}', encoding="utf-8")
    before = {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}
    control = home / "channel-host-control" / "inbox.json"

    argv = [sys.executable, "-c", _CHILD]
    argv += [str(p) for p in (key, inbox, cursor, runtime_file(state, "chat", "other"), control)]
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    proc = subprocess.run(
        sandbox.namespace_argv(argv, tier),
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])

    # It really ran confined, and the same write one folder over landed.
    assert report["marker"] == "1", output
    assert report["mnt_ns"] != os.readlink("/proc/self/ns/mnt"), output
    assert report["control"] == {"ok": True, "value": True}, output
    # The facade's read of its own key file still works.
    if host_ran:
        assert report["read_key"] == {"ok": True, "value": record}, output
    # No write reached the folder: the host's files are byte for byte what it wrote,
    # and a spawn before the host's first start left only the empty folder it made.
    for step in ("inbox", "cursor", "key", "other_key"):
        assert report[step]["ok"] is False, (step, output)
    assert {p: p.read_bytes() for p in state.rglob("*") if p.is_file()} == before
    if not host_ran:
        assert state.is_dir() and list(state.iterdir()) == []
        # The gateway's own first start still writes into the folder the spawn made.
        record = _gateway_writes_key(state)
        assert json.loads(key.read_text(encoding="utf-8")) == record
