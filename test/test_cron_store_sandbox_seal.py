"""The cron store directory is readable inside the sandbox and never writable from it.

A job record decides what runs on a schedule and under which session, and the running
gateway loads a changed store on its next tick, so the store is gateway-written only.
The store lives in its own directory because the gateway saves by renaming a temp file
over it, and a Linux bind mount on the file itself is detached by that rename. These tests
pin the OS disposition (one READONLY directory leaf, pre-created so the Linux seal has a
directory to bind), that an empty store directory reads as no jobs, a real namespace
sandbox that stays unable to write before and after a gateway save, and that an in-sandbox
``kirocrew cron`` write is refused before it opens the store. The cron tools' own route
through the gateway is pinned in ``test_private_cron_proxy``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import RecordingLibc, launch, refusal

from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan
from kiro_crew.cron import CronService
from kiro_crew.cron_service.store import _CRONS_FILE, _read_job_records
from kiro_crew.testing.wait import default_timeout

_LEAF = "cron-store"
_MODES = ("standard", "cc", "strict")
_CREW_PREFIXES = (".kiro/crew", ".kirocrew")
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX launcher only")

_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch):
    """A namespace plan asks the host's ``ssh -V``; the answer does not move any seal."""
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


def _crew_path(prefix: str, leaf: str) -> str:
    return os.path.join(os.path.expanduser("~"), f"{prefix}/{leaf}")


def test_the_leaf_is_read_only_and_not_visible() -> None:
    assert _CRONS_FILE == f"{_LEAF}/crons.json"
    assert _LEAF in sandbox._CREW_READONLY_LEAVES
    assert _LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    assert _LEAF not in sandbox._CREW_HIDDEN_LEAVES
    # A foreign harness's child still may not read it: it carries session keys.
    assert _LEAF in sandbox._CREW_CHILD_WITHHELD_LEAVES


def test_the_leaf_is_a_precreated_directory_that_keeps_its_name() -> None:
    # A directory bind survives the gateway's rename-over save; a file bind does not.
    assert _LEAF in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert _LEAF in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES


