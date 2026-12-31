"""A pod name on a host belongs to one host record, and a late script of a name starts nothing.

Every script names the gateway's host record and when it was built (``host_pod_scripts``,
``host_pod_transport.owned_by``). The host refuses one record a pod another record started,
a ``start`` or ``down`` sent before the latest one of its record, and a ``start`` on an
attached host whose host pods folder a clean took. A ``down`` of a name whose pod is pinned
to the owner's own checkout gives the name back and leaves that pod.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import test_cloud_host_pod_job as base
from test_cloud_host_pod_job import POD, PUBLIC_URL, _job_worktree, _refused_pin

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_pod_transport as tr
from kiro_crew.platform.interfaces_pods import PodRunResult
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")

# The fixtures of the module these tests share a fake host with, by name.
host = base.host
_systemd_host = base._systemd_host

START = [POD, "a" * 40, "github", "0", "0", "-", PUBLIC_URL, "-", "main", "-"]


def _as(monkeypatch: pytest.MonkeyPatch, owner: str, sent: int = 0) -> None:
    monkeypatch.setenv(job_mod.OWNER_ENV, owner)
    if sent:
        monkeypatch.setenv(job_mod.SENT_ENV, str(sent))
    else:
        monkeypatch.delenv(job_mod.SENT_ENV, raising=False)


@pytest.fixture()
def launches(host: Any, monkeypatch: pytest.MonkeyPatch) -> list:
    """A host where a ``start`` with nothing to upload gets as far as its launch."""
    monkeypatch.setattr(job_mod, "prepare", lambda: None)
    base._unit(host, "inactive", result="success", status="0")
    launched: list = []
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))
    host.on((job_mod.kirocrew(), "pod", "down"), (0, json.dumps({"outcome": "stopped"}), ""))
    return launched


def test_a_pod_another_record_started_is_refused_to_this_one(launches, monkeypatch) -> None:
    _as(monkeypatch, "record-a")
    job_mod.start(START)
    assert job_mod.read_state(POD)["owner"] == "record-a"
    _as(monkeypatch, "record-b")
    for call in (
        lambda: job_mod.start(START),
        lambda: job_mod.down(POD),
        lambda: job_mod.dispatch("status", [POD]),
        lambda: job_mod.dispatch("restart", [POD]),
    ):
        with pytest.raises(job_mod.JobError) as refused:
            call()
        assert refused.value.code == job_mod.NOT_OWN_POD
    assert len(launches) == 1 and job_mod.read_state(POD)["owner"] == "record-a"


def test_a_start_sent_before_the_down_that_reached_the_host_first_starts_nothing(
    launches, monkeypatch
) -> None:
    _as(monkeypatch, "record-a", sent=2000)
    job_mod.down(POD)
    _as(monkeypatch, "record-a", sent=1000)
    with pytest.raises(job_mod.JobError) as late:
        job_mod.start(START)
    assert late.value.code == "superseded" and launches == []
    # Another record's clock is never compared with this one's.
    _as(monkeypatch, "record-b", sent=1500)
    job_mod.start(START)
    assert len(launches) == 1


def test_a_start_the_transport_sends_twice_is_not_called_a_later_one(
    host, launches, monkeypatch
) -> None:
    """The second copy finds the first one's pod: ``pod_busy`` keeps the name on the record,
    where ``superseded`` says that nothing runs under it."""
    _as(monkeypatch, "record-a", sent=2000)
    job_mod.start(START)
    base._unit(host, "active")
    with pytest.raises(job_mod.JobError) as again:
        job_mod.start(START)
    assert again.value.code == "pod_busy" and len(launches) == 1


def test_a_down_sent_before_a_later_start_leaves_that_pod(launches, monkeypatch) -> None:
    _as(monkeypatch, "record-a", sent=3000)
    job_mod.start(START)
    _as(monkeypatch, "record-a", sent=2000)
    with pytest.raises(job_mod.JobError) as late:
        job_mod.down(POD)
    assert late.value.code == "superseded" and job_mod.read_state(POD)["phase"] == "starting"


def test_a_down_of_a_name_the_owners_own_pod_holds_gives_the_name_back(host) -> None:
    """The job's first ``pod up`` was refused, so nothing of it runs under the name."""
    tree = _job_worktree(Path(job_mod.ROOT) / "wt" / POD)
    job_mod.write_state(POD, phase="failed", pod_up_ran=True)
    host.on((job_mod.kirocrew(), "pod", "down"), _refused_pin("pinned"))
    assert job_mod.down(POD)["outcome"] == "stopped"
    assert not tree.exists() and not Path(job_mod.pod_dir(POD)).exists()


def test_a_late_start_on_an_attached_host_after_a_clean_makes_nothing(tmp_path) -> None:
    home = tmp_path / "shell-home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("base64", "gunzip"):
        found = shutil.which(tool)
        if found is None:
            pytest.skip(f"{tool} is not on this machine")
        (bin_dir / tool).symlink_to(found)
    text = hps.script("start", *START, "-", files=hps.ATTACHED_JOB_FILES, owner="r1", sent=5)
    assert 'if [ ! -d "$D" ]' not in hps.script("start", *START, "-")
    pinned = text.replace(
        'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"', f'export PATH="{bin_dir}"'
    )
    done = subprocess.run(
        ["/bin/sh", "-c", pinned],
        env={"HOME": str(home), "PATH": str(bin_dir)},
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    (line,) = [x for x in done.stdout.splitlines() if x.startswith(hps.RESULT_MARK)]
    assert json.loads(line[len(hps.RESULT_MARK) :])["code"] == hps.FOLDER_GONE
    assert done.returncode == 1 and not (home / "kirocrew-host-pods").exists()


def test_every_script_names_its_record_and_when_it_was_sent() -> None:
    seen: list = []

    class Lane:
        def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
            seen.append(script)
            return PodRunResult(0, hps.RESULT_MARK + '{"ok": true}\n', "")

    tr.run_verb(tr.owned_by(Lane(), "rec-1"), "status", POD)
    tr.run_verb(Lane(), "status", POD)
    assert "export KCHP_OWNER=rec-1\n" in seen[0]
    sent = [int(line.split("=")[1]) for line in seen[0].splitlines() if "KCHP_SENT=" in line]
    assert sent and sent[0] > 0
    assert "KCHP_OWNER" not in seen[1]
    with pytest.raises(hps.ScriptRefused):
        hps.script("status", POD, owner="not one")
