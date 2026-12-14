"""Inside a pod, the sandbox masks the HOST data home's gateway secret, SEL key and local secret.

A pod's data home is its relocated ``KIROCREW_HOME``; the host's lives at ``$HOME/.kiro/crew``.
In-sandbox Crew readers need ``run``, ``trust``, ``sel_hmac.key`` and ``.local_secret`` only in
their OWN data home, so the pod's copies stay readable and the host's are masked. Outside a pod
nothing changes. Every case uses a tmp home and fake secrets.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_plan
from kiro_crew.testing.wait import default_timeout

pytestmark = [pytest.mark.xdist_group("pod_host_secret_mask_real_sandbox")]

_MODES = ("standard", "cc", "strict")
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sandbox backends only")
_SECRET_FILES = (
    "run/gateway-7778-127.0.0.1.secret",
    "trust/sel_hmac.key",
    "sel_hmac.key",
    ".local_secret",
)


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


def _homes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, pod: bool) -> tuple[Path, Path]:
    """A host data home under ``$HOME`` and a relocated data home, both holding fake secrets."""
    home = (tmp_path / "home").resolve()
    host = home / ".kiro" / "crew"
    own = (tmp_path / "pods" / "p1").resolve()
    for root in (host, own):
        for leaf in _SECRET_FILES:
            path = root / leaf
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"fake-{root.name}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(own))
    monkeypatch.delenv("KIROCREW_OS_HOME", raising=False)
    if pod:
        monkeypatch.setenv("KIROCREW_POD", "1")
    else:
        monkeypatch.delenv("KIROCREW_POD", raising=False)
    return host, own


def _covered(target: Path, masked: list[str]) -> bool:
    target_s = os.path.normpath(str(target))
    for entry in masked:
        entry = os.path.normpath(entry)
        if target_s == entry or target_s.startswith(entry.rstrip(os.sep) + os.sep):
            return True
    return False


def _masked(backend: str, mode: str) -> list[str]:
    return list(sandbox._spawn_plan(backend, mode).sensitive_dirs)


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT])
@pytest.mark.parametrize("mode", _MODES)
def test_a_pod_masks_the_host_secrets_and_keeps_its_own(backend, mode, tmp_path, monkeypatch):
    host, own = _homes(monkeypatch, tmp_path, pod=True)
    masked = _masked(backend, mode)
    for leaf in _SECRET_FILES:
        assert _covered(host / leaf, masked), f"{backend}/{mode}: host {leaf} readable in a pod"
        # The pod's own copies feed its in-sandbox MCP servers and must stay readable.
        assert not _covered(own / leaf, masked), f"{backend}/{mode}: pod's own {leaf} masked"


@_POSIX_ONLY
@pytest.mark.parametrize("backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT])
def test_outside_a_pod_the_default_home_secrets_are_unchanged(backend, tmp_path, monkeypatch):
    host, _own = _homes(monkeypatch, tmp_path, pod=False)
    masked = _masked(backend, "standard")
    for leaf in _SECRET_FILES:
        assert not _covered(host / leaf, masked)
    assert sandbox._pod_host_crew_secret_targets() == []


@_POSIX_ONLY
def test_a_pod_whose_data_home_is_the_default_spelling_masks_nothing_of_its_own(
    tmp_path, monkeypatch
):
    home = (tmp_path / "home").resolve()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_POD", "1")
    targets = sandbox._pod_host_crew_secret_targets()
    assert not any(t.startswith(str(home / ".kiro" / "crew") + os.sep) for t in targets)
    assert all(t.startswith(str(home / ".kirocrew") + os.sep) for t in targets)


# Reads every fake secret and reports what it saw.
_READER = r"""
import json, sys
seen = {}
for path in sys.argv[1:]:
    try:
        seen[path] = open(path, encoding="utf-8").read()
    except OSError as exc:
        seen[path] = exc.errno
print(json.dumps(seen))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
def test_a_pod_shell_cannot_read_the_host_secrets_under_the_real_sandbox(tmp_path, monkeypatch):
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    host, own = _homes(monkeypatch, tmp_path, pod=True)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    try:
        paths = [str(root / leaf) for root in (host, own) for leaf in _SECRET_FILES]
        argv, cleanup = sandbox.wrap_argv([sys.executable, "-c", _READER, *paths], "standard")
        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
        try:
            proc = subprocess.run(
                argv,
                cwd=tmp_path,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=default_timeout(),
            )
        finally:
            if cleanup:
                # wrap_argv returns the launcher script's path, not a callable.
                Path(cleanup).unlink(missing_ok=True)
    finally:
        sandbox.reset_backend()
    assert proc.returncode == 0, proc.stderr
    seen = json.loads(proc.stdout.strip().splitlines()[-1])
    for leaf in _SECRET_FILES:
        assert seen[str(host / leaf)] != f"fake-{host.name}", f"host {leaf} readable in a pod"
        assert seen[str(own / leaf)] == f"fake-{own.name}", f"pod's own {leaf} not readable"


