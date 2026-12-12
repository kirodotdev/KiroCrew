"""The scripts that script crons run ride a snapshot.

A `~/.kiro/crew/crons/<name>.py:fn` job is restored with crons.json; without its file the
job fails with "Script file not found" on the new host.
"""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest
from test_snapshot import _setup_fake_kirocrew, unpinnable_argv

from conftest import requires_symlinks
from kiro_crew import snapshot as snap

SCRIPT = "def run(ctx):\n    return 'ok'\n"


@pytest.fixture(autouse=True)
def _no_gateway(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """No gateway runs unless a test says so: a restore that changes crons/ needs it stopped."""
    _floor_monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Path:
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    return home


def _snapshot_of_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    src = _home(tmp_path, monkeypatch, "source")
    (src / "crons" / "__pycache__").mkdir(parents=True)
    (src / "crons" / "digest.py").write_text(SCRIPT, encoding="utf-8")
    (src / "crons" / "__pycache__" / "digest.cpython-312.pyc").write_bytes(b"\x00bytecode")
    out = tmp_path / "out"
    assert snap.snapshot_main([str(out), *unpinnable_argv()]) == 0
    return next(out.glob("kirocrew-snapshot-*.tar.gz"))


def _restore(bundle: Path, mode: str) -> int:
    return snap.restore_main(
        [str(bundle), "--mode", mode, "--force", "--components", "cron-scripts"] + unpinnable_argv()
    )


def test_a_default_snapshot_carries_the_scripts_but_not_their_bytecode(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    with tarfile.open(bundle) as tf:
        names = [m.name for m in tf.getmembers()]
    assert any(n.endswith("/crons/digest.py") for n in names), names
    assert not any("__pycache__" in n for n in names), names


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_restore_puts_the_scripts_back_on_a_fresh_host(tmp_path, monkeypatch, mode):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "fresh")

    assert _restore(bundle, mode) == 0

    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT


def test_merge_keeps_a_script_this_host_already_has(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "lived-in")
    (dst / "crons").mkdir()
    (dst / "crons" / "digest.py").write_text("# mine\n", encoding="utf-8")

    assert _restore(bundle, "merge") == 0

    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == "# mine\n"


def test_a_restored_script_job_finds_its_file(tmp_path, monkeypatch):
    from kiro_crew.cron_script import resolve_script_path

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "moved")

    assert _restore(bundle, "replace") == 0

    file_path, func = resolve_script_path("~/.kiro/crew/crons/digest.py:run")
    assert Path(file_path) == (dst / "crons" / "digest.py") and func == "run"


def _live_store(home: Path) -> Path:
    """The live cron store's file, made ready to write."""
    store = home / "cron-store" / "crons.json"
    store.parent.mkdir(parents=True, exist_ok=True)
    return store


def _jobs(home: Path) -> dict[str, bool]:
    """Each job's name and whether it is enabled, read from the store a restart loads."""
    from kiro_crew.cron import CronService

    return {j.name: j.enabled for j in CronService(base_dir=home).list_jobs(include_disabled=True)}


def _host_with_script_jobs(tmp_path, monkeypatch, *, live_digest: str | None) -> Path:
    """A host with two enabled script jobs: one runs digest.py, one runs other.py."""
    from kiro_crew.cron import CronService

    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    if live_digest is not None:
        (dst / "crons" / "digest.py").write_text(live_digest, encoding="utf-8")
    (dst / "crons" / "other.py").write_text(SCRIPT, encoding="utf-8")
    svc = CronService(base_dir=dst)
    svc.add_job("digest", "", every_secs=600, script="~/.kiro/crew/crons/digest.py:run")
    svc.add_job("other", "", every_secs=600, script="~/.kiro/crew/crons/other.py:run")
    assert _jobs(dst) == {"digest": True, "other": True}
    return dst


@pytest.mark.parametrize(
    "mode, live_digest",
    [
        ("replace", "def run(ctx):\n    return 'old'\n"),  # replaced with the bundle's
        ("merge", None),  # supplied where this host had none
    ],
)
def test_a_live_job_whose_script_the_restore_installs_is_paused(
    tmp_path, monkeypatch, capsys, mode, live_digest
):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=live_digest)
    capsys.readouterr()

    assert _restore(bundle, mode) == 0

    assert _jobs(dst)["digest"] is False
    out = capsys.readouterr().out
    assert "PAUSED" in out and "digest" in out, out


