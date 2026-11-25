"""``crons.json`` is readable inside the sandbox and never writable from it.

A job record decides what runs on a schedule and under which session, and the running
gateway loads a changed store on its next tick, so the store is gateway-written only.
These tests pin the OS disposition (one READONLY leaf, pre-created so the Linux seal has a
file to bind), that an empty pre-created store reads as no jobs, and that an in-sandbox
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

_LEAF = "crons.json"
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
    assert _LEAF == _CRONS_FILE
    assert _LEAF in sandbox._CREW_READONLY_LEAVES
    assert _LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    assert _LEAF not in sandbox._CREW_HIDDEN_LEAVES
    # A foreign harness's child still may not read it: it carries session keys.
    assert _LEAF in sandbox._CREW_CHILD_WITHHELD_LEAVES


def test_the_leaf_is_precreated_so_the_linux_bind_has_a_file() -> None:
    # Absent until the first job is saved, and an absent name is creatable.
    assert _LEAF in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES


def test_an_empty_precreated_store_reads_as_no_jobs(tmp_path: Path) -> None:
    (tmp_path / _LEAF).write_text("{}", encoding="utf-8")
    assert _read_job_records(tmp_path / _LEAF) == ([], True)
    svc = CronService(base_dir=tmp_path)
    assert svc.list_jobs(include_disabled=True) == []
    svc.raise_if_store_unreadable()


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_linux_seals_it_read_only_and_does_not_mask_it(mode: str, prefix: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    target = _crew_path(prefix, _LEAF)
    assert target in set(plan.readonly), f"crons.json is writable through the {mode} sandbox"
    assert target not in set(plan.sensitive_dirs)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_macos_denies_writes_but_not_reads(mode: str, prefix: str) -> None:
    profile = sandbox._build_seatbelt_profile(mode)
    target = _crew_path(prefix, _LEAF)
    assert f'(deny file-write* (literal "{target}"))' in profile
    assert f'(deny file-read* (subpath "{target}"))' not in profile


@_LINUX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_the_launcher_binds_and_seals_the_store(mode: str, tmp_path, monkeypatch) -> None:
    """Drive the launcher's seal stage: the store is bound over itself, then remounted RO."""
    monkeypatch.setenv("HOME", str(tmp_path))
    store = tmp_path / ".kiro" / "crew" / _LEAF
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"jobs": []}), encoding="utf-8")
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert str(store) in plan.readonly
    libc = RecordingLibc()
    run = launch(tmp_path, sandbox_plan.namespace_payload(plan), libc=libc)

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None
    on_leaf = [c for c in libc.calls if c.target_path == os.path.realpath(store)]
    assert len(on_leaf) == 2, "crons.json was not bound and sealed"
    bind, seal = on_leaf
    assert bind.flags == _MS_BIND
    sealing = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    assert seal.flags & sealing == sealing


_WRITER = r"""
import errno, json, os, sys

store = sys.argv[1]

def attempt(step):
    try:
        return {"ok": True, "value": step()}
    except OSError as exc:
        return {"ok": False, "errno": errno.errorcode.get(exc.errno, str(exc.errno))}

def write():
    with open(store, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"jobs": [{"id": "x"}]}))

def read():
    with open(store, encoding="utf-8") as fh:
        return fh.read()

report = {
    "mnt_ns": os.readlink("/proc/self/ns/mnt"),
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "read": attempt(read),
    "write": attempt(write),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@_LINUX_ONLY
@pytest.mark.skipif(
    not sandbox.userns_available(),
    reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
    "namespaces)",
)
@pytest.mark.xdist_group("cron_store_real_sandbox")
@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_a_sandboxed_process_cannot_write_the_store(mode: str, tmp_path, monkeypatch) -> None:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    store = home / _LEAF
    original = json.dumps({"jobs": []})
    store.write_text(original, encoding="utf-8")
    sandbox.reset_backend()
    try:
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        proc = subprocess.run(
            sandbox.namespace_argv([sys.executable, "-c", _WRITER, str(store)], mode),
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
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output
    assert report["mnt_ns"] != os.readlink("/proc/self/ns/mnt"), output
    assert report["read"] == {"ok": True, "value": original}, report
    assert report["write"]["ok"] is False, report
    assert store.read_text(encoding="utf-8") == original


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
    before = (cli_home / _LEAF).read_bytes()
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")

    with pytest.raises(SystemExit) as exc:
        _cron(_cli_args("pause", job_id=job.id))

    assert exc.value.code == 1
    assert "read-only" in capsys.readouterr().err
    assert (cli_home / _LEAF).read_bytes() == before


def test_an_in_sandbox_cli_list_still_reads_the_store(cli_home, monkeypatch, capsys) -> None:
    from kiro_crew.cli_commands import _cron

    job = CronService(base_dir=cli_home).add_job(name="j", message="go", every_secs=3600)
    monkeypatch.setenv("KIROCREW_SANDBOX_ACTIVE", "1")

    _cron(_cli_args("list", folder=None, json=False))

    assert job.id in capsys.readouterr().out