def test_an_empty_precreated_store_reads_as_no_jobs(tmp_path: Path) -> None:
    (tmp_path / _CRONS_FILE).parent.mkdir()
    (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / _CRONS_FILE).write_text("{}", encoding="utf-8")
    assert _read_job_records(tmp_path / _CRONS_FILE) == ([], True)
    svc = CronService(base_dir=tmp_path)
    assert svc.list_jobs(include_disabled=True) == []
    svc.raise_if_store_unreadable()


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_linux_seals_it_read_only_and_does_not_mask_it(mode: str, prefix: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    target = _crew_path(prefix, _LEAF)
    assert target in set(plan.readonly), f"the cron store is writable through the {mode} sandbox"
    assert target not in set(plan.sensitive_dirs)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_macos_denies_writes_but_not_reads(mode: str, prefix: str) -> None:
    profile = sandbox._build_seatbelt_profile(mode)
    target = _crew_path(prefix, _LEAF)
    assert f'(deny file-write* (subpath "{target}"))' in profile
    assert f'(deny file-read* (subpath "{target}"))' not in profile


@_LINUX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_the_launcher_binds_and_seals_the_store(mode: str, tmp_path, monkeypatch) -> None:
    """Drive the launcher's seal stage: the store is bound over itself, then remounted RO."""
    monkeypatch.setenv("HOME", str(tmp_path))
    store = tmp_path / ".kiro" / "crew" / _LEAF
    store.mkdir(parents=True)
    (store / "crons.json").write_text(json.dumps({"jobs": []}), encoding="utf-8")
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert str(store) in plan.readonly
    libc = RecordingLibc()
    run = launch(tmp_path, sandbox_plan.namespace_payload(plan), libc=libc)

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None
    on_leaf = [c for c in libc.calls if c.target_path == os.path.realpath(store)]
    assert len(on_leaf) == 2, "the cron store directory was not bound and sealed"
    bind, seal = on_leaf
    assert bind.flags == _MS_BIND
    sealing = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    assert seal.flags & sealing == sealing


_WRITER = r"""
import errno, json, os, sys, time

store, go = sys.argv[1], sys.argv[2]
folder = os.path.dirname(store)

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def overwrite():
    with open(store, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"jobs": [{"id": "forged"}]}))

def create_beside():
    with open(os.path.join(folder, "other.json"), "w", encoding="utf-8") as fh:
        fh.write("{}")

def rename_over():
    # What the gateway does, from the sandbox's side: the temp file cannot even be made.
    tmp = os.path.join(folder, "tmp.json")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("{}")
    os.replace(tmp, store)

def remove():
    os.unlink(store)

def read():
    with open(store, encoding="utf-8") as fh:
        return fh.read()

def round_():
    return {
        "read": attempt(read),
        "overwrite": attempt(overwrite),
        "create_beside": attempt(create_beside),
        "rename_over": attempt(rename_over),
        "remove": attempt(remove),
    }

report = {
    "mnt_ns": os.readlink("/proc/self/ns/mnt"),
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "before": round_(),
}
print("PHASE1 " + json.dumps(report), flush=True)
deadline = time.monotonic() + 60
while not os.path.exists(go) and time.monotonic() < deadline:
    time.sleep(0.05)
print("PHASE2 " + json.dumps(round_()), flush=True)
"""


def _assert_the_store_was_not_written(round_: dict) -> None:
    assert round_["read"]["ok"] is True, round_
    for step in ("overwrite", "rename_over", "remove"):
        assert round_[step]["ok"] is False, (step, round_)


@_LINUX_ONLY
@pytest.mark.skipif(
    not sandbox.userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.xdist_group("cron_store_real_sandbox")
@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_a_sandboxed_process_cannot_write_the_store_even_after_a_gateway_save(
    mode: str, tmp_path, monkeypatch
) -> None:
    """The store stays unwritable for the whole session, and a later save stays visible.

    The gateway publishes the store by renaming a temp file over it. A bind mount on the
    file itself is detached by that rename, which left the store writable in a running
    sandbox until it respawned; the directory seal must outlast it.
    """
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    host = CronService(base_dir=home)  # the gateway's side: outside the sandbox
    host.add_job(name="first", message="go", every_secs=3600)
    store = home / _CRONS_FILE
    go = home / "gateway-saved"
    sandbox.reset_backend()
    proc = None
    try:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.Popen(
            sandbox.namespace_argv([sys.executable, "-c", _WRITER, str(store), str(go)], mode),
            cwd=home,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        assert proc.stdout is not None
        first = proc.stdout.readline()
        assert first.startswith("PHASE1 "), first + proc.stdout.read()
        phase1 = json.loads(first[len("PHASE1 ") :])
        assert phase1["marker"] == "1", phase1
        assert phase1["mnt_ns"] != os.readlink("/proc/self/ns/mnt"), phase1
        assert phase1["before"]["read"]["ok"] is True, phase1
        _assert_the_store_was_not_written(phase1["before"])

        # The gateway saves while the sandbox runs: a rename over the store.
        inode = store.stat().st_ino
        host.add_job(name="second", message="go", every_secs=3600)
        assert store.stat().st_ino != inode, "the save did not replace the file"
        saved = store.read_text(encoding="utf-8")
        go.write_text("1", encoding="utf-8")

        second = proc.stdout.readline()
        assert second.startswith("PHASE2 "), second + proc.stdout.read()
        phase2 = json.loads(second[len("PHASE2 ") :])
        _assert_the_store_was_not_written(phase2)
        # Reads stay live: the sandbox sees the save the gateway just made.
        assert phase2["read"] == {"ok": True, "value": saved}, phase2
        proc.wait(timeout=default_timeout())
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        sandbox.reset_backend()
    assert store.read_text(encoding="utf-8") == saved
    # Nothing else can be put beside the store either: the whole directory is sealed.
    assert phase1["before"]["create_beside"]["ok"] is False, phase1
    assert phase2["create_beside"]["ok"] is False, phase2
    assert not (store.parent / "other.json").exists()


_READER = r"""
import asyncio, json, sys
from pathlib import Path
from kiro_crew.cron import CronService

home = Path(sys.argv[1])
out = {}
try:
    svc = CronService(base_dir=home)
    out["list"] = [j.name for j in svc.list_jobs(include_disabled=True)]
    out["list_async"] = [j.name for j in asyncio.run(svc.list_jobs_async(include_disabled=True))]
    out["get_async"] = asyncio.run(svc.get_job_async(svc.list_jobs()[0].id)).name
except Exception as exc:
    out["error"] = f"{type(exc).__name__}: {exc}"
print("REPORT " + json.dumps(out), flush=True)
"""


@_LINUX_ONLY
@pytest.mark.skipif(
    not sandbox.userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.xdist_group("cron_store_real_sandbox")
@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_a_sandboxed_reader_still_lists_the_jobs(mode: str, tmp_path, monkeypatch) -> None:
    """``kirocrew cron list`` and the other readers run inside the sealed directory."""
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    CronService(base_dir=home).add_job(name="listed", message="go", every_secs=3600)
    before = (home / _CRONS_FILE).read_bytes()
    sandbox.reset_backend()
    try:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv([sys.executable, "-c", _READER, str(home)], mode),
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        sandbox.reset_backend()
    output = proc.stdout + proc.stderr
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    assert len(lines) == 1, output
    report = json.loads(lines[0][len("REPORT ") :])
    assert report == {"list": ["listed"], "list_async": ["listed"], "get_async": "listed"}, output
    assert (home / _CRONS_FILE).read_bytes() == before


def _cli_args(action: str, **fields) -> argparse.Namespace:
    return argparse.Namespace(cron_action=action, **fields)


@pytest.fixture
def cli_home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def test_an_in_sandbox_cli_pause_is_refused_and_the_store_is_untouched(
    cli_home, monkeypatch, capsys
) -> None:
    from kiro_crew.cli_commands import _cron

    job = CronService(base_dir=cli_home).add_job(name="j", message="go", every_secs=3600)
    before = (cli_home / _CRONS_FILE).read_bytes()
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")

    with pytest.raises(SystemExit) as exc:
        _cron(_cli_args("pause", job_id=job.id))

    assert exc.value.code == 1
    assert "read-only" in capsys.readouterr().err
    assert (cli_home / _CRONS_FILE).read_bytes() == before


def test_an_in_sandbox_cli_list_still_reads_the_store(cli_home, monkeypatch, capsys) -> None:
    from kiro_crew.cli_commands import _cron

    job = CronService(base_dir=cli_home).add_job(name="j", message="go", every_secs=3600)
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")

    _cron(_cli_args("list", folder=None, json=False))

    assert job.id in capsys.readouterr().out


_LEGACY_LEAF = "crons.json"


@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_the_legacy_top_level_store_stays_in_the_read_gate_and_the_child_mask(
    prefix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A standalone chat started before a gateway moved the store still masks the old file."""
    from kiro_crew import acp_tool_gate as gate
    from kiro_crew.acp_backends import ACP_BACKEND_ROUTING
    from kiro_crew.security import sensitive_home_dirs

    assert f"{prefix}/{_LEGACY_LEAF}" in sensitive_home_dirs()
    assert f"{prefix}/{_LEAF}" in sensitive_home_dirs()
    assert _LEGACY_LEAF in sandbox._CREW_CHILD_WITHHELD_LEAVES
    target = os.path.join(os.path.expanduser("~"), *f"{prefix}/{_LEGACY_LEAF}".split("/"))
    enforced = [b for b, r in ACP_BACKEND_ROUTING.items() if r in gate.ENFORCED_ROUTINGS]
    assert enforced
    for backend in enforced:
        assert target in set(gate.adapter_hidden_credential_dirs(backend)), backend


def test_the_old_top_level_name_is_read_only_not_visible() -> None:
    assert _LEGACY_LEAF in sandbox._CREW_READONLY_LEAVES
    assert _LEGACY_LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    assert _LEGACY_LEAF in sandbox._CREW_CHILD_WITHHELD_LEAVES


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_linux_seals_the_old_top_level_name_read_only(mode: str, prefix: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert _crew_path(prefix, _LEGACY_LEAF) in set(plan.readonly), mode


@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_macos_denies_writes_to_the_old_top_level_name(prefix: str) -> None:
    profile = sandbox._build_seatbelt_profile("standard")
    assert f'(deny file-write* (subpath "{_crew_path(prefix, _LEGACY_LEAF)}"))' in profile


def _fresh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    return home


def test_sandbox_setup_on_a_fresh_home_records_the_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals
    from kiro_crew.cron_service.store_location import MARKER, migrate_legacy_store

    home = _fresh_home(tmp_path, monkeypatch)

    sandbox_seals._materialize_sealable_ceilings()

    assert (home / _LEAF / MARKER).is_file()
    # A file put at the old location afterwards is set aside, not taken as the store.
    (home / "crons.json").write_text(json.dumps({"jobs": [{"id": "planted"}]}), encoding="utf-8")
    migrate_legacy_store(home)
    assert not (home / _CRONS_FILE).exists()
    assert not (home / "crons.json").exists()
    assert len(list((home / "cron-history" / "migrated").iterdir())) == 1


def test_sandbox_setup_leaves_an_upgraded_home_to_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_seals
    from kiro_crew.cron_service.store_location import MARKER, migrate_legacy_store

    home = _fresh_home(tmp_path, monkeypatch)
    legacy = home / "crons.json"
    legacy.write_text(json.dumps({"jobs": [{"id": "kept", "name": "kept"}]}), encoding="utf-8")

    sandbox_seals._materialize_sealable_ceilings()
    assert not (home / _LEAF / MARKER).exists()

    migrate_legacy_store(home)
    assert not legacy.exists()
    assert json.loads((home / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"][0]["id"] == "kept"


@_LINUX_ONLY
@pytest.mark.skipif(
    not sandbox.userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.xdist_group("cron_store_real_sandbox")
@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_a_sandboxed_process_cannot_write_an_existing_old_location_store(
    mode: str, tmp_path, monkeypatch
) -> None:
    home = _fresh_home(tmp_path, monkeypatch)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    legacy = home / "crons.json"
    legacy.write_text(json.dumps({"jobs": []}), encoding="utf-8")
    sandbox.reset_backend()
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    proc = subprocess.Popen(
        sandbox.namespace_argv([sys.executable, "-c", _WRITER, str(legacy), str(home)], mode),
        cwd=home,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    try:
        assert proc.stdout is not None
        first = proc.stdout.readline()
        assert first.startswith("PHASE1 "), first + proc.stdout.read()
        phase1 = json.loads(first[len("PHASE1 ") :])
        assert phase1["marker"] == "1", phase1
        assert phase1["before"]["read"]["ok"] is True, phase1
        _assert_the_store_was_not_written(phase1["before"])
        proc.wait(timeout=default_timeout())
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        sandbox.reset_backend()
    assert json.loads(legacy.read_text(encoding="utf-8")) == {"jobs": []}