def test_a_live_job_whose_script_the_restore_leaves_alone_stays_enabled(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# mine\n")

    assert _restore(bundle, "merge") == 0

    # Merge keeps this host's digest.py, and the bundle carries no other.py.
    assert _jobs(dst) == {"digest": True, "other": True}


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("live_only_helper", [False, True])
def test_an_identical_script_is_paused_only_when_a_live_helper_is_removed(
    tmp_path, monkeypatch, capsys, mode, live_only_helper
):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    (dst / "crons" / "digest.py").write_text(SCRIPT, encoding="utf-8")
    helper = dst / "crons" / "helper" / "__init__.py"
    if live_only_helper:
        helper.parent.mkdir()
        helper.write_text("X = 'live'\n", encoding="utf-8")
    CronService(base_dir=dst).add_job(
        "digest", "", every_secs=600, script="~/.kiro/crew/crons/digest.py:run"
    )
    assert _jobs(dst) == {"digest": True}
    capsys.readouterr()

    assert _restore(bundle, mode) == 0

    paused = live_only_helper and mode == "replace"
    assert _jobs(dst) == {"digest": not paused}
    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT
    assert helper.exists() == (live_only_helper and mode == "merge")
    out = capsys.readouterr().out
    if paused:
        assert "PAUSED" in out and "digest" in out, out
    else:
        assert "PAUSED" not in out, out


def test_a_restore_that_fails_after_pausing_still_names_the_paused_jobs(
    tmp_path, monkeypatch, capsys
):
    """A later check that fails must not leave jobs paused without saying so."""
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# old\n")
    real_replace = snap._do_replace

    def replace_then_break_memory(snap_dir, mc, *a, **k):
        real_replace(snap_dir, mc, *a, **k)
        (mc / "memory.db").write_bytes(b"not a database" * 100)  # the next check fails

    monkeypatch.setattr(snap, "_do_replace", replace_then_break_memory)
    capsys.readouterr()

    rc = snap.restore_main(
        [str(bundle), "--mode", "replace", "--force", "--components", "cron-scripts,memory"]
        + unpinnable_argv()
    )

    assert rc != 0
    assert _jobs(dst)["digest"] is False
    out = capsys.readouterr().out
    assert "integrity check failed" in out, out
    assert "PAUSED" in out and "digest" in out and "Schedules page" in out, out


def test_an_unreadable_cron_store_the_restore_keeps_refuses_it_before_any_script(
    tmp_path, monkeypatch, capsys
):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "broken-store")
    _live_store(dst).write_text("{not json", encoding="utf-8")
    capsys.readouterr()

    assert _restore(bundle, "replace") != 0  # cron-scripts only: the live store stays

    assert not (dst / "crons" / "digest.py").exists()
    out = capsys.readouterr().out
    assert "No file was restored" in out, out
    # A reason in a sentence, never a placeholder listed as if it were a job.
    assert "the cron store could not be read, so the jobs" in out, out
    assert "     (the cron store could not be read)" not in out, out
    assert "changed crons/" not in out, out


def test_a_replace_of_an_unreadable_cron_store_restores_the_bundles(tmp_path, monkeypatch):
    """Nothing of the live store survives a replace, so it has no jobs left to pause."""
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "broken-store")
    _live_store(dst).write_text("{not json", encoding="utf-8")

    rc = snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()])

    assert rc == 0
    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT
    # The bundle's store, from _setup_fake_kirocrew (read raw: its stub job has no schedule).
    restored = json.loads(_live_store(dst).read_text(encoding="utf-8"))
    assert [j["name"] for j in restored["jobs"]] == ["test-job"]


def test_a_replace_of_the_cron_store_reports_no_live_job_as_paused(tmp_path, monkeypatch, capsys):
    """The live jobs are discarded with the live store, so none is named as paused."""
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# old\n")
    capsys.readouterr()

    rc = snap.restore_main([str(bundle), "--mode", "replace", "--force", *unpinnable_argv()])

    assert rc == 0
    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT
    restored = json.loads(_live_store(dst).read_text(encoding="utf-8"))
    assert [j["name"] for j in restored["jobs"]] == ["test-job"]
    out = capsys.readouterr().out
    assert "PAUSED: these cron jobs run" not in out, out


