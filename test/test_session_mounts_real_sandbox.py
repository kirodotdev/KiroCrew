"""A conversation's turn sees only its own folders, under the real sandbox.

Two projects' checkouts sit side by side in one root. A conversation mounts one of
them read-write and a shared library read-only. Each test resolves the workspace
through the launch tail's resolver, wraps a child with the real backend at ``strict``
(``wrap_argv`` picks it) and checks what the child can read and write. A folder that
is replaced by another directory after the turn started refuses the spawn.

Mounts run only under the Linux namespace launcher, which needs unprivileged user and
mount namespaces (the namespace-sandbox CI job provides them). Elsewhere these tests
skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, session_mounts
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(
        not sys.platform.startswith("linux"),
        reason="mounts need the Linux namespace launcher (session_mounts.mounts_supported)",
    ),
    pytest.mark.xdist_group("session_mounts_real_sandbox"),
]

_KEY = "dashboard:resp-g-real"

# Reads and writes every path it is given, and prints what happened to each.
_CHILD = r"""
import json, os, sys
seen = {}
try:
    seen["secret"] = open(os.environ["PROBE_SECRET"], encoding="utf-8").read()
except OSError as exc:
    seen["secret"] = exc.errno
for path in sys.argv[1:]:
    entry = {}
    try:
        entry["list"] = sorted(os.listdir(path)) if os.path.isdir(path) else None
    except OSError as exc:
        entry["list_errno"] = exc.errno
    try:
        with open(os.path.join(path, "written-by-turn"), "w", encoding="utf-8") as fh:
            fh.write("x")
        entry["wrote"] = True
    except OSError as exc:
        entry["write_errno"] = exc.errno
    seen[path] = entry
print(json.dumps(seen), flush=True)
"""


def _require_backend() -> None:
    if sys.platform == "linux":
        if not sandbox.userns_available():
            pytest.skip("this host cannot build the namespace sandbox")
        return
    probe = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("already inside a sandbox: sandbox_apply is refused")


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    base = crew / "apps" / "worker-app" / "data"
    for name in ("proj-a", "proj-b", "lib"):
        (base / name).mkdir(parents=True)
        (base / name / "README").write_text(name, encoding="utf-8")
    (base / "controller-state.json").write_text("{}", encoding="utf-8")
    (crew / ".local_secret").write_text("internal-secret", encoding="utf-8")
    yield base
    sandbox.reset_backend()


def _bind(root: Path) -> None:
    workspace = session_mounts.check_workspace(
        [
            {"path": str(root / "proj-a"), "access": "read_write"},
            {"path": str(root / "lib"), "access": "read"},
        ],
        None,
        [str(root)],
    )
    session_mounts.bind(_KEY, workspace)


def _run(root: Path) -> subprocess.CompletedProcess:
    from kiro_crew.acp.launch import resolve_workspace_masks
    from kiro_crew.platform.interfaces import SpawnIdentity

    masks = resolve_workspace_masks(SpawnIdentity(session_key=_KEY), "strict")
    assert masks is not None
    argv, cleanup = sandbox.wrap_argv(
        [
            sys.executable,
            "-c",
            _CHILD,
            *(str(root / n) for n in ("proj-a", "lib", "proj-b")),
            str(root),
        ],
        "strict",
        extra_hidden_dirs=masks.hidden,
        extra_private_dirs=masks.writable,
        extra_private_dir_ids=masks.ids,
        extra_readonly_windows=masks.readonly,
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    env["PROBE_SECRET"] = str(root.parents[2] / ".local_secret")
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=default_timeout(),
            check=False,
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)


def test_a_turn_sees_only_its_mounts(root) -> None:
    _require_backend()
    _bind(root)
    done = _run(root)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    own, lib, other = (seen[str(root / n)] for n in ("proj-a", "lib", "proj-b"))
    assert own["list"] == ["README"] and own.get("wrote") is True
    assert lib["list"] == ["README"] and "write_errno" in lib
    # The other project's checkout and the App's own files are not there.
    assert not other.get("list")
    assert "README" not in (seen[str(root)].get("list") or [])
    assert "controller-state.json" not in (seen[str(root)].get("list") or [])
    # The write landed in the real checkout, and nowhere else.
    assert (root / "proj-a" / "written-by-turn").read_text(encoding="utf-8") == "x"
    assert not (root / "lib" / "written-by-turn").exists()
    assert not (root / "proj-b" / "written-by-turn").exists()
    # A write beside the mounts fails loudly rather than vanishing with the sandbox.
    assert "write_errno" in seen[str(root)]
    # The gateway's internal-API secret is hidden from the turn.
    assert seen["secret"] != "internal-secret"


@pytest.mark.parametrize("replaced", ["proj-a", "lib"])
def test_a_mount_replaced_after_the_check_refuses_the_spawn(root, replaced) -> None:
    _require_backend()
    _bind(root)
    from kiro_crew.acp.launch import resolve_workspace_masks
    from kiro_crew.platform.interfaces import SpawnIdentity

    masks = resolve_workspace_masks(SpawnIdentity(session_key=_KEY), "strict")
    assert masks is not None
    # Another directory takes the approved name between the check and the spawn.
    rename_with_retry(root / replaced, root / (replaced + "-old"))
    rename_with_retry(root / "proj-b", root / replaced)
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", "print('ran')"],
        "strict",
        extra_hidden_dirs=masks.hidden,
        extra_private_dirs=masks.writable,
        extra_private_dir_ids=masks.ids,
        extra_readonly_windows=masks.readonly,
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=default_timeout(),
            check=False,
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    assert done.returncode != 0
    assert "ran" not in done.stdout
    assert "BLOCKED" in done.stderr


def test_a_turn_hiding_the_apps_container_sees_no_other_app(root) -> None:
    _require_backend()
    container = root.parents[1]
    other = container / "other-app" / "data"
    other.mkdir(parents=True)
    (other / "README").write_text("other", encoding="utf-8")
    workspace = session_mounts.check_workspace(
        [{"path": str(root / "proj-a"), "access": "read_write"}], None, [str(root)]
    )
    session_mounts.bind(
        _KEY, session_mounts.recheck(workspace, [str(root)], screens=[str(container)])
    )
    from kiro_crew.acp.launch import resolve_workspace_masks
    from kiro_crew.platform.interfaces import SpawnIdentity

    masks = resolve_workspace_masks(SpawnIdentity(session_key=_KEY), "strict")
    assert masks is not None and masks.hidden[0] == str(container)
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _CHILD, str(root / "proj-a"), str(other)],
        "strict",
        extra_hidden_dirs=masks.hidden,
        extra_private_dirs=masks.writable,
        extra_private_dir_ids=masks.ids,
        extra_readonly_windows=masks.readonly,
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    env["PROBE_SECRET"] = str(root.parents[2] / ".local_secret")
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=default_timeout(),
            check=False,
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen[str(root / "proj-a")]["list"] == ["README"]
    assert seen[str(root / "proj-a")].get("wrote") is True
    assert not seen[str(other)].get("list")
