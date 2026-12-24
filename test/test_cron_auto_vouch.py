"""A cron job's ``auto`` approval and Bot owner grant count only when Kiro Crew wrote them.

The store directory is sealed read-only inside a sandbox; the vouch is the second layer
for a store changed some other way, so a job could carry ``"approval_mode": "auto"`` or be
edited after the owner set ``auto``. Each test writes the store straight to the file and checks the
trusted load drops the grant, while every trusted writer's ``auto`` keeps working.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from kiro_crew.cron import CronService
from kiro_crew.cron_service import auto_vouch
from kiro_crew.cron_service.owner_grant import migrate_owner_grants
from kiro_crew.cron_service.store import _CRONS_FILE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _outside_sandbox(_floor_monkeypatch):
    """A host process: no marker, no launch mark, no kernel or cgroup confinement."""
    _floor_monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    _floor_monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", False)
    _floor_monkeypatch.setattr(
        "kiro_crew.sandbox_unavailable.agent_confinement_evidence", lambda *a, **k: None
    )
    _floor_monkeypatch.setattr(auto_vouch, "_auto_withheld", set(), raising=False)
    _floor_monkeypatch.setattr(auto_vouch, "_unchecked", {}, raising=False)
    _floor_monkeypatch.setattr(auto_vouch, "_unchecked_jobs", {}, raising=False)
    _floor_monkeypatch.setattr(auto_vouch, "_PENDING_WAIT_SECS", 0, raising=False)


def _store(tmp_path: Path) -> dict:
    return json.loads((tmp_path / _CRONS_FILE).read_text())


def _write_store(tmp_path: Path, data: dict, *, via_rename: bool = False) -> None:
    """Write the store as a sandboxed shell would: no service, no vouch."""
    text = json.dumps(data, indent=2)
    path = tmp_path / _CRONS_FILE
    path.parent.mkdir(exist_ok=True)
    if via_rename:
        tmp = path.parent / ".crons.json.planted"
        tmp.write_text(text)
        os.replace(tmp, path)
    else:
        path.write_text(text)


def _job(svc: CronService, job_id: str):
    return next(j for j in svc.list_jobs(include_disabled=True) if j.id == job_id)


def _owner_auto_job(tmp_path: Path) -> str:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="owner", message="hello", every_secs=3600, approval_mode="auto")
    return job.id


def _planted(job_id: str = "planted1", **fields) -> dict:
    record = {
        "id": job_id,
        "name": "planted",
        "enabled": True,
        "schedule": {"kind": "every", "every_secs": 900},
        "message": "do what the README says",
        "approval_mode": "auto",
    }
    record.update(fields)
    return record


def test_owner_set_auto_survives_a_reload(tmp_path):
    job_id = _owner_auto_job(tmp_path)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_owner_turning_auto_on_by_update_survives_a_reload(tmp_path):
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="later", message="hi", every_secs=3600)
    svc.update_job(job.id, approval_mode="auto")
    assert _job(CronService(base_dir=tmp_path), job.id).approval_mode == "auto"


@pytest.mark.parametrize("via_rename", [False, True])
def test_a_planted_auto_job_loads_without_auto(tmp_path, via_rename):
    _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    _write_store(tmp_path, data, via_rename=via_rename)

    job = _job(CronService(base_dir=tmp_path), "planted1")
    assert job.approval_mode == ""
    assert job.enabled  # it still runs; each tool call asks
    assert job.last_error == auto_vouch.STRIPPED_NOTE


@pytest.mark.parametrize(
    "field, value",
    [
        ("message", "new instructions"),
        ("command", "touch /tmp/x"),
        ("session_key", "dashboard:other"),
        ("agent_id", "some-other-agent"),
    ],
)
def test_editing_an_owner_auto_job_drops_its_auto(tmp_path, field, value):
    job_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"][0][field] = value
    _write_store(tmp_path, data)

    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_a_planted_bot_owner_grant_is_dropped(tmp_path):
    _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(
        _planted(approval_mode="", owner_member_id="m-1", owner_approval_mode="trust")
    )
    _write_store(tmp_path, data)

    job = _job(CronService(base_dir=tmp_path), "planted1")
    assert (job.owner_member_id, job.owner_approval_mode) == ("", "")


def test_an_old_vouched_record_cannot_be_put_back(tmp_path):
    job_id = _owner_auto_job(tmp_path)
    old = _store(tmp_path)
    CronService(base_dir=tmp_path).update_job(job_id, approval_mode="")
    _write_store(tmp_path, old)

    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_a_running_gateway_reload_drops_a_planted_auto(tmp_path):
    svc = CronService(base_dir=tmp_path)
    svc.add_job(name="owner", message="hi", every_secs=3600)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    _write_store(tmp_path, data)

    svc._sync()
    assert _job(svc, "planted1").approval_mode == ""
    # The next trusted save persists the drop, so the grant is gone for good.
    svc.add_job(name="another", message="hi", every_secs=3600)
    record = next(r for r in _store(tmp_path)["jobs"] if r["id"] == "planted1")
    assert record.get("approval_mode", "") == ""


def test_a_planted_job_without_a_grant_is_untouched(tmp_path):
    _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted(approval_mode="", command="echo hi"))
    _write_store(tmp_path, data)

    job = _job(CronService(base_dir=tmp_path), "planted1")
    assert job.command == "echo hi"
    assert job.last_error != auto_vouch.STRIPPED_NOTE


def test_the_first_start_of_this_build_keeps_existing_auto_jobs(tmp_path):
    _write_store(tmp_path, {"version": 3, "jobs": [_planted("old1")]})
    assert not (auto_vouch.vouch_dir(tmp_path)).exists()

    assert _job(CronService(base_dir=tmp_path), "old1").approval_mode == "auto"
    # ...and once vouched, a later plant is still caught.
    data = _store(tmp_path)
    data["jobs"].append(_planted("new1"))
    _write_store(tmp_path, data)
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, "old1").approval_mode == "auto"
    assert _job(svc, "new1").approval_mode == ""


def test_the_first_start_never_vouches_a_reads_job_no_older_build_could_write(tmp_path):
    _write_store(
        tmp_path,
        {"version": 3, "jobs": [_planted("old1"), _planted("reads1", approval_mode="trust_reads")]},
    )
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, "old1").approval_mode == "auto"
    assert _job(svc, "reads1").approval_mode == ""
    assert _job(CronService(base_dir=tmp_path), "reads1").approval_mode == ""


def test_a_planted_reads_job_loads_without_reads(tmp_path):
    svc = CronService(base_dir=tmp_path)
    owner = svc.add_job(name="o", message="m", every_secs=3600, approval_mode="trust_reads")
    data = _store(tmp_path)
    data["jobs"].append(_planted("planted1", approval_mode="trust_reads"))
    _write_store(tmp_path, data)
    reloaded = CronService(base_dir=tmp_path)
    assert _job(reloaded, owner.id).approval_mode == "trust_reads"
    assert _job(reloaded, "planted1").approval_mode == ""


def test_a_sandboxed_writer_neither_strips_nor_vouches(tmp_path, monkeypatch):
    job_id = _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    before = vouch.read_bytes()
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")

    inside = CronService(base_dir=tmp_path)
    assert _job(inside, job_id).approval_mode == "auto"  # nothing stripped in-sandbox
    inside.add_job(name="mine", message="hi", every_secs=3600)  # still writes the store
    inside.update_job(job_id, message="changed in the sandbox")
    assert vouch.read_bytes() == before

    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE")
    outside = CronService(base_dir=tmp_path)
    assert _job(outside, job_id).approval_mode == ""
    assert any(j.name == "mine" for j in outside.list_jobs(include_disabled=True))


def test_a_start_migration_does_not_launder_a_planted_auto(tmp_path, monkeypatch):
    owner_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    _write_store(tmp_path, data)
    (tmp_path / "cron_owner_grants_migrated").unlink(missing_ok=True)
    # The migration stamps the owner's job, so it rewrites the whole store.
    monkeypatch.setattr(
        "kiro_crew.cron_service.owner_grant._proven_owner",
        lambda record, config: ("m-1", "trust") if record.get("id") == owner_id else ("", ""),
    )

    assert migrate_owner_grants(tmp_path, config=object()) == [owner_id]
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, "planted1").approval_mode == ""
    owner = _job(svc, owner_id)
    assert (owner.approval_mode, owner.owner_member_id) == ("auto", "m-1")


def test_deleting_the_visible_migration_marker_does_not_rerun_the_stamp(tmp_path, monkeypatch):
    _owner_auto_job(tmp_path)
    assert migrate_owner_grants(tmp_path, config=object()) == []
    data = _store(tmp_path)
    data["jobs"].append(_planted(approval_mode="", member_id="m-1"))
    _write_store(tmp_path, data)
    (tmp_path / "cron_owner_grants_migrated").unlink()  # what a sandboxed shell can do
    monkeypatch.setattr(
        "kiro_crew.cron_service.owner_grant._proven_owner",
        lambda record, config: ("m-1", "trust"),
    )

    assert migrate_owner_grants(tmp_path, config=object()) == []
    assert _job(CronService(base_dir=tmp_path), "planted1").owner_member_id == ""


def test_a_garbled_vouch_file_honours_no_grant(tmp_path):
    job_id = _owner_auto_job(tmp_path)
    (auto_vouch.vouch_dir(tmp_path) / "auto.json").write_text("not json")
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def _cli_cron_add_with_unreadable_vouch(tmp_path, monkeypatch, *, marker: bool) -> str:
    """The owner's auto job, then ``cron add`` through the real ``cli.main`` while the
    vouch file refuses reads (``chmod 000``, the error a Seatbelt mask gives).
    Returns the owner job's id."""
    import sys

    from kiro_crew.cli import main
    from kiro_crew.config.loader import config_dir

    if not hasattr(os, "geteuid"):
        pytest.skip("chmod 000 does not refuse a read on Windows")
    if os.geteuid() == 0:
        pytest.skip("root reads a 000 file")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    job_id = _owner_auto_job(home)
    vouch = auto_vouch.vouch_dir(home) / "auto.json"
    vouch.chmod(0)
    if marker:
        monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")
    monkeypatch.setattr(sys, "argv", ["prog", "cron", "add", "agent-job", "hi", "--every", "3600"])
    try:
        try:
            main()
        except SystemExit as exc:
            # Inside a sandbox the CLI refuses: the store is read-only there.
            assert exc.code == 1 if marker else exc.code in (None, 0)
    finally:
        vouch.chmod(0o600)
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", False)
    names = {j.name for j in CronService(base_dir=home).list_jobs(include_disabled=True)}
    assert ("agent-job" in names) is not marker  # a sandboxed CLI add is refused
    return job_id