def test_a_merge_that_fails_partway_leaves_the_jobs_paused_and_named(tmp_path, monkeypatch, capsys):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)
    real_merge = snap._do_merge

    def merge_then_fail(snap_dir, mc, *a, **k):
        real_merge(snap_dir, mc, *a, **k)  # the script is installed...
        raise OSError(28, "No space left on device")  # ...then a later copy fails

    monkeypatch.setattr(snap, "_do_merge", merge_then_fail)
    capsys.readouterr()

    assert _restore(bundle, "merge") != 0

    assert (dst / "crons" / "digest.py").is_file()
    assert _jobs(dst)["digest"] is False
    out = capsys.readouterr().out
    assert "PAUSED" in out and "digest" in out, out


def test_an_unexpected_install_error_still_names_the_paused_jobs(tmp_path, monkeypatch, capsys):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)

    def merge_then_crash(*_a, before_install, **_k):
        before_install()  # the pause runs, then the first write crashes
        raise RuntimeError("unexpected")

    monkeypatch.setattr(snap, "_do_merge", merge_then_crash)
    capsys.readouterr()

    with pytest.raises(RuntimeError):
        _restore(bundle, "merge")

    assert _jobs(dst)["digest"] is False
    out = capsys.readouterr().out
    assert "PAUSED" in out and "digest" in out, out


def test_a_refusal_before_the_first_write_leaves_the_jobs_running(tmp_path, monkeypatch, capsys):
    """Nothing was installed, so nothing may be paused or reported as paused."""
    from kiro_crew import pinned_fs

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)

    def refuse(**_k):
        raise pinned_fs.PinnedPathRefusal("this platform cannot pin the merge")

    monkeypatch.setattr(snap, "_staging_is_pinned", refuse)
    capsys.readouterr()

    rc = snap.restore_main(
        [str(bundle), "--mode", "merge", "--force", "--components", "cron-scripts"]
    )

    assert rc != 0
    assert not (dst / "crons" / "digest.py").exists()
    assert _jobs(dst) == {"digest": True, "other": True}
    out = capsys.readouterr().out
    assert "cannot pin the merge" in out and "PAUSED" not in out, out


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(
    "spec_kind",
    ["absolute", "relative", "data-home", "command", "command-cd", "unrelated-command"],
)
def test_executable_jobs_are_paused_only_when_a_script_changes(
    tmp_path, monkeypatch, capsys, mode, changed, spec_kind
):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    if not changed:
        (dst / "crons" / "digest.py").write_text(SCRIPT, encoding="utf-8")
    specs = {
        "absolute": {"script": f"{dst / 'crons' / 'digest.py'}:run"},
        "relative": {"script": ".kiro/crew/crons/digest.py:run"},
        "data-home": {"script": "~/.kiro/crew/crons/digest.py:run"},
        "command": {"command": "python3 ~/.kiro/crew/crons/digest.py"},
        "command-cd": {"command": "cd ~/.kiro/crew/crons && python3 digest.py"},
        "unrelated-command": {"command": "python3 /opt/x.py"},
    }
    svc = CronService(base_dir=dst)
    svc.add_job("executable", "", every_secs=600, **specs[spec_kind])
    app_script = dst / "apps" / "x" / "digest.py"  # in the app's own folder
    app_script.parent.mkdir(parents=True)
    app_script.write_text(SCRIPT, encoding="utf-8")
    svc.add_job("app-script", "", every_secs=600, script=f"{app_script}:run", created_by="app:x")
    assert _jobs(dst) == {"executable": True, "app-script": True}
    capsys.readouterr()

    assert _restore(bundle, mode) == 0

    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT
    assert _jobs(dst) == {"executable": not changed, "app-script": True}
    out = capsys.readouterr().out
    if changed:
        assert "PAUSED" in out and "executable" in out, out
    else:
        assert "PAUSED" not in out, out


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize(
    "spec", ["{crons}/digest.py:run", "~/.kiro/crew/crons/digest.py:run", "digest.py:run"]
)
def test_an_app_job_running_a_script_under_crons_is_paused(tmp_path, monkeypatch, mode, spec):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    svc = CronService(base_dir=dst)
    svc.add_job(
        "app-in-crons",
        "",
        every_secs=600,
        script=spec.format(crons=dst / "crons"),
        created_by="app:x",
    )

    assert _restore(bundle, mode) == 0

    assert _jobs(dst) == {"app-in-crons": False}


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize(
    "link",
    [
        pytest.param("crons-to-bundle", marks=requires_symlinks),
        pytest.param("bundle-to-crons", marks=requires_symlinks),
        "no-function",
    ],
)
def test_an_app_job_whose_script_path_reaches_crons_is_paused(tmp_path, monkeypatch, mode, link):
    from kiro_crew.cron import CronService

    if link == "crons-to-bundle" and mode == "replace":
        pytest.skip("replace refuses a link under crons/ before it writes anything")
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    app = dst / "apps" / "x"
    app.mkdir(parents=True)
    (app / "job.py").write_text(SCRIPT, encoding="utf-8")
    (dst / "crons" / "job.py").write_text(SCRIPT, encoding="utf-8")
    if link == "crons-to-bundle":
        (dst / "crons" / "link.py").symlink_to(app / "job.py")
        spec = f"{dst / 'crons' / 'link.py'}:run"
    elif link == "bundle-to-crons":
        (app / "link.py").symlink_to(dst / "crons" / "job.py")
        spec = f"{app / 'link.py'}:run"
    else:
        spec = str(app / "job.py")
    CronService(base_dir=dst).add_job(
        "app-job", "", every_secs=600, script=spec, created_by="app:x"
    )

    assert _restore(bundle, mode) == 0

    assert _jobs(dst) == {"app-job": False}


