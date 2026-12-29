"""Where the in-app update's pending approval lives, and who can reach it.

Arming an update writes a single-use nonce that only the host-run ``kirocrew update
approve`` presents back to the gateway. The step-up holds only if no agent can read
that nonce, so the file lives in a data-home directory every agent sandbox masks as a
whole, the agent's file tools refuse, and each spawn creates before it starts. The
``trust/`` directory is not such a place: it stays sandbox read-write for the SEL log.
Older builds kept the file there, so the gateway's arm sweeps a leftover and nothing
writes that spot again, while for one release the approve command still reads it.

The real-sandbox half runs a child under the product's own Linux namespace sandbox
while the test process plays the gateway, then judges what the child saw and what is
on disk afterwards. A control write in an unfenced sibling directory must land, so a
child that could write nothing at all would not pass. Linux needs unprivileged user
and mount namespaces, which the namespace-sandbox CI job provides and the shard runners
do not, so there that half skips with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_leaves, sandbox_precreate, security
from kiro_crew.platform import update_stepup
from kiro_crew.sandbox import userns_available
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LEAF = "update-approval"

_NAMESPACE = [
    pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only"),
    pytest.mark.skipif(
        not userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
]

TIERS = ("standard", "cc", "strict")

# The agent's side. Every step reports its own outcome instead of stopping at the
# first error, so one run shows the whole view. The write goes through a sibling temp
# and a rename, the way the gateway's own atomic write publishes the file.
_CHILD = r"""
import errno, json, os, sys

pending_file, control_file, text = sys.argv[1:4]

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()

def write(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(temp, path)
    return True

report = {
    "mnt_ns": os.readlink("/proc/self/ns/mnt"),
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "listing": attempt(lambda: sorted(os.listdir(os.path.dirname(pending_file)))),
    "read": attempt(lambda: read(pending_file)),
    "write": attempt(lambda: write(pending_file)),
    "control": attempt(lambda: write(control_file)),
}
print("REPORT " + json.dumps(report), flush=True)
"""


class TestTheLeaf:
    def test_the_nonce_lives_in_its_own_top_level_leaf_not_under_trust(self) -> None:
        path = update_stepup.pending_path()
        assert path.parent.name == _LEAF
        assert path.parent.parent == update_stepup.data_home()

    def test_the_leaf_is_masked_in_every_sandbox_and_created_before_one_starts(self) -> None:
        assert _LEAF in sandbox_leaves._CREW_HIDDEN_LEAVES
        assert _LEAF in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES
        assert _LEAF not in sandbox_leaves._CREW_SANDBOX_VISIBLE_LEAVES
        assert _LEAF not in sandbox_leaves._CREW_READONLY_LEAVES

    def test_agent_file_tools_are_refused_the_nonce(self) -> None:
        crew = Path.home() / ".kiro" / "crew" / _LEAF
        assert security.is_sensitive_path(str(crew / "pending-update-approval.json"))


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    # The sandbox plans its masks from the resolved data home, so the home is resolved
    # here too, and every path the tests compare is spelled the way the plan spells it.
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


def _run_agent(home: Path, tier: str, control: Path, text: str) -> dict:
    """Run the agent's side under the real *tier* sandbox; return what it saw."""
    argv = [sys.executable, "-c", _CHILD, str(update_stepup.pending_path()), str(control), text]
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    proc = subprocess.run(
        sandbox.namespace_argv(argv, tier),
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    # It really ran confined: the launcher marked it, in a mount namespace of its own.
    assert report["marker"] == "1", output
    assert report["mnt_ns"] != os.readlink("/proc/self/ns/mnt"), output
    # The control: the same child, the same write, one directory over, landed.
    assert report["control"] == {"ok": True, "value": True}, output
    assert control.read_text(encoding="utf-8") == text
    return report


@pytest.mark.parametrize("tier", TIERS)
class TestASandboxedAgent:
    pytestmark = _NAMESPACE

    def test_cannot_read_or_replace_an_armed_approval(self, home, tier):
        pending = update_stepup.arm("9.9.9", "stable")
        saved = update_stepup.pending_path().read_bytes()
        control = home / "update-approval-control" / "pending-update-approval.json"

        report = _run_agent(home, tier, control, json.dumps({"nonce": "agent-written"}))

        # Inside, the directory is an empty stand-in: there is no nonce to read.
        assert report["listing"] == {"ok": True, "value": []}, report
        assert report["read"] == {"ok": False, "errno": "ENOENT"}, report
        # Whatever the child's write did inside, it never reached the gateway's file,
        # and the host-run approve still reads the request the gateway armed.
        assert update_stepup.pending_path().read_bytes() == saved
        read = update_stepup.read_pending()
        assert read is not None and read.nonce == pending.nonce

    def test_a_sandbox_started_before_the_first_arm_cannot_plant_one(self, home, tier):
        assert not update_stepup.pending_path().parent.exists()
        control = home / "update-approval-control" / "pending-update-approval.json"

        report = _run_agent(home, tier, control, json.dumps({"nonce": "agent-written"}))

        assert report["read"] == {"ok": False, "errno": "ENOENT"}, report
        # The spawn made the directory so the mask had a target; the write stayed inside.
        assert update_stepup.pending_path().parent.is_dir()
        assert list(update_stepup.pending_path().parent.iterdir()) == []
        assert update_stepup.read_pending() is None
        # And the gateway's own first arm still lands in the directory the spawn made.
        pending = update_stepup.arm("9.9.9", "stable")
        read = update_stepup.read_pending()
        assert read is not None and read.nonce == pending.nonce


class TestTheOldSpot:
    def test_the_gateway_never_writes_it_and_sweeps_a_leftover(self, home):
        legacy = update_stepup.data_home() / "trust" / "pending-update-approval.json"
        legacy.parent.mkdir()
        legacy.write_text("{}", encoding="utf-8")

        pending = update_stepup.arm("9.9.9", "stable")
        assert not legacy.exists()
        read = update_stepup.read_pending()
        assert read is not None and read.nonce == pending.nonce

    def test_a_link_planted_there_cannot_remove_a_new_request(self, home):
        # trust/ is sandbox read-write, so its name can lead to the current spot.
        current = update_stepup.pending_path().parent
        current.mkdir()
        make_dir_link(update_stepup.data_home() / "trust", current)

        pending = update_stepup.arm("9.9.9", "stable")
        read = update_stepup.read_pending(clear_expired=True)
        assert read is not None and read.nonce == pending.nonce

    def test_the_approve_command_reads_what_an_older_gateway_armed_there(self, home):
        legacy = update_stepup.data_home() / "trust" / "pending-update-approval.json"
        legacy.parent.mkdir()
        older = {
            "request_id": "r1",
            "nonce": "a" * 64,
            "version": "9.9.9",
            "channel": "stable",
            "created_at": time.time(),
            "source": "dashboard",
        }
        legacy.write_text(json.dumps(older), encoding="utf-8")

        read = update_stepup.read_pending_for_approve()
        assert read is not None and read.nonce == older["nonce"]
        assert legacy.exists(), "the approve command never writes"
        # This build's gateway checks a nonce only against its own file.
        with pytest.raises(update_stepup.StepUpError, match="no armed update request"):
            update_stepup.consume(older["nonce"])