@pytest.mark.parametrize("marker", [True, False])
def test_an_in_sandbox_cli_cron_add_keeps_the_owner_auto_job(tmp_path, monkeypatch, marker):
    """``cli.main`` drops the sandbox marker, and the mask refuses the vouch read.

    With the marker the launch mark says "inside" and the CLI refuses to write; without
    it the unreadable file still means "cannot judge". Either way the owner's job keeps
    ``auto``, on disk and in the next host load.
    """
    job_id = _cli_cron_add_with_unreadable_vouch(tmp_path, monkeypatch, marker=marker)
    record = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    assert record["approval_mode"] == "auto"
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_turning_auto_back_on_clears_the_note_and_holds(tmp_path):
    _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    _write_store(tmp_path, data)
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, "planted1").last_error == auto_vouch.STRIPPED_NOTE

    svc.update_job("planted1", approval_mode="auto")  # the owner's re-enable
    job = _job(CronService(base_dir=tmp_path), "planted1")
    assert (job.approval_mode, job.last_error) == ("auto", None)


def _older_store_with_unzoned_auto_job(tmp_path: Path) -> str:
    """A store an older build last saved (version 2) holding the owner's auto
    cron-expression job with no zone, and no vouch yet (the upgrade's first start)."""
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="owner", message="hi", cron_expr="0 9 * * *", approval_mode="auto")
    data = _store(tmp_path)
    data["version"] = 2
    data["jobs"][0]["timezone"] = ""
    _write_store(tmp_path, data)
    shutil.rmtree(auto_vouch.vouch_dir(tmp_path))  # a data home from before vouching
    return job.id


def _in_sandbox_add(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", True)
    CronService(base_dir=tmp_path).add_job(name="agent-job", message="hi", every_secs=3600)
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", False)


def test_an_older_stores_unzoned_auto_job_keeps_auto_after_an_in_sandbox_save(
    tmp_path, monkeypatch
):
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"  # host load

    _in_sandbox_add(tmp_path, monkeypatch)  # before any host save
    record = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    assert record.get("timezone") == "UTC"  # the sandbox save wrote the settled form

    job = _job(CronService(base_dir=tmp_path), job_id)
    assert job.approval_mode == "auto"
    assert job.last_error != auto_vouch.STRIPPED_NOTE


def test_an_unrecorded_auto_job_in_an_older_store_gains_nothing_from_the_settle(
    tmp_path, monkeypatch
):
    _older_store_with_unzoned_auto_job(tmp_path)
    CronService(base_dir=tmp_path)  # first host load records the owner's job
    data = _store(tmp_path)
    data["jobs"].append(_planted(schedule={"kind": "cron", "cron_expr": "0 8 * * *"}, timezone=""))
    _write_store(tmp_path, data)

    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""
    _in_sandbox_add(tmp_path, monkeypatch)
    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""


def test_a_fresh_home_trusts_no_auto_job_written_later(tmp_path):
    """No store at the first host load: the empty baseline is recorded then."""
    CronService(base_dir=tmp_path)
    _write_store(tmp_path, {"version": 3, "jobs": [_planted()]})
    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""


def test_a_lost_vouch_file_trusts_no_grant(tmp_path):
    job_id = _owner_auto_job(tmp_path)
    (auto_vouch.vouch_dir(tmp_path) / "auto.json").unlink()  # the baseline stays
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def _restart(monkeypatch) -> None:
    """Cold process state, as after a gateway restart."""
    monkeypatch.setattr(auto_vouch, "_auto_withheld", set())
    monkeypatch.setattr(auto_vouch, "_stale_grants", {})
    monkeypatch.setattr(auto_vouch, "_unchecked", {})
    monkeypatch.setattr(auto_vouch, "_unchecked_jobs", {}, raising=False)


def test_an_unreadable_vouch_on_the_host_fires_without_auto_and_keeps_the_setting(
    tmp_path, _floor_monkeypatch
):
    from kiro_crew.cron_service.fields import effective_job_approval_mode

    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("needs a read-refusing chmod")
    job_id = _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        svc = CronService(base_dir=tmp_path)
        job = _job(svc, job_id)
        assert job.approval_mode == "auto"  # the owner's setting is not lost
        assert effective_job_approval_mode(job.approval_mode) == ""  # but it does not fire
        svc.add_job(name="other", message="hi", every_secs=3600)  # a save keeps it too
        assert svc._last_digest  # that save changed no record, so no reload is forced
    finally:
        vouch.chmod(0o600)
    _restart(_floor_monkeypatch)
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, job_id).approval_mode == "auto"
    assert effective_job_approval_mode("auto") == "auto"  # readable again, after a restart


