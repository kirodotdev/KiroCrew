"""The launcher makes its stand-in stage in a system temp directory the host does not empty.

The stand-in roots are shared with the host, and the host empties them: systemd-logind
removes ``/run/user/$UID`` at a user's last logout and, with ``RemoveIPC=yes``, deletes the
uid's ``/dev/shm`` entries. Removing the stage directory there while the masks are placed
detaches the stage tmpfs from the launcher's namespace, and the launch has to start over.
So the stage directory is made in the first system temp directory that sits outside every
masked or sealed tree, window and operator read-only directory, and only without one under
the stand-in root as before. The janitor sweeps those temp directories for a dead
launcher's stage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from test_sandbox_launcher_program import RecordingLibc, launch, payload

from kiro_crew import sandbox_launcher_program as program

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)


def _retire_at_teardown(request: pytest.FixtureRequest, run: program.Launch) -> None:
    request.addfinalizer(lambda: program.retire_stand_in_stage(run))


def _staged_run(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_dirs: list[Path],
    **plan: object,
) -> tuple[program.Launch, Path]:
    """A run whose stand-in root and temp directories all sit in *tmp_path*, staged.

    ``HOME`` reads as ``/proc``, another filesystem than the stand-in root, so the root
    qualifies, and :class:`RecordingLibc` mounts the stage's tmpfs, read as covering it.
    """
    monkeypatch.setattr(program, "_covers_device", lambda _fd, _dev: True)
    runtime = tmp_path / "run-user"
    runtime.mkdir()
    for temp in temp_dirs:
        temp.mkdir(mode=0o700, exist_ok=True)
        temp.chmod(0o700)
    monkeypatch.setattr(program, "_STAGE_PARENT_DIRS", tuple(str(t) for t in temp_dirs))
    run = launch(
        tmp_path,
        payload(stand_in_roots=[str(runtime)], **plan),
        libc=RecordingLibc(),
        environ={"HOME": "/proc"},
    )
    program.pick_stand_in_root(run)
    program.stage_stand_ins_privately(run)
    _retire_at_teardown(request, run)
    return run, runtime


def test_the_stage_is_made_in_a_temp_directory_and_not_under_the_stand_in_root(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp = tmp_path / "tmp"
    run, runtime = _staged_run(request, tmp_path, monkeypatch, [temp])
    assert run.tmpfs_src is not None and run.stand_in_stage is not None
    _fd, stage, host_root = run.stand_in_stage
    assert os.path.dirname(stage) == str(temp)
    assert os.path.basename(stage).startswith(run.src_prefix + program._STAGE_MARK)
    # The stand-in root holds nothing a logout could remove from under the launch.
    assert host_root == str(runtime)
    assert os.listdir(runtime) == []
    program.retire_stand_in_stage(run)
    assert os.listdir(temp) == []


def test_the_first_temp_directory_outside_every_tree_holds_the_stage(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    masked, sealed, layer, usable = (tmp_path / n for n in ("masked", "sealed", "layer", "ok"))
    run, _ = _staged_run(
        request,
        tmp_path,
        monkeypatch,
        [masked, sealed, layer, usable],
        sensitive_dirs=[str(masked)],
        readonly_dirs=[str(sealed)],
        operator_readonly_dirs=[str(layer)],
    )
    assert run.stage_parent == str(usable)
    assert run.stand_in_stage is not None
    assert os.path.dirname(run.stand_in_stage[1]) == str(usable)


def test_without_a_usable_temp_directory_the_stage_stays_under_the_stand_in_root(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(program, "_covers_device", lambda _fd, _dev: True)
    masked, missing = tmp_path / "masked", tmp_path / "missing"
    monkeypatch.setattr(program, "_STAGE_PARENT_DIRS", (str(masked), str(missing)))
    runtime = tmp_path / "run-user"
    runtime.mkdir()
    masked.mkdir()
    run = launch(
        tmp_path,
        payload(stand_in_roots=[str(runtime)], sensitive_dirs=[str(masked)]),
        libc=RecordingLibc(),
        environ={"HOME": "/proc"},
    )
    program.pick_stand_in_root(run)
    program.stage_stand_ins_privately(run)
    _retire_at_teardown(request, run)
    assert run.stage_parent is None
    assert run.stand_in_stage is not None
    assert os.path.dirname(run.stand_in_stage[1]) == str(runtime)
    assert os.listdir(masked) == []


def test_a_temp_directory_that_refuses_the_create_falls_back_to_the_stand_in_root(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    temp = tmp_path / "tmp"
    run, runtime = _staged_run(request, tmp_path, monkeypatch, [temp])
    program.retire_stand_in_stage(run)
    # The directory went away after it was chosen: the next stage goes to the root.
    temp.rmdir()
    program.stage_stand_ins_privately(run)
    assert run.stand_in_stage is not None
    assert os.path.dirname(run.stand_in_stage[1]) == str(runtime)


def test_a_stage_made_while_the_private_stage_is_mounted_is_made_on_it(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The unreadable mask's stage: the private stage's tmpfs is out of the host's reach."""
    temp = tmp_path / "tmp"
    run, _ = _staged_run(request, tmp_path, monkeypatch, [temp])
    assert run.stand_in_stage is not None
    inner = program._stage_mkdtemp(run)
    assert os.path.dirname(inner) == run.tmpfs_src == "/proc/self/fd/%d" % run.stand_in_stage[0]
    os.rmdir(inner)
    assert len(os.listdir(temp)) == 1  # only the private stage itself


