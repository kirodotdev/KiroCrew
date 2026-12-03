"""Every kind of name a hooks spelling can step on is held in place on both launchers.

A spelling such as ``~/marker/../hooks`` reaches ``~/hooks`` whatever ``marker`` is,
because the walker (like ``os.path.realpath``) removes a name that is not a link when a
``..`` follows it. Replace ``marker`` with a link to ``~/other/sub`` and the same
spelling reaches ``~/other/hooks``. So ``marker`` is guarded whatever its kind: the
namespace launcher binds it over itself (a mount point cannot be unlinked or renamed),
and Seatbelt denies writing that exact name.

One row per kind. A name that is not a directory is held as itself through a
no-follow ``O_PATH`` descriptor, as a link is; a missing name is created as a
directory before the spawn and then held as one.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from test_sandbox_launcher_program import RecordingLibc, launch, payload

import kiro_crew.agent as agent_mod
from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan, sandbox_seatbelt
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    SandboxRequest,
    plan_confinement,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)

_MS_BIND = 4096
_MS_REC = 16384
_SETTING = "~/marker/../hooks"
_REAL_RESOLVED_KIRO_HOOKS_DIR = agent_mod.resolved_kiro_hooks_dir


def _make_dir(home: Path, marker: Path) -> None:
    marker.mkdir()


def _make_link(home: Path, marker: Path) -> None:
    (home / "sub").mkdir()
    marker.symlink_to(home / "sub", target_is_directory=True)


def _make_file(home: Path, marker: Path) -> None:
    marker.write_text("not a folder", encoding="utf-8")


def _make_fifo(home: Path, marker: Path) -> None:
    os.mkfifo(marker)


def _make_socket(home: Path, marker: Path) -> None:
    # Bound by its relative name: a socket path is capped near 108 bytes.
    cwd = os.getcwd()
    os.chdir(home)
    try:
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(marker.name)
        listener.close()
    finally:
        os.chdir(cwd)


def _make_missing(home: Path, marker: Path) -> None:
    pass


#: (kind, how to lay out ``~/marker``, what the name holds once the spawn's pass ran).
_KINDS: list[tuple[str, Callable[[Path, Path], None], Callable[[int], bool]]] = [
    ("directory", _make_dir, stat.S_ISDIR),
    ("symlink", _make_link, stat.S_ISLNK),
    ("regular file", _make_file, stat.S_ISREG),
    ("fifo", _make_fifo, stat.S_ISFIFO),
    ("socket", _make_socket, stat.S_ISSOCK),
    ("missing", _make_missing, stat.S_ISDIR),  # created as a directory before the spawn
]


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway ``$HOME`` whose hooks setting is ``~/marker/../hooks``."""
    home = (tmp_path / "home").resolve()
    (home / ".kiro" / "hooks").mkdir(parents=True)
    (home / "hooks").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    monkeypatch.setattr(agent_mod, "resolved_kiro_hooks_dir", _REAL_RESOLVED_KIRO_HOOKS_DIR)
    from kiro_crew.config import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": _SETTING}}), encoding="utf-8")
    return home


def _plan_payload(backend: str) -> sandbox_plan.ConfinementPlan:
    request = SandboxRequest(tier="standard", backend=backend)
    return plan_confinement(request, sandbox._live_plan_host(request))


@pytest.mark.parametrize(("kind", "make", "holds"), _KINDS, ids=[k[0] for k in _KINDS])
def test_the_spelling_reaches_the_same_folder_whatever_the_name_on_the_way_is(
    home: Path, kind: str, make: Callable[[Path, Path], None], holds: Callable[[int], bool]
) -> None:
    make(home, home / "marker")
    sandbox._materialize_kiro_hooks_dirs()
    assert holds(os.lstat(home / "marker").st_mode), kind
    assert os.path.realpath(agent_mod.resolved_kiro_hooks_dir()) == str(home / "hooks"), kind


@_LINUX_ONLY
@pytest.mark.parametrize(("kind", "make", "holds"), _KINDS, ids=[k[0] for k in _KINDS])
def test_the_namespace_launcher_binds_the_name_over_itself_whatever_its_kind(
    home: Path,
    tmp_path: Path,
    kind: str,
    make: Callable[[Path, Path], None],
    holds: Callable[[int], bool],
) -> None:
    marker = home / "marker"
    make(home, marker)
    sandbox._materialize_kiro_hooks_dirs()
    pins = sandbox_plan.namespace_payload(_plan_payload(BACKEND_NAMESPACE))["parent_pins"]
    assert str(marker) in pins, kind
    libc = RecordingLibc()
    run = launch(tmp_path, payload(parent_pins=pins), libc=libc)
    sandbox_launcher_program.pin_seal_parents(run)
    sandbox_launcher_program.pin_seal_parents(run, True)
    bound = [call for call in libc.calls if call.target_path == str(marker)]
    assert len(bound) == 1, (kind, [c.target_path for c in libc.calls])
    (call,) = bound
    assert call.flags == _MS_BIND | _MS_REC, kind
    # The bind lands on the name itself, never on what a link reaches.
    assert call.source_id == call.target_id, kind
    held = os.lstat(marker)
    assert call.target_id == (held.st_dev, held.st_ino), kind


def _a_device(predicate: Callable[[int], bool]) -> str | None:
    """A device node of the kind *predicate* names under ``/dev``, or ``None``."""
    for name in ("null", "zero", "loop0", "loop-control", "sda", "nvme0n1", "vda", "xvda"):
        path = os.path.join("/dev", name)
        try:
            if predicate(os.lstat(path).st_mode):
                return path
        except OSError:
            continue
    return None


@_LINUX_ONLY
@pytest.mark.parametrize("predicate", [stat.S_ISCHR, stat.S_ISBLK], ids=["char", "block"])
def test_a_device_node_on_a_seal_path_is_bound_over_itself(
    tmp_path: Path, predicate: Callable[[int], bool]
) -> None:
    """No agent can make a device node, but one already on the way could be replaced."""
    device = _a_device(predicate)
    if device is None:
        pytest.skip("no device node of this kind on this host")
    libc = RecordingLibc()
    run = launch(tmp_path, payload(parent_pins=[device]), libc=libc)
    sandbox_launcher_program.pin_seal_parents(run)
    ((call,),) = [libc.calls]
    assert (call.target_path, call.flags) == (device, _MS_BIND | _MS_REC)
    assert call.source_id == call.target_id


@pytest.mark.parametrize(("kind", "make", "holds"), _KINDS, ids=[k[0] for k in _KINDS])
def test_seatbelt_denies_writing_the_name_whatever_its_kind(
    home: Path, kind: str, make: Callable[[Path, Path], None], holds: Callable[[int], bool]
) -> None:
    marker = home / "marker"
    make(home, marker)
    # The plan host walks the spellings itself, creating nothing, as a macOS spawn does.
    profile = sandbox_seatbelt.render_seatbelt_profile(_plan_payload(BACKEND_SEATBELT))
    assert f'(deny file-write* (literal "{marker}"))' in profile, kind
    assert f'(deny file-write* (subpath "{home / "hooks"}"))' in profile, kind