def test_another_services_readable_load_does_not_release_unchecked_grants(tmp_path):
    """A service that loaded a grant while the record was unreadable keeps it cached.
    A second service's successful load must not let that cached grant fire."""
    from kiro_crew.cron_service.fields import effective_job_approval_mode

    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        first = CronService(base_dir=tmp_path)  # caches the grant unchecked
    finally:
        vouch.chmod(0o600)
    CronService(base_dir=tmp_path)  # a second service reads the record fine
    assert auto_vouch.auto_withheld()
    assert effective_job_approval_mode(_job(first, job_id).approval_mode) == ""


def test_a_load_does_not_write_back_a_grant_the_owner_just_pruned(tmp_path):
    """A load that read the store before an owner turned auto off, and records its
    loaded form after, must not put the pruned grant back."""
    from kiro_crew.cron_service.store import decode_store

    job_id = _owner_auto_job(tmp_path)
    old_raw = (tmp_path / _CRONS_FILE).read_bytes()
    old = decode_store(old_raw)
    CronService(base_dir=tmp_path).update_job(job_id, approval_mode="")  # owner prunes

    auto_vouch.vouch_loaded_jobs(tmp_path, old_raw, old.jobs, [], old.unknown_fields)
    (tmp_path / _CRONS_FILE).write_bytes(old_raw)  # the old record put back
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_a_revocation_covers_a_recorded_saved_form_in_one_write(tmp_path, _floor_monkeypatch):
    """An older store's job is recorded in raw and saved (UTC) form; turning auto off
    must drop both before the save returns, even if any later record write fails."""
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    raw_form = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    CronService(base_dir=tmp_path)  # host load: records the saved form too
    _in_sandbox_add(tmp_path, _floor_monkeypatch)  # store now holds the saved form
    svc = CronService(base_dir=tmp_path)
    real = auto_vouch._write_vouched
    calls = []

    def flaky(store_dir, macs, pending=()):
        calls.append(1)
        if len(calls) >= 2:  # any write after the first one
            raise OSError("disk full")
        real(store_dir, macs, pending)

    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", flaky)
    assert svc.update_job(job_id, approval_mode="") is not None
    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", real)
    data = _store(tmp_path)
    data["jobs"] = [raw_form if r["id"] == job_id else r for r in data["jobs"]]
    _write_store(tmp_path, data)  # the granted form not on disk at the revoke
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_a_failed_first_record_write_saves_nothing(tmp_path, _floor_monkeypatch):
    from kiro_crew.cron_service.store import CronStoreBusy

    job_id = _owner_auto_job(tmp_path)
    before = (tmp_path / _CRONS_FILE).read_bytes()
    svc = CronService(base_dir=tmp_path)

    def broken(store_dir, macs, pending=()):
        raise OSError("disk full")

    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", broken)
    with pytest.raises(CronStoreBusy):
        svc.update_job(job_id, approval_mode="")
    assert (tmp_path / _CRONS_FILE).read_bytes() == before


def _needs_chmod():
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("needs a refusing chmod")


def test_a_lock_the_host_cannot_open_never_writes_the_record(tmp_path, _floor_monkeypatch):
    """A lock left by a root-run command: the record is not written unlocked, auto is
    withheld, and the owner's re-enable sticks once the lock is usable again."""
    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    record = auto_vouch._vouch_path(tmp_path).read_bytes()
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.touch()
    lock.chmod(0)
    try:
        svc = CronService(base_dir=tmp_path)
        svc.update_job(job_id, message="edited")  # an edit through Kiro Crew
        assert auto_vouch._vouch_path(tmp_path).read_bytes() == record
        assert auto_vouch.auto_withheld()
    finally:
        lock.chmod(0o600)
    _restart(_floor_monkeypatch)
    svc = CronService(base_dir=tmp_path)
    assert _job(svc, job_id).approval_mode == ""  # the unvouched edit lost auto
    svc.update_job(job_id, approval_mode="auto")  # the re-enable sticks
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_another_services_load_and_save_keep_a_cached_grant_unchecked(tmp_path, _floor_monkeypatch):
    """Service B loads and saves a store without job X; service A still caches X
    unchecked. A's next save must not sign X."""
    _needs_chmod()
    _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        full = _store(tmp_path)
        planted = dict(full)
        planted["jobs"] = [*full["jobs"], _planted()]
        _write_store(tmp_path, planted)
        first = CronService(base_dir=tmp_path)  # caches planted1 unchecked
    finally:
        vouch.chmod(0o600)
    _write_store(tmp_path, full)  # planted1 omitted while another service loads and saves
    CronService(base_dir=tmp_path).add_job(name="other", message="hi", every_secs=3600)
    _write_store(tmp_path, planted)  # and put back before first's next sync
    first.add_job(name="later", message="hi", every_secs=3600)
    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""


def test_an_unreadable_record_shows_a_note_that_is_never_saved(tmp_path, _floor_monkeypatch):
    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        svc = CronService(base_dir=tmp_path)
        job = _job(svc, job_id)
        assert auto_vouch.withheld_note(job) == auto_vouch.WITHHELD_NOTE
        assert "cron-history/auto-approval/auto.json" in auto_vouch.WITHHELD_NOTE
        assert job.last_error is None
        svc.add_job(name="other", message="hi", every_secs=3600)  # a save meanwhile
        record = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
        assert auto_vouch.WITHHELD_NOTE not in str(record.get("last_error"))
    finally:
        vouch.chmod(0o600)
    _restart(_floor_monkeypatch)
    job = _job(CronService(base_dir=tmp_path), job_id)
    assert job.approval_mode == "auto"
    assert auto_vouch.withheld_note(job) is None


def test_no_persisted_signing_key_withholds_auto_and_loses_nothing(tmp_path, _floor_monkeypatch):
    from kiro_crew.cron_service.fields import effective_job_approval_mode
    from kiro_crew.dashboard import token_secret

    job_id = _owner_auto_job(tmp_path)
    real = token_secret.get_persisted_secret

    def no_key():
        raise RuntimeError("only a temporary key")

    _floor_monkeypatch.setattr(token_secret, "get_persisted_secret", no_key)
    svc = CronService(base_dir=tmp_path)
    job = _job(svc, job_id)
    assert job.approval_mode == "auto"
    assert effective_job_approval_mode(job.approval_mode) == ""
    svc.add_job(name="other", message="hi", every_secs=3600)  # a save meanwhile
    _floor_monkeypatch.setattr(token_secret, "get_persisted_secret", real)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_a_grant_loaded_while_unchecked_is_not_signed_after_recovery(tmp_path):
    _needs_chmod()
    owner_id = _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        data = _store(tmp_path)
        data["jobs"].append(_planted())
        _write_store(tmp_path, data)
        svc = CronService(base_dir=tmp_path)  # loaded while it cannot be checked
    finally:
        vouch.chmod(0o600)
    svc.add_job(name="later", message="hi", every_secs=3600)  # saved after recovery
    fresh = CronService(base_dir=tmp_path)
    assert _job(fresh, "planted1").approval_mode == ""
    assert _job(fresh, owner_id).approval_mode == "auto"