def test_the_janitor_sweeps_the_temp_directories_a_stage_is_made_in(
    sandbox_sweep_original: object,
) -> None:
    roots = sandbox_sweep_original("_mount_source_candidate_roots")()  # type: ignore[operator]
    for parent in program._STAGE_PARENT_DIRS:
        assert (parent in roots) == os.path.isdir(parent)
    assert len(roots) == len(set(roots))


def test_a_temp_directory_others_can_write_in_qualifies_only_when_sticky(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the sticky bit another user could move the stage aside or swap one in."""
    open_to_all, sticky = tmp_path / "open", tmp_path / "sticky"
    run, _ = _staged_run(request, tmp_path, monkeypatch, [open_to_all, sticky])
    assert run.stage_parent == str(open_to_all)  # mode 0700 so far: no one else writes
    open_to_all.chmod(0o777)
    sticky.chmod(0o1777)
    program.pick_stand_in_root(run)
    assert run.stage_parent == str(sticky)
    sticky.chmod(0o777)
    program.pick_stand_in_root(run)
    assert run.stage_parent is None


def test_a_shared_sticky_parent_must_be_owned_by_root_or_the_launcher(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other, root_owned, launcher_owned = (tmp_path / name for name in ("other", "root", "launcher"))
    run, _ = _staged_run(request, tmp_path, monkeypatch, [other, root_owned, launcher_owned])
    for candidate in (other, root_owned, launcher_owned):
        candidate.chmod(0o1777)
    run.stage_parent_owners = {
        str(other): run.real_uid + 1,
        str(root_owned): 0,
        str(launcher_owned): run.real_uid,
    }

    program.pick_stand_in_root(run)
    assert run.stage_parent == str(root_owned)

    run.stage_parent_owners[str(root_owned)] = run.real_uid + 1
    program.pick_stand_in_root(run)
    assert run.stage_parent == str(launcher_owned)


@pytest.mark.parametrize("case", ["open to the group", "another owner"])
def test_a_stage_directory_that_is_not_the_launchers_own_is_never_mounted_on(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    temp = tmp_path / "tmp"
    run, _ = _staged_run(request, tmp_path, monkeypatch, [temp])
    program.retire_stand_in_stage(run)
    planted = temp / "planted"
    planted.mkdir(mode=0o700)
    if case == "open to the group":
        planted.chmod(0o750)
    else:
        run.real_uid += 1
    monkeypatch.setattr(program, "_stage_mkdtemp", lambda _launch: str(planted))
    mounts = len(run.libc.calls)
    program.stage_stand_ins_privately(run)
    assert run.stand_in_stage is None
    assert len(run.libc.calls) == mounts
    assert planted.is_dir()  # left where it was, not removed
    assert "the stage was replaced" in capsys.readouterr().err
