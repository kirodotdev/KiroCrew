"""The SSM creation capability and the destination's exclusive publication, offline."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from launch_import_snapshot import OWNER, SOURCE
from test_provisioned_memory_import import Box

from kiro_crew.cloud import launch_engine
from kiro_crew.cloud import launch_memory_import as transport
from kiro_crew.memory_cloud_sync import (
    launch_import,
    launch_sources,
)

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="the destination worker uses POSIX publication"
)

TARGET = dict(instance_id="i-1234567890abcdef0", tag="job-A", profile="dev", region="us-east-1")
SELECTION = dict(source_id=SOURCE, owner_binding=OWNER)


def provision(monkeypatch, *, reused=False):
    engine = launch_engine.RealLaunchEngine()
    monkeypatch.setattr(
        launch_engine.ec2,
        "deploy",
        lambda **_: SimpleNamespace(instance_id=TARGET["instance_id"], reused=reused),
    )
    engine.provision(**{k: v for k, v in TARGET.items() if k != "instance_id"}, size_key="balanced")
    return engine


def test_only_the_new_handle_is_addressed(monkeypatch):
    sent = []

    def send(*args, **kwargs):
        sent.append((args, kwargs))
        return SimpleNamespace(ok=True, stdout=transport._DONE + "\n")

    monkeypatch.setattr(transport.ssm, "run_command", send)
    engine = provision(monkeypatch)
    for k in TARGET:
        with pytest.raises(RuntimeError, match=transport.FAILURE):
            engine.import_memory(**{**TARGET, k: "other"}, **SELECTION)
    with pytest.raises(RuntimeError, match=transport.FAILURE):
        provision(monkeypatch, reused=True).import_memory(**TARGET, **SELECTION)
    assert not sent
    engine.import_memory(**TARGET, **SELECTION)
    (iid, script, profile, region), opts = sent[0]
    assert (iid, profile, region) == tuple(TARGET[k] for k in ("instance_id", "profile", "region"))
    assert SOURCE + ":" + OWNER in script and "runuser -u ec2-user" in script
    assert opts["run_as"] == "root"
    with pytest.raises(RuntimeError, match=transport.FAILURE):
        engine.import_memory(**TARGET, **SELECTION)
    assert len(sent) == 1


@pytest.mark.parametrize("failure", ["failed", "wrong-output", "exception"])
def test_transport_never_exposes_diagnostics(monkeypatch, failure):
    def send(*a, **kw):
        if failure == "exception":
            raise RuntimeError("private error")
        return SimpleNamespace(ok=failure != "failed", stdout="private text", stderr="private path")

    monkeypatch.setattr(transport.ssm, "run_command", send)
    with pytest.raises(RuntimeError) as err:
        provision(monkeypatch).import_memory(**TARGET, **SELECTION)
    assert str(err.value) == transport.FAILURE and err.value.__context__ is None


def test_a_local_file_cannot_authorize_the_command(monkeypatch, tmp_path):
    import io

    request = tmp_path / "request"
    request.write_text(f"{SOURCE}:{OWNER}")
    with request.open("rb") as raw, io.TextIOWrapper(raw) as stream:
        monkeypatch.setattr(launch_import.sys, "stdin", stream)
        with pytest.raises(ValueError):
            launch_import._selection()


@pytest.mark.parametrize("outcome", ["active", "pending", "crashed"])
def test_ssm_script_restarts_gateway_and_requires_worker_receipt(monkeypatch, tmp_path, outcome):
    import subprocess

    def executable(name, body):
        path = tmp_path / name
        path.write_text("#!/bin/sh\nset -eu\n" + body)
        path.chmod(0o700)

    executable("getent", '''printf 'ec2-user:x:1:1::%s:/bin/bash\\n' "$TEST_HOME"''')
    executable(
        "systemctl",
        """echo "$1" >> "$TEST_HOME/units"
if [ "$1" = show ]; then echo ec2-user; fi""",
    )
    executable(
        "runuser",
        """cat > "$TEST_HOME/selection"