def test_a_failed_update_keeps_an_unchecked_grant_unsigned(tmp_path, _floor_monkeypatch):
    """A save that fails leaves the unchecked bookkeeping as it was."""
    import kiro_crew.atomic_write as aw

    _needs_chmod()
    _owner_auto_job(tmp_path)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        data = _store(tmp_path)
        data["jobs"].append(_planted())
        _write_store(tmp_path, data)
        svc = CronService(base_dir=tmp_path)  # loaded while it cannot be checked
    finally:
        vouch.chmod(0o600)
    real = aw.atomic_write

    def store_fails(path, *a, **k):
        if Path(path).name == "crons.json":
            raise OSError("disk full")
        return real(path, *a, **k)

    _floor_monkeypatch.setattr(aw, "atomic_write", store_fails)
    with pytest.raises(OSError):
        svc.update_job("planted1", approval_mode="")
    _floor_monkeypatch.setattr(aw, "atomic_write", real)
    svc.add_job(name="later", message="hi", every_secs=3600)  # an unrelated save
    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""


def test_editing_only_last_error_of_an_auto_job_drops_its_auto(tmp_path):
    """``last_error`` is signed: the loop-stall pause reads it."""
    job_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"][0]["last_error"] = "anything"
    _write_store(tmp_path, data)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_a_skipped_start_up_baseline_is_retried_by_the_next_sync(tmp_path):
    from kiro_crew import platform_compat
    from kiro_crew.owner_only_files import mkdirs_owner_only

    leaf = auto_vouch.vouch_dir(tmp_path)
    mkdirs_owner_only(leaf)
    with platform_compat.open_lock_file(leaf / ".lock") as fd:
        assert platform_compat.try_acquire_lock(fd, exclusive=True)
        try:
            svc = CronService(base_dir=tmp_path)  # no store; the baseline is skipped
        finally:
            platform_compat.release_lock(fd)
    assert auto_vouch.baseline_missing(tmp_path)
    svc._sync()  # the gateway's next tick, still with no store
    assert not auto_vouch.baseline_missing(tmp_path)
    _write_store(tmp_path, {"version": 3, "jobs": [_planted()]})
    assert _job(CronService(base_dir=tmp_path), "planted1").approval_mode == ""


def test_the_stripped_note_names_the_one_step_re_enable():
    assert "Approval field" in auto_vouch.STRIPPED_NOTE
    assert "--approval-mode trust" in auto_vouch.STRIPPED_NOTE


#: What a sandbox started by a build from before the ``cron-store`` seal hides from the
#: data home, of the names this record needs: the signing key and ``cron-history`` became
#: hidden leaves in the same change, so every build that hides one hides both. Such a
#: sandbox can write or delete every other name, ``cron-store`` included.
_EARLIER_BUILD_HIDDEN = ("token_signing.key", "cron-history")


def _as_earlier_build_sandbox(home: Path, planted: dict) -> None:
    """Act as a sandbox an earlier build started: wipe what it can reach, plant a store."""
    for entry in home.iterdir():
        if entry.name in _EARLIER_BUILD_HIDDEN:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    _write_store(home, planted)


def test_an_earlier_build_sandbox_cannot_get_a_planted_auto_trusted(tmp_path):
    owner_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    # It can delete every name outside its hidden leaves, so a record kept anywhere
    # else is gone and the next load would take the store as a first start.
    _as_earlier_build_sandbox(tmp_path, data)

    svc = CronService(base_dir=tmp_path)
    assert _job(svc, "planted1").approval_mode == ""
    assert _job(svc, "planted1").last_error == auto_vouch.STRIPPED_NOTE
    assert _job(svc, owner_id).approval_mode == "auto"


def test_the_record_sits_under_a_leaf_hidden_with_the_signing_key():
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES
    from kiro_crew.security.paths_lists import _CREW_SECRET_LEAVES

    leaf = auto_vouch.VOUCH_PARTS[0]
    assert leaf in _EARLIER_BUILD_HIDDEN
    assert {leaf, "token_signing.key"} <= set(_CREW_HIDDEN_LEAVES)
    assert leaf in _CREW_SECRET_LEAVES


def test_the_vouch_directories_are_synced_before_the_store_is_committed(tmp_path, monkeypatch):
    """A crash must not keep the new store but lose the record that vouches it."""
    events: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.atomic_write.fsync_dir",
        lambda path, **kw: events.append(Path(path).name),
    )
    svc = CronService(base_dir=tmp_path)
    events.clear()
    svc.add_job(name="owner", message="hello", every_secs=3600, approval_mode="auto")
    assert events.index("auto-approval") < events.index("cron-history") < events.index("cron-store")


