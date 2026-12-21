"""The SSM creation capability and the destination's exclusive publication, offline."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from member_memory_helpers import env  # noqa: F401 -- fixture dependency
from test_memory_cloud_sync_restore_live import registered_destination  # noqa: F401 -- fixture
from test_memory_cloud_sync_restore_live import (
    OWNER,
    ROWS,
    SOURCE,
    Remote,
    _jsonl,
)

from kiro_crew.cloud import launch_engine
from kiro_crew.cloud import launch_memory_import as transport
from kiro_crew.memory_cloud_sync import (
    cloud,
    instance,
    launch_import,
    launch_sources,
    restore_live,
    service,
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


@pytest.mark.parametrize("home", ["missing", "confirmed"], indirect=True)
def test_destination_activates_into_its_own_home(home):
    home.close_stores()  # systemctl stop releases the gateway's live writer handles.
    home.remote = Remote(_jsonl(ROWS))
    launch_import._import(SOURCE, OWNER)
    receipt = restore_live.read_record()
    assert (
        receipt["state"],
        receipt["count"],
        receipt["source_id"],
        receipt["owner"],
    ) == (restore_live.STATE_LOADED, len(ROWS), SOURCE, OWNER)
    assert receipt["destination"] == instance.recorded(service._dir()).id != SOURCE
    assert home.remote.lookups[0] == SOURCE


@pytest.mark.parametrize("mismatch", ["selection", "destination"])
def test_cross_account_refused_before_download(home, mismatch):
    home.remote = Remote(_jsonl(ROWS))
    home.remote.registrations[SOURCE if mismatch == "selection" else home.own_id] = "0" * 64
    with pytest.raises(cloud.CloudError):
        launch_import._import(SOURCE, OWNER)
    assert home.remote.downloads == 0 and not restore_live.read_record()


def test_staging_is_not_a_success_receipt_when_a_writer_blocks_activation(home):
    home.remote = Remote(_jsonl(ROWS))
    with pytest.raises(ValueError):
        launch_import._import(SOURCE, OWNER)
    assert restore_live.read_record()["state"] == restore_live.restore_record.STATE_PENDING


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
    home, tmp_path, monkeypatch, backup_at_activation
):
    """Simulate EC2 and SSM; run the actual launch worker, store writers and activation."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import AsyncMock

    from test_cloud_handlers import FakeHandle, _body, _req, _state
    from test_memory_cloud_sync_restore_live import _raw

    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.dashboard import handlers_cloud as handlers
    from kiro_crew.memory_stores import MEMBER_BACKUPS_DIR_NAME

    home.close_stores()
    home.remote = Remote(_jsonl(ROWS))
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
    backup = (
        service._dir().parent
        / "memory_stores"
        / MEMBER_BACKUPS_DIR_NAME
        / "member-alice"
        / "synthetic-backup"
    )
    if backup_at_activation:
        activate = restore_live.activate_pending

        def after_staging(lock):
            assert restore_live.read_record()["state"] == restore_live.restore_record.STATE_PENDING
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(b"preserve this backup")
            activate(lock)

        monkeypatch.setattr(restore_live, "activate_pending", after_staging)
    called = []

    def ssm(instance_id, script, profile, region, **opts):
        called.append(instance_id)
        assert instance_id == TARGET["instance_id"] and f"{SOURCE}:{OWNER}" in script
        # A separate destination worker has its own event loop and its own gateway lock.
        with ThreadPoolExecutor(1) as remote:
            remote.submit(launch_import._import, SOURCE, OWNER).result()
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
        assert restore_live.activation_failure()["reason"] == restore_live.UNSUPPORTED
        assert restore_live.read_record().get("state") != restore_live.STATE_LOADED
        return
    assert job.status == lj.DONE and job.import_step.state == lj.STEP_DONE, job.error
    home.reopen()
    assert _raw(home, "default", "user.timezone") == '"Pacific time"'
    assert _raw(home, "member-alice", "user.timezone") == '"Central time"'