@requires_symlinks
@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_an_app_job_whose_link_cannot_be_read_is_paused(tmp_path, monkeypatch, mode):
    import os

    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    (dst / "crons" / "job.py").write_text(SCRIPT, encoding="utf-8")
    app = dst / "apps" / "x"
    app.mkdir(parents=True)
    (app / "link.py").symlink_to(dst / "crons" / "job.py")
    real_realpath = os.path.realpath

    def realpath(path, *, strict=False):
        # A link the restore may not read: a non-strict resolve hides the error.
        if str(path).endswith("link.py"):
            if strict:
                raise PermissionError(13, "Permission denied", str(path))
            return os.fspath(path)
        return real_realpath(path, strict=strict)

    monkeypatch.setattr(os.path, "realpath", realpath)
    spec = f"{app / 'link.py'}:run"
    CronService(base_dir=dst).add_job(
        "app-job", "", every_secs=600, script=spec, created_by="app:x"
    )

    assert _restore(bundle, mode) == 0

    assert _jobs(dst) == {"app-job": False}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_an_app_job_is_exempt_only_for_a_script_in_its_own_app_folder(tmp_path, monkeypatch, mode):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    outside = tmp_path / "elsewhere" / "job.py"  # neither crons/ nor the app's folder
    for path in (dst / "apps" / "x" / "job.py", dst / "apps" / "y" / "job.py", outside):
        path.parent.mkdir(parents=True)
        path.write_text(SCRIPT, encoding="utf-8")
    svc = CronService(base_dir=dst)
    for name, script in (
        ("own", dst / "apps" / "x" / "job.py"),
        ("other-app", dst / "apps" / "y" / "job.py"),
        ("outside", outside),
    ):
        svc.add_job(name, "", every_secs=600, script=f"{script}:run", created_by="app:x")

    assert _restore(bundle, mode) == 0

    assert _jobs(dst) == {"own": True, "other-app": False, "outside": False}


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("force", [False, True])
def test_a_restore_that_changes_crons_is_refused_while_the_gateway_runs(
    tmp_path, monkeypatch, capsys, mode, force
):
    """A run the gateway already claimed would still start the new script after its delay."""
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "1")
    capsys.readouterr()

    argv = [str(bundle), "--mode", mode, "--components", "cron-scripts", *unpinnable_argv()]
    assert snap.restore_main(argv + (["--force"] if force else [])) != 0

    assert not (dst / "crons" / "digest.py").exists()
    assert _jobs(dst) == {"digest": True, "other": True}
    assert "kirocrew stop" in capsys.readouterr().out