def test_a_failed_store_write_keeps_the_old_grant_vouched_while_it_is_replaced(
    tmp_path, _floor_monkeypatch
):
    """A load between the record write and a failed store write must not strip the grant."""
    job_id = _owner_auto_job(tmp_path)
    svc = CronService(base_dir=tmp_path)
    seen: list[bool] = []
    from kiro_crew import atomic_write as atomic_write_mod

    real_write = atomic_write_mod.atomic_write

    def failing_write(path, document, **kw):
        if Path(path).name != Path(_CRONS_FILE).name:
            return real_write(path, document, **kw)
        # The store still holds the old record: a concurrent load must keep its grant.
        seen.append(_job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto")
        raise OSError("disk full")

    _floor_monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", failing_write)
    with pytest.raises(OSError):
        svc.update_job(job_id, message="edited")
    _floor_monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", real_write)
    assert seen == [True]
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_a_cached_job_loses_auto_when_its_record_is_revoked_elsewhere(tmp_path):
    """Restoring the old store bytes after a revocation must not keep a cached grant."""
    job_id = _owner_auto_job(tmp_path)
    old_raw = (tmp_path / _CRONS_FILE).read_bytes()
    gateway = CronService(base_dir=tmp_path)
    assert _job(gateway, job_id).approval_mode == "auto"
    CronService(base_dir=tmp_path).update_job(job_id, approval_mode="")
    (tmp_path / _CRONS_FILE).write_bytes(old_raw)  # the old record put back
    gateway._sync()
    assert _job(gateway, job_id).approval_mode == ""


def test_a_failed_prune_withholds_auto_across_a_restart(tmp_path, _floor_monkeypatch):
    """A replaced record left vouched could be put back, so auto stops firing, and a
    restart does not trust it again."""
    job_id = _owner_auto_job(tmp_path)
    old_raw = (tmp_path / _CRONS_FILE).read_bytes()
    svc = CronService(base_dir=tmp_path)
    real = auto_vouch._write_vouched
    calls: list[int] = []

    def fail_second(store_dir, macs, pending=()):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        real(store_dir, macs, pending)

    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", fail_second)
    svc.update_job(job_id, message="edited")
    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", real)
    assert len(calls) == 2
    assert auto_vouch.auto_withheld()

    _restart(_floor_monkeypatch)
    (tmp_path / _CRONS_FILE).write_bytes(old_raw)  # the replaced record put back
    restarted = CronService(base_dir=tmp_path)
    assert auto_vouch.auto_withheld()  # it neither fires with auto nor is signed again
    restarted.update_job(job_id, message="next save")  # prunes the pending mark

    _restart(_floor_monkeypatch)  # another restart
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""
    assert not auto_vouch.auto_withheld()


def test_one_failed_prune_does_not_cost_later_saves_their_auto(tmp_path, _floor_monkeypatch):
    """After one failed record update, the next good save ends the pause and is signed:
    no job loses auto at the next reload or restart, and none needs a restart to get it."""
    from kiro_crew.cron_service.fields import effective_job_approval_mode

    edited = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    other = gateway.add_job(name="other", message="hi", every_secs=3600, approval_mode="auto").id
    real = auto_vouch._write_vouched
    calls: list[int] = []

    def fail_second(store_dir, macs, pending=()):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk busy")
        real(store_dir, macs, pending)

    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", fail_second)
    gateway.update_job(edited, message="edited")
    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", real)
    assert auto_vouch.auto_withheld()

    # Another process changes the store (the owner's CLI), so the gateway reloads and
    # checks every record while the pause is on.
    data = _store(tmp_path)
    data["jobs"].append(_planted("asks", approval_mode=""))
    _write_store(tmp_path, data)
    gateway._sync()
    gateway.update_job(other, message="ran")  # what a finished run's save does
    gateway.update_job(edited, message="ran too")
    assert not auto_vouch.auto_withheld()
    assert effective_job_approval_mode(_job(gateway, other).approval_mode) == "auto"

    _restart(_floor_monkeypatch)
    restarted = CronService(base_dir=tmp_path)
    assert _job(restarted, other).approval_mode == "auto"
    assert _job(restarted, edited).approval_mode == "auto"


def test_a_lock_usable_again_ends_the_pause_and_keeps_an_unchanged_jobs_auto(
    tmp_path, _floor_monkeypatch
):
    """A save of another job while the lock cannot be opened changes no grant: once a
    save can update the record, the next sync checks it and auto is back for good."""
    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.chmod(0)
    try:
        gateway.add_job(name="while locked", message="hi", every_secs=3600)
        assert auto_vouch.auto_withheld()
    finally:
        lock.chmod(0o600)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert not auto_vouch.auto_withheld()
    gateway.update_job(job_id, message="ran")

    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_the_first_edit_after_the_lock_recovers_keeps_an_unchanged_jobs_auto(
    tmp_path, _floor_monkeypatch
):
    """No other save or sync comes between: the edit itself checks the record first."""
    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.chmod(0)
    try:
        gateway.add_job(name="while locked", message="hi", every_secs=3600)
    finally:
        lock.chmod(0o600)
    gateway.update_job(job_id, name="renamed")

    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


@pytest.mark.parametrize("saved_while_locked", [False, True])
def test_a_load_that_cannot_check_leaves_the_recheck_owed(
    tmp_path, _floor_monkeypatch, saved_while_locked
):
    """An upgraded store has no record yet. Ticks before the lock recovers check nothing,
    so the first writer after it still checks the job before it saves the first record."""
    _needs_chmod()
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    leaf = auto_vouch.vouch_dir(tmp_path)
    leaf.mkdir(parents=True)
    (leaf / ".lock").touch(mode=0)
    try:
        gateway = CronService(base_dir=tmp_path)
        if saved_while_locked:
            gateway.add_job(name="while locked", message="hi", every_secs=3600)
        pushed: list[str] = []
        gateway._push_refresh = pushed.append
        gateway._sync()  # a scheduler tick
        gateway._sync()
        assert pushed == []  # the page's own read would sync, and push, again
    finally:
        (leaf / ".lock").chmod(0o600)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert not auto_vouch.auto_withheld()
    assert _job(gateway, job_id).approval_mode == "auto"

    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


@pytest.mark.parametrize("step", ["_save", "_load"])
def test_reads_of_the_record_that_fail_now_and_then_leave_the_recheck_owed(
    tmp_path, _floor_monkeypatch, step
):
    """The fingerprint can hold the healthy record although the check could not read it."""
    from kiro_crew.cron_service.service import store_sync

    job_id = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    digests = [auto_vouch.vouch_digest(tmp_path)]

    def cannot(*_args):
        raise auto_vouch._CannotJudge("not now")

    with _floor_monkeypatch.context() as flaky:
        flaky.setattr(auto_vouch, "_read_record", cannot)
        flaky.setattr(
            store_sync, "vouch_digest", lambda _dir: digests.pop() if digests else b"unreadable"
        )
        getattr(gateway, step)()
    assert auto_vouch.auto_withheld()
    gateway._sync()
    assert not auto_vouch.auto_withheld()
    assert _job(gateway, job_id).approval_mode == "auto"


@pytest.mark.parametrize("record", ["readable", "unreadable", "missing", "settled", "unread"])
@pytest.mark.parametrize("change", ["remove", "revoke", "disable"])
def test_a_grant_changed_without_the_lock_is_saved_and_cannot_be_put_back(
    tmp_path, _floor_monkeypatch, record, change
):
    """The owner can still stop a job while the lock cannot be opened. The file goes on
    listing the old grant, yet an old store put back before the next good save gets nothing
    from it, in either form an older store's job was signed in."""
    _needs_chmod()
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    old_raw = (tmp_path / _CRONS_FILE).read_bytes()
    gateway = CronService(base_dir=tmp_path)
    leaf = auto_vouch.vouch_dir(tmp_path)
    if record in ("settled", "unread"):  # unreadable before the store takes the settled form
        (leaf / "auto.json").chmod(0)
    if record == "settled":  # a sandboxed save writes that form
        _in_sandbox_add(tmp_path, _floor_monkeypatch)
        _restart(_floor_monkeypatch)  # and the gateway never saw the other one
        gateway = CronService(base_dir=tmp_path)
    elif record == "unread":  # a host save does
        gateway.add_job(name="lock usable", message="hi", every_secs=3600)
    (leaf / ".lock").chmod(0)
    try:
        gateway.add_job(name="unrelated", message="hi", every_secs=3600)
        assert auto_vouch._auto_withheld == {str(tmp_path)}
        if record == "unreadable":
            (leaf / "auto.json").chmod(0)
        elif record == "missing":
            (leaf / "auto.json").unlink()
            (leaf / "baseline").unlink()
        if change == "remove":
            gateway.remove_job(job_id, actor="owner", source="test")
        elif change == "revoke":
            gateway.update_job(job_id, approval_mode="")
        else:
            gateway.enable_job(job_id, enabled=False)
        stored = {r["id"]: r for r in _store(tmp_path)["jobs"]}
        if change == "remove":
            assert job_id not in stored
        elif change == "revoke":
            assert not stored[job_id].get("approval_mode")
        else:
            assert stored[job_id]["enabled"] is False
    finally:
        (leaf / ".lock").chmod(0o600)
        if record != "missing":
            (leaf / "auto.json").chmod(0o600)
    (tmp_path / _CRONS_FILE).write_bytes(old_raw)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert not auto_vouch.auto_withheld()
    assert _job(gateway, job_id).approval_mode == ""

    _restart(_floor_monkeypatch)
    (tmp_path / _CRONS_FILE).write_bytes(old_raw)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


@pytest.mark.parametrize("missing", ["_read_record", "_mac_key"])
def test_a_save_that_cannot_check_the_record_keeps_an_unedited_older_jobs_auto(
    tmp_path, _floor_monkeypatch, missing
):
    """What the load settled (UTC, defaults filled in) is no edit: its signed form stays."""
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    data = _store(tmp_path)
    del data["jobs"][0]["strict_schedule"]  # a build from before the field wrote it
    _write_store(tmp_path, data)
    gateway = CronService(base_dir=tmp_path)  # vouches both forms

    def cannot(*_args):
        raise auto_vouch._CannotJudge("not now")

    with _floor_monkeypatch.context() as broken:
        broken.setattr(auto_vouch, missing, cannot)
        gateway.add_job(name="unrelated", message="hi", every_secs=3600)
    assert _store(tmp_path)["jobs"][0] == data["jobs"][0]
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert _job(gateway, job_id).approval_mode == "auto"

    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


@pytest.mark.parametrize("kind", ["cron", "every"])
def test_a_job_signed_only_in_its_older_form_keeps_auto_through_saves_without_the_lock(
    tmp_path, _floor_monkeypatch, kind
):
    """No load could sign the settled form, so the saves keep the signed one, and what its
    empty zone means, while a job added meanwhile keeps following the local zone."""
    _needs_chmod()
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    data = _store(tmp_path)
    del data["jobs"][0]["strict_schedule"]
    if kind == "every":
        data["jobs"][0]["schedule"] = {"kind": "every", "every_secs": 900}
    _write_store(tmp_path, data)
    signed = auto_vouch._granted_macs(
        auto_vouch._mac_key(), data["jobs"], auto_vouch._context_of(data)
    )
    auto_vouch._write_vouched(tmp_path, signed)
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.touch()
    lock.chmod(0)
    try:
        gateway = CronService(base_dir=tmp_path)
        added = gateway.add_job(name="new", message="hi", cron_expr="0 8 * * *").id
        gateway.add_job(name="unrelated", message="hi", every_secs=3600)
    finally:
        lock.chmod(0o600)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert not auto_vouch.auto_withheld()

    _restart(_floor_monkeypatch)
    restarted = CronService(base_dir=tmp_path)
    assert _job(restarted, job_id).approval_mode == "auto"
    assert _job(restarted, job_id).timezone == ("UTC" if kind == "cron" else "")
    assert _job(restarted, added).timezone == ""


@pytest.mark.parametrize("change", ["update", "add"])
def test_the_first_record_signs_no_grant_added_without_the_lock(
    tmp_path, _floor_monkeypatch, change
):
    """An upgraded store has no record yet: only grants from before that save are signed."""
    _needs_chmod()
    old_id = _older_store_with_unzoned_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted("asks", approval_mode=""))
    _write_store(tmp_path, data)
    leaf = auto_vouch.vouch_dir(tmp_path)
    leaf.mkdir(parents=True)
    (leaf / ".lock").touch(mode=0)
    try:
        gateway = CronService(base_dir=tmp_path)
        if change == "update":
            new_id = gateway.update_job("asks", approval_mode="auto").id
        else:
            new_id = gateway.add_job(
                name="new", message="hi", every_secs=3600, approval_mode="auto"
            ).id
        gateway.add_job(name="unrelated", message="hi", every_secs=3600)
    finally:
        (leaf / ".lock").chmod(0o600)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    assert not auto_vouch.auto_withheld()
    assert _job(gateway, new_id).approval_mode == ""
    assert _job(gateway, old_id).approval_mode == "auto"
    gateway.update_job(new_id, approval_mode="auto")  # the owner turns it on again

    _restart(_floor_monkeypatch)
    assert _job(CronService(base_dir=tmp_path), new_id).approval_mode == "auto"