case "$TEST_OUTCOME" in active) echo "$TEST_RECEIPT";; pending) echo staged;; crashed) exit 7;; esac""",
    )

    def run(_iid, script, *_args, **_kwargs):
        res = subprocess.run(
            ["/bin/bash", "-c", script],
            capture_output=True,
            encoding="utf-8",
            env=dict(
                PATH=f"{tmp_path}:/usr/bin:/bin",
                TEST_HOME=str(tmp_path),
                TEST_RECEIPT=transport._DONE,
                TEST_OUTCOME=outcome,
            ),
        )
        return SimpleNamespace(ok=res.returncode == 0, stdout=res.stdout)

    monkeypatch.setattr(transport.ssm, "run_command", run)
    engine = provision(monkeypatch)
    if outcome == "active":
        engine.import_memory(**TARGET, **SELECTION)
    else:
        with pytest.raises(RuntimeError, match=transport.FAILURE):
            engine.import_memory(**TARGET, **SELECTION)
    assert (tmp_path / "selection").read_text() == f"{SOURCE}:{OWNER}"
    units = (tmp_path / "units").read_text().splitlines()
    assert units[:3] == ["show", "is-active", "stop"] and units[3] == "start"


@pytest.mark.parametrize("backup_at_activation", [False, True])
def test_create_route_through_provisioner_to_readable_destination(
    tmp_path, monkeypatch, backup_at_activation
):
    """Simulate EC2 and SSM; run the actual launch worker, store writers and activation."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import AsyncMock

    from test_cloud_handlers import FakeHandle, _body, _req, _state

    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.dashboard import handlers_cloud as handlers

    box = Box(tmp_path, monkeypatch, register=False)
    state = _state(tmp_path)
    engine = state.cloud_launch_engine = launch_engine.RealLaunchEngine()
    monkeypatch.setattr(engine, "preflight", lambda *_: None)
    monkeypatch.setattr(launch_engine, "_start_progress_poller", lambda *_: lambda: None)
    monkeypatch.setattr(
        launch_engine.ec2,
        "deploy",
        lambda **_: SimpleNamespace(instance_id=TARGET["instance_id"], reused=False),
    )
    monkeypatch.setattr(engine, "begin_signin", lambda **_: FakeHandle())
    monkeypatch.setattr(engine, "register", lambda **_: None)
    monkeypatch.setattr(launch_sources, "launch_source_owner", AsyncMock(return_value=OWNER))
    backup = box.home / "backups/pending-v1-restore.json"
    if backup_at_activation:
        backup.write_bytes(b"preserve this backup")
    called = []

    def ssm(instance_id, script, profile, region, **opts):
        called.append(instance_id)
        assert instance_id == TARGET["instance_id"] and f"{SOURCE}:{OWNER}" in script
        # A separate destination worker has its own event loop and its own gateway lock.
        with ThreadPoolExecutor(1) as remote:
            remote.submit(box.install, monkeypatch).result()
        return SimpleNamespace(ok=True, stdout=transport._DONE)

    monkeypatch.setattr(transport.ssm, "run_command", ssm)
    response = asyncio.run(
        handlers.api_cloud_launch_create(
            _req(
                "POST",
                "/api/cloud/launch",
                state=state,
                body={
                    "size_key": "balanced",
                    "region": "us-east-1",
                    "memory_source_instance_id": SOURCE,
                },
            )
        )
    )
    job = state.cloud_launch_store.get(_body(response)["id"])
    assert response.status == 202 and called == [TARGET["instance_id"]]
    if backup_at_activation:
        assert backup.read_bytes() == b"preserve this backup"
        assert job.status == lj.FAILED and job.import_step.state == lj.STEP_FAILED
        assert "Could not confirm memory import" in job.error
        assert not (box.home / "memory_cloud_sync/launch-import.json").exists()
        return
    assert job.status == lj.DONE and job.import_step.state == lj.STEP_DONE, job.error
    assert box.verify(rows=True)["config"]["agents"] == ["alice", "default"]