def test_a_gateway_that_serves_no_port_still_refuses_a_crons_restore(tmp_path, monkeypatch, capsys):
    """A Slack-only gateway answers no port probe, but it holds the home's instance lock."""
    from kiro_crew.gateway_lock import GatewayLock

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)
    capsys.readouterr()

    with GatewayLock(dst):
        assert _restore(bundle, "merge") != 0

    assert not (dst / "crons" / "digest.py").exists()
    assert _jobs(dst) == {"digest": True, "other": True}
    assert "kirocrew stop" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_no_gateway_can_start_while_a_crons_restore_installs(tmp_path, monkeypatch, mode):
    """The check and the install are one hold: a gateway started in between is refused."""
    from kiro_crew.gateway_lock import GatewayLock, GatewayLockError

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)
    real_pause = snap._pause_jobs_on_restored_scripts
    started: list[bool] = []

    def gateway_starts_then_pause(mc, held):
        try:
            GatewayLock(mc).acquire().release()
            started.append(True)
        except GatewayLockError:
            started.append(False)
        real_pause(mc, held)

    monkeypatch.setattr(snap, "_pause_jobs_on_restored_scripts", gateway_starts_then_pause)

    assert _restore(bundle, mode) == 0

    assert started == [False]
    GatewayLock(dst).acquire().release()  # released once the restore returns


def test_an_unreadable_live_script_refuses_the_restore_by_name(tmp_path, monkeypatch, capsys):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# old\n")
    live = dst / "crons" / "digest.py"
    real_read_bytes = Path.read_bytes

    def read_bytes(self):
        if self == live:
            raise PermissionError(13, "Permission denied", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    capsys.readouterr()

    assert _restore(bundle, "replace") == 1

    assert live.read_text(encoding="utf-8") == "# old\n"
    assert _jobs(dst) == {"digest": True, "other": True}
    out = capsys.readouterr().out
    assert "Could not read" in out and "digest.py" in out and "Permission denied" in out, out


@pytest.mark.parametrize(
    "crons",
    [
        "absent",
        pytest.param("broken-link", marks=requires_symlinks),
        pytest.param("looping-link", marks=requires_symlinks),
    ],
)
def test_an_app_job_is_exempt_only_when_crons_is_absent_or_resolvable(tmp_path, monkeypatch, crons):
    from types import SimpleNamespace

    from kiro_crew.snapshot_cron_scripts import _runs_its_own_app_script

    home = _home(tmp_path, monkeypatch, "host")
    script = home / "apps" / "x" / "job.py"
    script.parent.mkdir(parents=True)
    script.write_text(SCRIPT, encoding="utf-8")
    link = home / "crons"
    if crons == "broken-link":
        link.symlink_to(tmp_path / "missing", target_is_directory=True)
    elif crons == "looping-link":
        link.symlink_to(link, target_is_directory=True)
    job = SimpleNamespace(command="", script=f"{script}:run", created_by="app:x")

    assert _runs_its_own_app_script(job, home) is (crons == "absent")


def test_a_relative_app_script_is_paused_and_the_docs_say_so(tmp_path, monkeypatch):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    (dst / "apps" / "x").mkdir(parents=True)
    (dst / "apps" / "x" / "job.py").write_text(SCRIPT, encoding="utf-8")
    CronService(base_dir=dst).add_job(
        "app-job", "", every_secs=600, script="job.py:run", created_by="app:x"
    )

    assert _restore(bundle, "merge") == 0

    assert _jobs(dst) == {"app-job": False}
    docs = Path(snap.__file__).parent / "docs" / "snapshot-and-restore.md"
    assert "one named by a relative path is paused too" in docs.read_text(encoding="utf-8")


def test_a_rolled_back_replace_names_no_job_the_rollback_switched_back_on(
    tmp_path, monkeypatch, capsys
):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# old\n")

    def pause_then_roll_back(_snap, mc, *_a, before_install, **_k):
        before_install()  # pauses digest and other
        svc = CronService(base_dir=mc)
        for job in svc.list_jobs(include_disabled=True):
            if job.name == "digest":
                svc.enable_job(job.id, enabled=True)  # the rollback put this one back
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(snap, "_do_replace", pause_then_roll_back)
    capsys.readouterr()

    assert _restore(bundle, "replace") != 0

    assert _jobs(dst) == {"digest": True, "other": False}
    out = capsys.readouterr().out
    paused = out.split("PAUSED:", 1)[1].split("Check each script", 1)[0]
    assert "other" in paused and "digest" not in paused, out


def test_a_store_that_cannot_migrate_refuses_the_restore_cleanly(tmp_path, monkeypatch, capsys):
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.store_location import CronStoreMigrationError

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)

    def cannot_migrate(self, *_a, **_k):
        raise CronStoreMigrationError("the old cron store could not be moved")

    monkeypatch.setattr(CronService, "enable_job", cannot_migrate)
    capsys.readouterr()

    assert _restore(bundle, "merge") == 1

    assert not (dst / "crons" / "digest.py").exists()
    out = capsys.readouterr().out
    assert "No file was restored" in out and "digest" in out, out
    assert "stopped before writing anything" in out and "changed crons/" not in out, out