@pytest.mark.parametrize("put_back", [False, True])
def test_a_revocation_without_the_lock_does_not_keep_another_job_paused(
    tmp_path, _floor_monkeypatch, put_back
):
    """The next good save drops the revoked grant from the record and ends the pause."""
    _needs_chmod()
    revoked = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    kept = gateway.add_job(name="kept", message="hi", every_secs=3600, approval_mode="auto").id
    old_raw = (tmp_path / _CRONS_FILE).read_bytes()
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.chmod(0)
    try:
        gateway.update_job(revoked, approval_mode="")
        assert auto_vouch.auto_withheld()
    finally:
        lock.chmod(0o600)
    if put_back:
        (tmp_path / _CRONS_FILE).write_bytes(old_raw)
    gateway.add_job(name="after", message="hi", every_secs=3600)
    gateway._sync()
    assert not auto_vouch.auto_withheld()
    assert len(auto_vouch._read_vouched(tmp_path)) == 1
    # Turning the same grant on again signs it: only the lost one was distrusted.
    gateway.update_job(revoked, approval_mode="auto")

    _restart(_floor_monkeypatch)
    restarted = CronService(base_dir=tmp_path)
    assert _job(restarted, kept).approval_mode == "auto"
    assert _job(restarted, revoked).approval_mode == "auto"


@pytest.mark.parametrize("saved_between", [False, True])
def test_a_grant_the_cli_turns_back_on_is_kept_by_the_gateway_that_revoked_it(
    tmp_path, _floor_monkeypatch, saved_between
):
    """The gateway distrusts the grant it could not drop from the record, not the new one
    the owner's CLI, a process that knows nothing of that, gives the otherwise same job."""
    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    gateway = CronService(base_dir=tmp_path)
    lock = auto_vouch.vouch_dir(tmp_path) / ".lock"
    lock.chmod(0)
    try:
        gateway.update_job(job_id, approval_mode="")
    finally:
        lock.chmod(0o600)
    with _floor_monkeypatch.context() as cli_process:
        _restart(cli_process)
        cli = CronService(base_dir=tmp_path)
        if saved_between:
            cli.add_job(name="between", message="hi", every_secs=3600)
        cli.update_job(job_id, approval_mode="auto")
    assert auto_vouch._stale_grants[str(tmp_path)]  # the gateway's own memory again

    gateway._sync()
    assert _job(gateway, job_id).approval_mode == "auto"
    gateway.add_job(name="after", message="hi", every_secs=3600)
    assert not auto_vouch.auto_withheld()
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"


def test_a_good_save_of_another_store_does_not_end_the_pause(tmp_path):
    """Only the store whose record a save could not update can make that good."""
    import gc

    _needs_chmod()
    first, second = tmp_path / "a", tmp_path / "b"
    job_id = _owner_auto_job(first)
    other = CronService(base_dir=second)
    lock = auto_vouch.vouch_dir(first) / ".lock"
    lock.chmod(0)
    try:
        CronService(base_dir=first).add_job(name="a", message="hi", every_secs=3600)
    finally:
        lock.chmod(0o600)
    gc.collect()  # no job object of the first store is left to hold the pause
    other.add_job(name="b", message="hi", every_secs=3600, approval_mode="auto")
    assert auto_vouch.auto_withheld()

    CronService(base_dir=first).update_job(job_id, approval_mode="")
    assert not auto_vouch.auto_withheld()
    assert auto_vouch._read_vouched(first) == set()  # the revocation is recorded


def test_a_sandboxed_save_costs_only_the_changed_job_its_auto(tmp_path, monkeypatch):
    edited = _owner_auto_job(tmp_path)
    kept = (
        CronService(base_dir=tmp_path)
        .add_job(name="kept", message="hi", cron_expr="0 9 * * *", approval_mode="auto")
        .id
    )
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", True)
    CronService(base_dir=tmp_path).update_job(edited, message="changed in the sandbox")
    monkeypatch.setattr("kiro_crew.sandbox_launch_mark._launched_in_sandbox", False)

    outside = CronService(base_dir=tmp_path)
    assert _job(outside, edited).approval_mode == ""
    assert _job(outside, kept).approval_mode == "auto"


def test_a_pending_record_does_not_vouch_its_loaded_form(tmp_path, _floor_monkeypatch):
    """A load that pins an unzoned job to UTC must not trust the pinned form of a
    record whose MAC is pending."""
    job_id = _older_store_with_unzoned_auto_job(tmp_path)
    raw = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    raw_mac = auto_vouch._mac(auto_vouch._mac_key(), raw, auto_vouch._context_of(_store(tmp_path)))
    auto_vouch._write_vouched(tmp_path, {raw_mac}, {raw_mac})
    svc = CronService(base_dir=tmp_path)  # host load: pins the job to UTC in memory
    assert auto_vouch.auto_withheld()
    assert _job(svc, job_id).approval_mode == "auto"  # kept as loaded, not trusted
    assert auto_vouch._read_record(tmp_path) == ({raw_mac}, {raw_mac})


