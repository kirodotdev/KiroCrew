"""Inside a pod, the sandbox masks the HOST data home's gateway secret, SEL key and local secret.

A pod's data home is its relocated ``KIROCREW_HOME``; the host's lives at ``$HOME/.kiro/crew``.
In-sandbox Crew readers need ``run``, ``trust``, ``sel_hmac.key`` and ``.local_secret`` only in
their OWN data home, so the pod's copies stay readable and the host's are masked. Outside a pod
nothing changes. Every case uses a tmp home and fake secrets.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_plan
from kiro_crew.testing.wait import default_timeout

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