def test_a_pause_that_fails_partway_switches_the_paused_jobs_back_on(tmp_path, monkeypatch, capsys):
    """The restore refuses with nothing written, so no job it paused may stay off."""
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=None)
    real_enable = CronService.enable_job
    pauses: list[str] = []

    def second_pause_fails(self, job_id, enabled=True):
        if not enabled:
            pauses.append(job_id)
            if len(pauses) == 2:
                return False
        return real_enable(self, job_id, enabled=enabled)

    monkeypatch.setattr(CronService, "enable_job", second_pause_fails)
    capsys.readouterr()

    assert _restore(bundle, "merge") == 1

    assert len(pauses) == 2
    assert not (dst / "crons" / "digest.py").exists()
    assert _jobs(dst) == {"digest": True, "other": True}
    out = capsys.readouterr().out
    assert "crons/ and cron jobs are unchanged" in out and "PAUSED:" not in out, out


def test_an_unreadable_file_with_no_name_is_named_by_its_component(tmp_path, monkeypatch, capsys):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    _host_with_script_jobs(tmp_path, monkeypatch, live_digest="# old\n")

    def unreadable(*_a, **_k):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(snap, "_restore_changes_cron_scripts", unreadable)
    capsys.readouterr()

    assert _restore(bundle, "replace") == 1

    out = capsys.readouterr().out
    assert "None" not in out and "cron-scripts component" in out, out


@requires_symlinks
def test_an_app_folder_linked_into_crons_is_not_exempt(tmp_path, monkeypatch):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    (dst / "crons" / "digest.py").write_text("# old\n", encoding="utf-8")
    (dst / "apps").mkdir()
    (dst / "apps" / "x").symlink_to(dst / "crons", target_is_directory=True)
    spec = f"{dst / 'apps' / 'x' / 'digest.py'}:run"
    CronService(base_dir=dst).add_job(
        "app-job", "", every_secs=600, script=spec, created_by="app:x"
    )

    assert _restore(bundle, "replace") == 0

    assert (dst / "crons" / "digest.py").read_text(encoding="utf-8") == SCRIPT
    assert _jobs(dst) == {"app-job": False}


@pytest.mark.parametrize("named", [True, False])
def test_a_replace_with_identical_scripts_leaves_crons_in_place(tmp_path, monkeypatch, named):
    """Swapping an unchanged crons/ would remove the live scripts for a moment."""
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=SCRIPT)
    (dst / "crons" / "other.py").unlink()  # the live crons/ now equals the bundle's
    live = dst / "crons" / "digest.py"
    before = live.stat().st_ino
    argv = [str(bundle), "--mode", "replace", "--force", *unpinnable_argv()]

    assert snap.restore_main(argv + (["--components", "cron-scripts"] if named else [])) == 0

    assert live.stat().st_ino == before
    assert live.read_text(encoding="utf-8") == SCRIPT


def test_a_forced_restore_that_leaves_crons_alone_runs_beside_the_gateway(tmp_path, monkeypatch):
    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _host_with_script_jobs(tmp_path, monkeypatch, live_digest=SCRIPT)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "1")

    assert _restore(bundle, "merge") == 0

    assert _jobs(dst) == {"digest": True, "other": True}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_an_app_job_whose_bundle_script_is_gone_is_paused(tmp_path, monkeypatch, mode):
    from kiro_crew.cron import CronService

    bundle = _snapshot_of_source(tmp_path, monkeypatch)
    dst = _home(tmp_path, monkeypatch, "host")
    (dst / "crons").mkdir()
    (dst / "apps" / "x").mkdir(parents=True)
    spec = f"{dst / 'apps' / 'x' / 'gone.py'}:run"
    CronService(base_dir=dst).add_job(
        "app-job", "", every_secs=600, script=spec, created_by="app:x"
    )

    assert _restore(bundle, mode) == 0

    assert _jobs(dst) == {"app-job": False}