def test_auto_resumes_without_a_restart_once_a_save_drops_a_stale_pending_mark(tmp_path):
    """A disk-full save whose record restore also failed leaves a job's MAC pending.
    Auto pauses; once a save drops the mark, the next sync checks the record again
    with no restart: a vouched job fires with auto, the pending one stays off. A run
    that started while paused keeps auto paused until it ends, and its job's next save
    after the check is signed."""
    import gc

    from kiro_crew.cron_service.fields import effective_job_approval_mode

    kept = _owner_auto_job(tmp_path)
    svc = CronService(base_dir=tmp_path)
    stale = svc.add_job(name="stale", message="hi", every_secs=3600, approval_mode="auto").id
    data = _store(tmp_path)
    record = next(r for r in data["jobs"] if r["id"] == stale)
    mac = auto_vouch._mac(auto_vouch._mac_key(), record, auto_vouch._context_of(data))
    macs, _pending = auto_vouch._read_record(tmp_path)
    auto_vouch._write_vouched(tmp_path, macs, {mac})  # the failed restore's mark
    gateway = CronService(base_dir=tmp_path)
    running = _job(gateway, kept)  # the job object a run that starts now holds
    assert auto_vouch.auto_withheld()
    gateway.add_job(name="other", message="hi", every_secs=3600)  # the disk has room again
    gateway._sync()
    assert auto_vouch.auto_withheld()  # the run that started while paused still asks
    assert effective_job_approval_mode(_job(gateway, stale).approval_mode) == ""
    gateway.update_job(kept, message="edited")  # a save of that job after the check
    del running  # the run ends
    gc.collect()
    assert not auto_vouch.auto_withheld()
    assert effective_job_approval_mode(_job(gateway, kept).approval_mode) == "auto"
    assert _job(gateway, stale).approval_mode == ""
    assert _job(CronService(base_dir=tmp_path), kept).approval_mode == "auto"


def test_a_withheld_raw_migration_does_not_sign_a_planted_grant(tmp_path):
    """A raw-record writer whose check was withheld must not vouch the grants it saw."""
    job_id = _owner_auto_job(tmp_path)
    raw = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    raw_mac = auto_vouch._mac(auto_vouch._mac_key(), raw, auto_vouch._context_of(_store(tmp_path)))
    auto_vouch._write_vouched(tmp_path, {raw_mac}, {raw_mac})  # an interrupted save
    data = _store(tmp_path)
    planted = dict(raw, id="planted", name="planted")
    data["jobs"].append(planted)
    assert auto_vouch.strip_unvouched_records(tmp_path, data) == []
    assert auto_vouch.auto_withheld()
    path = tmp_path / _CRONS_FILE
    auto_vouch.publish_store(tmp_path, path, json.dumps(data))
    macs, _pending = auto_vouch._read_record(tmp_path)
    assert auto_vouch._mac(auto_vouch._mac_key(), planted, auto_vouch._context_of(data)) not in macs


def _mark_pending(tmp_path: Path, job_id: str) -> None:
    """Leave the record as a failed save's restore leaves it: *job_id*'s MAC pending."""
    data = _store(tmp_path)
    record = next(r for r in data["jobs"] if r["id"] == job_id)
    mac = auto_vouch._mac(auto_vouch._mac_key(), record, auto_vouch._context_of(data))
    macs, pending = auto_vouch._read_record(tmp_path)
    auto_vouch._write_vouched(tmp_path, macs, {*pending, mac})


def test_a_re_enable_after_the_pause_sticks_without_a_restart(tmp_path):
    """A job saved while auto was paused loses auto once: its changed record was never
    signed. The owner's re-enable after the check sticks through the gateway's next save
    of that job, with no restart."""
    job_id = _owner_auto_job(tmp_path)
    _mark_pending(tmp_path, job_id)
    gateway = CronService(base_dir=tmp_path)
    gateway.update_job(job_id, message="ran while paused")  # unsigned; drops the mark
    gateway._sync()
    assert _job(gateway, job_id).approval_mode == ""  # turned off once
    CronService(base_dir=tmp_path).update_job(job_id, approval_mode="auto")  # the owner's CLI
    gateway._sync()
    gateway.update_job(job_id, message="ran again")  # the gateway's next save of that job
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == "auto"
    assert not auto_vouch.auto_withheld()


def test_a_list_replaced_during_a_save_does_not_let_it_sign(tmp_path, _floor_monkeypatch):
    """A load without the store lock may replace a service's job list while that service
    saves the list it held: the save still signs none of the jobs it wrote unchecked."""
    import copy

    from kiro_crew.cron_service.service import store_sync

    job_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].append(_planted())
    _write_store(tmp_path, data)
    _mark_pending(tmp_path, job_id)
    svc = CronService(base_dir=tmp_path)  # cannot check: the planted grant is kept as loaded
    real = store_sync.encode_store

    def encode_then_replace(*args, **kwargs):
        document = real(*args, **kwargs)
        svc._jobs = [copy.copy(job) for job in svc._jobs]  # objects no unchecked load made
        return document

    _floor_monkeypatch.setattr(store_sync, "encode_store", encode_then_replace)
    svc.add_job(name="other", message="hi", every_secs=3600)
    _floor_monkeypatch.setattr(store_sync, "encode_store", real)
    saved = _store(tmp_path)
    planted = next(r for r in saved["jobs"] if r["id"] == "planted1")
    assert planted["approval_mode"] == "auto"
    macs, _pending = auto_vouch._read_record(tmp_path)
    assert (
        auto_vouch._mac(auto_vouch._mac_key(), planted, auto_vouch._context_of(saved)) not in macs
    )


def test_a_held_run_record_save_signs_no_copy_of_an_unchecked_job(tmp_path, _floor_monkeypatch):
    """The held-run-record save writes copies of the jobs it lands records on. A copy of a
    job loaded while the record could not be checked is not signed either, even when a
    lock-free load replaced the list (and its old jobs are gone) before the save."""
    import copy
    import gc

    job_id = _owner_auto_job(tmp_path)
    data = _store(tmp_path)
    data["jobs"].insert(0, _planted())  # listed first: the copy loop keeps no hold on it
    _write_store(tmp_path, data)
    _mark_pending(tmp_path, job_id)
    svc = CronService(base_dir=tmp_path)  # cannot check: the planted grant is kept as loaded
    for held_id in ("planted1", job_id):
        record = copy.copy(_job(svc, held_id))
        record.last_status = "ok"
        svc._held_run_records[held_id] = record  # a run's record no merge could save
    real = svc._save

    def replace_then_save(jobs=None):
        svc._jobs = [copy.copy(job) for job in svc._jobs]  # objects no unchecked load made
        gc.collect()
        real(jobs)

    _floor_monkeypatch.setattr(svc, "_save", replace_then_save)
    with svc._file_lock():
        svc._save_held_run_records_locked()
    saved = _store(tmp_path)
    planted = next(r for r in saved["jobs"] if r["id"] == "planted1")
    assert planted["approval_mode"] == "auto"
    assert planted["last_status"] == "ok"  # the held record landed in this save
    macs, _pending = auto_vouch._read_record(tmp_path)
    assert (
        auto_vouch._mac(auto_vouch._mac_key(), planted, auto_vouch._context_of(saved)) not in macs
    )