# Says it is confined, waits until the host has written, then reads every path.
_LATE_READER = r"""
import json, os, sys
print("READY " + os.readlink("/proc/self/ns/mnt"), flush=True)
sys.stdin.readline()
seen = {}
for path in sys.argv[1:]:
    try:
        with open(path, "rb") as fh:
            seen[path] = fh.read().hex()
    except OSError as exc:
        seen[path] = exc.errno
print(json.dumps(seen), flush=True)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="the namespace launcher is Linux-only")
def test_a_host_secret_written_after_a_pod_spawn_stays_masked(tmp_path, monkeypatch):
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    from kiro_crew.dashboard import server, token_secret

    home = (tmp_path / "home").resolve()
    host = home / ".kiro" / "crew"
    host.mkdir(parents=True)
    own = (tmp_path / "pods" / "p1").resolve()
    own.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(own))
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.delenv("KIROCREW_OS_HOME", raising=False)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    # The host has never started a gateway: none of these exists when the pod spawns.
    later = [
        host / ".local_secret",
        host / "run" / "gateway-7778.secret",
        host / "run" / "gateway-7778-127.0.0.1.secret",
        host / "token_signing.key",
        host / "trust" / "sel_hmac.key",
        host / ".vault" / "late.json",
    ]
    sandbox.reset_backend()
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    try:
        proc = subprocess.Popen(
            sandbox.namespace_argv(
                [sys.executable, "-c", _LATE_READER, *map(str, later)], "standard"
            ),
            cwd=tmp_path,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            assert proc.stdout is not None and proc.stdin is not None
            ready, _, _ = select.select([proc.stdout], [], [], default_timeout())
            assert ready, "the sandboxed child never printed READY"
            line = proc.stdout.readline()
            assert line.startswith("READY "), line
            assert line.split()[1] != os.readlink("/proc/self/ns/mnt"), "not in the sandbox"
            # The host gateway's first start, with its own writers in its own data home, then
            # the SEL key and a vault entry, all after the pod's agent is running.
            monkeypatch.setenv("KIROCREW_HOME", str(host))
            monkeypatch.delenv("KIROCREW_POD")
            server._write_instance_credentials(host / ".local_secret", 7778, "127.0.0.1", "late")
            key = token_secret._load_or_create_secret()
            for path in later[4:]:
                path.parent.mkdir(mode=0o700, exist_ok=True)
                path.write_text("late", encoding="utf-8")
            proc.stdin.write("go\n")
            proc.stdin.flush()
            ready, _, _ = select.select([proc.stdout], [], [], default_timeout())
            assert ready, "the sandboxed child never reported what it read"
            seen = json.loads(proc.stdout.readline())
        finally:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=default_timeout())
    finally:
        sandbox.reset_backend()
    assert (host / "token_signing.key").read_bytes() == key
    for path in later:
        wrote = path.read_bytes().hex()
        assert len(wrote) >= 8, f"the host did not write {path}"
        assert seen[str(path)] != wrote, f"host {path.relative_to(host)} readable in a pod"


@_POSIX_ONLY
@pytest.mark.parametrize(
    "case", ["not_a_pod", "no_host_home", "host_home_is_the_pods", "host_home_links_to_the_pods"]
)
def test_host_secret_mask_targets_are_made_only_in_another_existing_host_home_of_a_pod(
    case, tmp_path, monkeypatch
):
    home = (tmp_path / "home").resolve()
    host = home / ".kiro" / "crew"
    pod = (tmp_path / "pod").resolve()
    pod.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.setenv("KIROCREW_HOME", str(pod))
    if case == "host_home_links_to_the_pods":
        host.parent.mkdir(parents=True)
        host.symlink_to(pod, target_is_directory=True)
    elif case != "no_host_home":
        host.mkdir(parents=True)
    if case == "not_a_pod":
        monkeypatch.delenv("KIROCREW_POD")
    if case == "host_home_is_the_pods":
        monkeypatch.setenv("KIROCREW_HOME", str(host))
    assert sandbox._materialize_pod_host_secret_mask_targets() == []
    assert not host.exists() or list(host.iterdir()) == []
    assert list(pod.iterdir()) == []


@_POSIX_ONLY
def test_host_secret_mask_targets_are_what_the_host_reads_as_absent(tmp_path, monkeypatch):
    from kiro_crew.config.loader import read_local_secret
    from kiro_crew.dashboard import token_secret
    from kiro_crew.instances import run_marker

    home = (tmp_path / "home").resolve()
    host = home / ".kiro" / "crew"
    host.mkdir(parents=True)
    (host / "pods").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.setenv("KIROCREW_HOME", str((tmp_path / "pod").resolve()))

    created = sandbox._materialize_pod_host_secret_mask_targets()

    for leaf in ("run", "trust", ".vault"):
        assert str(host / leaf) in created
        assert (host / leaf).stat().st_mode & 0o777 == 0o700
    assert str(host / ".local_secret") in created
    assert (host / ".local_secret").read_bytes() == b""
    assert (host / ".local_secret").stat().st_mode & 0o777 == 0o600
    key = (host / "token_signing.key").read_bytes()
    assert str(host / "token_signing.key") in created and len(key) >= 32
    assert (host / "token_signing.key").stat().st_mode & 0o777 == 0o600
    for name in (".env", "sel_hmac.key"):
        assert not (host / name).exists(), name
    assert not (home / ".kirocrew").exists()
    # The host itself reads them as it would read no file, and takes up the key as its own.
    monkeypatch.delenv("KIROCREW_POD")
    monkeypatch.setenv("KIROCREW_HOME", str(host))
    assert read_local_secret(7778) == ""
    assert run_marker.has_listener_entries(7778) is False
    assert token_secret._load_or_create_secret() == key
    # A second pass makes nothing, and a name already there is left as it is.
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.setenv("KIROCREW_HOME", str((tmp_path / "pod").resolve()))
    assert sandbox._materialize_pod_host_secret_mask_targets() == []
    assert (host / "token_signing.key").read_bytes() == key