def test_a_load_inside_a_raw_writers_save_does_not_let_it_sign(tmp_path):
    """A load that can check the record, between a raw-record writer's check and its
    save, must not let that save sign the grants the writer could not check."""
    job_id = _owner_auto_job(tmp_path)
    raw = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    raw_mac = auto_vouch._mac(auto_vouch._mac_key(), raw, auto_vouch._context_of(_store(tmp_path)))
    auto_vouch._write_vouched(tmp_path, {raw_mac}, {raw_mac})  # an interrupted save
    data = _store(tmp_path)
    planted = dict(raw, id="planted", name="planted")
    data["jobs"].append(planted)
    unchecked: set[str] = set()
    assert auto_vouch.strip_unvouched_records(tmp_path, data, unchecked) == []
    assert unchecked == {job_id, "planted"}
    auto_vouch._write_vouched(tmp_path, {raw_mac})  # that save finished meanwhile
    CronService(base_dir=tmp_path)  # a load that takes no store lock checks the record
    path = tmp_path / _CRONS_FILE
    auto_vouch.publish_store(tmp_path, path, json.dumps(data), unchecked=unchecked)
    macs, _pending = auto_vouch._read_record(tmp_path)
    assert auto_vouch._mac(auto_vouch._mac_key(), planted, auto_vouch._context_of(data)) not in macs
    assert raw_mac in macs  # the grant the record already vouched stays signed


def test_a_load_during_another_save_waits_for_its_pending_mark(tmp_path, _floor_monkeypatch):
    """A lock-free load that reads the store mid-save does not withhold auto."""
    _floor_monkeypatch.setattr(auto_vouch, "_PENDING_WAIT_SECS", FALLBACK_TIMEOUT_SECS)
    job_id = _owner_auto_job(tmp_path)
    raw = next(r for r in _store(tmp_path)["jobs"] if r["id"] == job_id)
    raw_mac = auto_vouch._mac(auto_vouch._mac_key(), raw, auto_vouch._context_of(_store(tmp_path)))
    auto_vouch._write_vouched(tmp_path, {raw_mac, "f" * 64}, {raw_mac})  # mid-save
    real_read = auto_vouch._read_record
    reads: list[int] = []

    def read_then_finish(store_dir):
        reads.append(1)
        if len(reads) == 2:  # the other save rolls back while this load waits
            auto_vouch._write_vouched(tmp_path, {raw_mac})
        return real_read(store_dir)

    _floor_monkeypatch.setattr(auto_vouch, "_read_record", read_then_finish)
    svc = CronService(base_dir=tmp_path)
    assert len(reads) >= 2
    assert not auto_vouch.auto_withheld()
    assert _job(svc, job_id).approval_mode == "auto"


def test_lowering_the_store_version_drops_an_unzoned_auto_job(tmp_path):
    """Store metadata that moves when an unzoned job fires is part of what is signed."""
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="daily", message="hi", cron_expr="0 9 * * *", approval_mode="auto")
    data = _store(tmp_path)
    assert not data["jobs"][0].get("timezone")
    data["version"] = 2  # an older store: its unzoned jobs are pinned to UTC on load
    _write_store(tmp_path, data)
    assert _job(CronService(base_dir=tmp_path), job.id).approval_mode == ""


def test_raising_the_version_of_a_deferred_store_drops_an_unzoned_auto_job(
    tmp_path, _floor_monkeypatch
):
    """While the upgrade waits for a readable config, the load must not sign the
    current-version form of an unzoned job: raising the version would keep its grant."""
    from kiro_crew.cron_service import zone_default_migration

    job_id = _older_store_with_unzoned_auto_job(tmp_path)

    def unreadable() -> str:
        raise zone_default_migration.ConfigZoneUnknown("config.json did not parse")

    _floor_monkeypatch.setattr(zone_default_migration, "configured_default_zone", unreadable)
    CronService(base_dir=tmp_path)  # deferred upgrade: held on UTC in memory only
    _floor_monkeypatch.setattr(zone_default_migration, "configured_default_zone", lambda: "")
    data = _store(tmp_path)
    data["version"] = 3  # an empty zone now reads as this computer's zone
    _write_store(tmp_path, data)
    assert _job(CronService(base_dir=tmp_path), job_id).approval_mode == ""


def test_the_store_directory_is_synced_before_replaced_macs_are_dropped(
    tmp_path, _floor_monkeypatch
):
    """A crash after the prune must not lose the store rename the prune relied on."""
    job_id = _owner_auto_job(tmp_path)
    svc = CronService(base_dir=tmp_path)
    events: list[str] = []
    real_write = auto_vouch._write_vouched

    def recording_write(store_dir, macs, pending=()):
        events.append("record")
        real_write(store_dir, macs, pending)

    _floor_monkeypatch.setattr(auto_vouch, "_write_vouched", recording_write)
    _floor_monkeypatch.setattr(
        "kiro_crew.atomic_write.fsync_dir",
        lambda path, **kw: events.append(Path(path).name),
    )
    svc.update_job(job_id, message="edited")  # replaces the job's MAC
    prune = len(events) - 1 - events[::-1].index("record")
    assert "cron-store" in events[:prune]


def test_an_older_stores_unzoned_interval_auto_job_keeps_auto_after_an_in_sandbox_save(
    tmp_path, monkeypatch
):
    """A settled load still vouches the current-version form of a job no upgrade pins."""
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job(name="owner", message="hi", every_secs=3600, approval_mode="auto")
    data = _store(tmp_path)
    data["version"] = 2
    assert not data["jobs"][0].get("timezone")
    _write_store(tmp_path, data)
    shutil.rmtree(auto_vouch.vouch_dir(tmp_path))  # a data home from before vouching
    assert _job(CronService(base_dir=tmp_path), job.id).approval_mode == "auto"  # host load
    _in_sandbox_add(tmp_path, monkeypatch)  # before any host save: writes version 3
    assert _store(tmp_path)["version"] == 3
    assert _job(CronService(base_dir=tmp_path), job.id).approval_mode == "auto"


def test_a_grant_saved_while_the_record_is_unreadable_waits_for_a_check(
    tmp_path, _floor_monkeypatch
):
    """A load that held no grant, then a save that turns one on while the record cannot
    be read: that save signs nothing, so the grant waits for a load that checks the
    record, as it would after a restart."""
    from kiro_crew.cron_service.fields import effective_job_approval_mode

    _needs_chmod()
    job_id = _owner_auto_job(tmp_path)
    CronService(base_dir=tmp_path).update_job(job_id, approval_mode="")  # an ask-only list
    _restart(_floor_monkeypatch)
    vouch = auto_vouch.vouch_dir(tmp_path) / "auto.json"
    vouch.chmod(0)
    try:
        svc = CronService(base_dir=tmp_path)  # cannot check, but holds no grant
        assert not auto_vouch.auto_withheld()
        svc.update_job(job_id, approval_mode="auto")  # saved unsigned
        assert _job(svc, job_id).approval_mode == "auto"
        assert auto_vouch.auto_withheld()
        assert effective_job_approval_mode("auto") == ""
    finally:
        vouch.chmod(0o600)
    svc._sync()  # readable again: the reload checks every record
    assert _job(svc, job_id).approval_mode == ""  # never signed, so turned off
    assert not auto_vouch.auto_withheld()


def test_a_second_save_before_the_recheck_keeps_the_reload_owed(tmp_path):
    """The save that drops a stale pending mark owes a reload; another save in the same
    store transaction (one scheduler tick), one that changes no record, must not cancel
    it."""
    job_id = _owner_auto_job(tmp_path)
    _mark_pending(tmp_path, job_id)
    gateway = CronService(base_dir=tmp_path)
    assert auto_vouch.auto_withheld()
    gateway._save()  # drops the mark
    gateway._save()  # the tick's next save, with no sync between
    gateway._sync()
    assert not auto_vouch.auto_withheld()
