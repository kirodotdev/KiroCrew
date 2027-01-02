"""An installed app's folder is read-only to a sandboxed spawn; its ``data/`` stays writable.

The gateway later starts an installed app's code outside the sandbox, so a sandboxed shell
must not change it. Two gateway steps write their own app's folder and name it in
``extra_writable_dirs``: the spawn-time ``npm install`` and an app's lifecycle script.
Each test holds one property of that:

* the planner seals every app folder on both backends and re-opens ``data/``;
* a spawn that names its own app's folder leaves only that folder unsealed, and the plan
  refuses nothing;
* an app the plan could not keep writable (a mask inside ``data/``, no ``data/``) stays as
  it was;

The same seal under the real sandbox is in ``test_app_tree_seal_real_sandbox.py``.
"""

from __future__ import annotations

import errno
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import sandbox, sandbox_plan
from kiro_crew.config import paths

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX sandbox only"),
    pytest.mark.xdist_group("sandbox_app_seal"),
]

BOTH = pytest.mark.parametrize(
    "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
)


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield crew
    sandbox.reset_backend()


def _app(crew: Path, name: str, *, data: bool = True) -> Path:
    folder = crew / "apps" / name
    (folder / "backend").mkdir(parents=True)
    (folder / "app.json").write_text("{}", encoding="utf-8")
    (folder / "backend" / "server.py").write_text("print('app')\n", encoding="utf-8")
    if data:
        (folder / "data").mkdir()
    return folder


def _stage(crew: Path) -> Path:
    from kiro_crew.apps.manager_records import UPDATE_STAGING_DIRNAME

    return crew / "apps" / UPDATE_STAGING_DIRNAME


# The planner.


@BOTH
def test_every_app_folder_is_read_only_and_its_data_writable(crew: Path, backend: str) -> None:
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    plan = sandbox._spawn_plan(backend, "standard")
    assert {a.as_posix(), b.as_posix()} <= set(plan.operator_readonly)
    assert {(a / "data").as_posix(), (b / "data").as_posix()} <= set(plan.operator_writable)
    assert plan.refusals == ()


@BOTH
def test_a_spawn_naming_its_own_app_leaves_only_that_folder_unsealed(
    crew: Path, backend: str
) -> None:
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(a),))
    assert a.as_posix() not in plan.operator_readonly
    assert b.as_posix() in plan.operator_readonly
    assert (b / "data").as_posix() in plan.operator_writable
    assert plan.refusals == ()
    assert str(a) not in plan.writable


@BOTH
def test_a_run_directory_carve_out_is_still_validated_beside_the_seal(
    crew: Path, backend: str
) -> None:
    """The control: a carve-out that is not an app folder goes through the planner."""
    _app(crew, "alpha")
    stray = crew / "scratch"
    stray.mkdir()
    plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(stray),))
    assert any(
        "outside every carveable runtime parent" in r.message % r.args for r in plan.refusals
    )


@BOTH
def test_an_app_with_a_seal_inside_its_data_stays_as_it_was(crew: Path, backend: str) -> None:
    """``aws-control``'s data is a core mask: a ``data/`` exception would be refused."""
    guarded, plain = _app(crew, "aws-control"), _app(crew, "plain")
    plan = sandbox._spawn_plan(backend, "standard")
    assert guarded.as_posix() not in plan.operator_readonly
    assert plain.as_posix() in plan.operator_readonly
    assert plan.refusals == ()


@BOTH
def test_an_app_whose_manifest_declares_a_mask_stays_as_it_was(crew: Path, backend: str) -> None:
    a = _app(crew, "alpha")
    (a / "app.json").write_text(
        json.dumps({"name": "alpha", "credentialMasks": ["token.json"]}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() not in plan.operator_readonly


@BOTH
def test_a_retained_record_written_beside_the_apps_does_not_unseal_an_app(
    crew: Path, backend: str
) -> None:
    """``apps/.<name>-credential-masks.json`` sits outside the seal: a shell can write it."""
    a = _app(crew, "alpha")
    (crew / "apps" / ".alpha-credential-masks.json").write_text(
        json.dumps({"name": "alpha", "credentialMasks": ["x"]}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly


@BOTH
def test_a_retained_mask_inside_data_keeps_data_writable_and_its_target_masked(
    crew: Path, backend: str
) -> None:
    """A stale or written record seals the app, and its mask leaves ``data/`` writable."""
    a = _app(crew, "alpha")
    (a / "data" / "token.json").write_text("{}", encoding="utf-8")
    (crew / "apps" / ".alpha-credential-masks.json").write_text(
        json.dumps({"name": "alpha", "credentialMasks": ["token.json"]}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert os.path.realpath(a / "data") in plan.operator_writable
    assert plan.refusals == ()
    assert any(m.path.endswith("apps/alpha/data/token.json") for m in plan.masks)


@BOTH
def test_a_retained_read_only_dir_inside_data_keeps_the_rest_of_data_writable(
    crew: Path, backend: str
) -> None:
    """A retained ``agentReadOnlyDirs`` leaf seals only itself, not the app's ``data/``."""
    a = _app(crew, "alpha")
    (a / "data" / "archive").mkdir()
    (crew / "apps" / ".alpha-agent-readonly-dirs.json").write_text(
        json.dumps({"name": "alpha", "agentReadOnlyDirs": ["archive"]}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert os.path.realpath(a / "data") in plan.operator_writable
    assert plan.refusals == ()


@BOTH
def test_an_unreadable_folder_under_apps_does_not_fail_the_spawn(crew: Path, backend: str) -> None:
    """``apps/`` itself is not sealed: a shell's mode-000 folder there is not an app."""
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 folder")
    a = _app(crew, "alpha")
    blocked = crew / "apps" / "zz"
    blocked.mkdir()
    blocked.chmod(0)
    try:
        plan = sandbox._spawn_plan(backend, "standard")
    finally:
        blocked.chmod(0o700)
    assert a.as_posix() in plan.operator_readonly
    assert blocked.as_posix() not in plan.operator_readonly


@BOTH
def test_an_app_without_a_real_data_folder_or_an_app_name_is_not_sealed(
    crew: Path, backend: str
) -> None:
    bare = _app(crew, "bare", data=False)
    linked = _app(crew, "linked", data=False)
    (crew / "elsewhere").mkdir()
    (linked / "data").symlink_to(crew / "elsewhere")
    aside = _app(crew, ".alpha-old")
    backup = _app(crew, "alpha.bak")
    plan = sandbox._spawn_plan(backend, "standard")
    for folder in (bare, linked, aside, backup):
        assert folder.as_posix() not in plan.operator_readonly
    assert plan.refusals == ()


def test_split_own_app_dirs_takes_only_installed_app_folders(crew: Path) -> None:
    from kiro_crew.sandbox_app_seal import split_own_app_dirs

    a = _app(crew, "alpha")
    other = crew / "run" / "t"
    other.mkdir(parents=True)
    own, rest = split_own_app_dirs((str(a), str(a / "data"), str(other), str(crew / "apps"), ""))
    assert own == (str(a),)
    assert rest == (str(a / "data"), str(other), str(crew / "apps"), "")


@BOTH
def test_a_linked_app_folder_does_not_unseal_the_app_it_points_at(crew: Path, backend: str) -> None:
    from kiro_crew.sandbox_app_seal import split_own_app_dirs

    target = _app(crew, "beta")
    link = crew / "apps" / "alpha"
    link.symlink_to(target, target_is_directory=True)
    own, rest = split_own_app_dirs((str(link),))
    assert own == () and rest == (str(link),)
    plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(link),))
    assert target.as_posix() in plan.operator_readonly


def test_guarded_app_names_reads_the_apps_leaves_only() -> None:
    from kiro_crew.sandbox_app_seal import guarded_app_names

    leaves = (
        "apps/a/data",
        "apps/a/data/x",
        "apps/.dev-grants.json",
        "apps/b",
        "run",
        "app-sources",
    )
    assert guarded_app_names(leaves) == {"a"}


@BOTH
def test_an_operator_read_only_rule_over_the_apps_keeps_every_data_folder_read_only(
    crew: Path, backend: str
) -> None:
    """The operator's own entry wins: no automatic ``data/`` exception re-opens it."""
    import json

    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_paths": [str(crew / "apps")]}}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert (a / "data").as_posix() not in plan.operator_writable
    assert (crew / "apps").as_posix() in plan.operator_readonly


@BOTH
def test_a_stale_operator_exception_inside_an_app_does_not_reopen_its_code(
    crew: Path, backend: str
) -> None:
    """Only the operator's own entries can hold the operator's exceptions."""
    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_exceptions": [str(a / "backend")]}}),
        encoding="utf-8",
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert (a / "backend").as_posix() not in plan.operator_writable
    assert (a / "data").as_posix() in plan.operator_writable


@BOTH
def test_an_exception_under_a_refused_operator_rule_does_not_reopen_app_code(
    crew: Path, backend: str
) -> None:
    """``/`` is refused, so it holds no exception, even one the app seal would hold."""
    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps(
            {
                "agent": {
                    "sandbox_readonly_paths": ["/"],
                    "sandbox_readonly_exceptions": [str(a / "backend")],
                }
            }
        ),
        encoding="utf-8",
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert (a / "backend").as_posix() not in plan.operator_writable


@BOTH
def test_an_operator_exception_under_the_operators_own_rule_still_applies(
    crew: Path, backend: str
) -> None:
    """The control: an exception the operator's own entry holds is kept."""
    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps(
            {
                "agent": {
                    "sandbox_readonly_paths": [str(crew / "apps")],
                    "sandbox_readonly_exceptions": [str(a / "backend")],
                }
            }
        ),
        encoding="utf-8",
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert (a / "backend").as_posix() in plan.operator_writable


@BOTH
def test_an_operator_rule_spelled_through_a_link_and_dotdot_keeps_data_read_only(
    crew: Path, backend: str
) -> None:
    """``link/..`` collapses before the link resolves, as the planner probes it."""
    import json

    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    (crew / "deep" / "er").mkdir(parents=True)
    (crew / "link").symlink_to(crew / "deep" / "er", target_is_directory=True)
    spelled = f"{crew}/link/../apps"  # collapses to the real apps folder, resolves elsewhere
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_paths": [spelled]}}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert (a / "data").as_posix() not in plan.operator_writable


@BOTH
def test_a_keep_data_uninstall_leftover_is_not_sealed_as_an_app(crew: Path, backend: str) -> None:
    left = crew / "apps" / "gone"
    (left / "data").mkdir(parents=True)
    plan = sandbox._spawn_plan(backend, "standard")
    assert left.as_posix() not in plan.operator_readonly


@BOTH
def test_an_app_mid_update_without_its_manifest_stays_sealed(crew: Path, backend: str) -> None:
    """``update_app`` moves ``app.json`` out before the new one moves in."""
    a = _app(crew, "alpha")
    (a / "app.json").unlink()
    (_stage(crew) / ".alpha-update-out-1234-0a1b2c3d").mkdir(parents=True)
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert (a / "data").as_posix() in plan.operator_writable


@BOTH
def test_the_update_staging_folder_is_sealed_with_no_update_running(
    crew: Path, backend: str
) -> None:
    """A session started before an update cannot write the trees the update makes later."""
    _app(crew, "alpha")
    plan = sandbox._spawn_plan(backend, "standard")
    assert _stage(crew).is_dir()
    assert _stage(crew).as_posix() in plan.operator_readonly
    assert plan.refusals == ()


@BOTH
def test_mid_update_a_guard_counts_only_from_a_manifest_in_the_staging_folder(
    crew: Path, backend: str
) -> None:
    """The retained record keeps the guard while ``app.json`` is in an update tree."""
    a = _app(crew, "alpha")
    (a / "app.json").unlink()
    declared = json.dumps({"name": "alpha", "credentialMasks": ["token.json"]})
    (crew / "apps" / ".alpha-credential-masks.json").write_text(declared, encoding="utf-8")
    beside = crew / "apps" / ".alpha-update-old-1234-0a1b2c3d"  # a shell can write here
    beside.mkdir()
    (beside / "app.json").write_text(declared, encoding="utf-8")
    staged = _stage(crew) / ".alpha-update-old-1234-0a1b2c3d"
    staged.mkdir(parents=True)
    assert a.as_posix() in sandbox._spawn_plan(backend, "standard").operator_readonly
    (staged / "app.json").write_text(declared, encoding="utf-8")
    # Found on disk only (it may predate the seal, planted by an older version's shell).
    assert a.as_posix() in sandbox._spawn_plan(backend, "standard").operator_readonly
    from kiro_crew.apps.manager_records import _tree_swap

    with _tree_swap("alpha", (staged,)):  # this process's own open update swap made it
        plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() not in plan.operator_readonly, "kept as it is outside an update"
    assert plan.refusals == (), "no data/ exception over the guard was refused"
    assert a.as_posix() in sandbox._spawn_plan(backend, "standard").operator_readonly


@BOTH
def test_a_file_at_the_staging_name_is_kept_and_fails_the_spawn_closed(
    crew: Path, backend: str
) -> None:
    """No session starts without the staging seal; the file is never deleted."""
    from kiro_crew.apps.manager_tree import ensure_update_staging_dir

    _app(crew, "alpha")
    blocker = _stage(crew)
    blocker.write_text("keep me", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        sandbox._spawn_plan(backend, "standard")
    with pytest.raises(NotADirectoryError):
        ensure_update_staging_dir()  # an update refuses the same way
    assert blocker.read_text(encoding="utf-8") == "keep me"


@BOTH
@pytest.mark.parametrize("code", [errno.EROFS, errno.EACCES])
def test_a_read_only_apps_mount_still_seals_the_apps_but_other_errors_fail_closed(
    crew: Path, backend: str, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a read-only mount, where no one can write the staging folder, skips it."""
    from kiro_crew.apps import manager

    alpha = _app(crew, "alpha")

    def _refuse() -> Path:
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(manager, "ensure_update_staging_dir", _refuse)
    if code != errno.EROFS:
        with pytest.raises(OSError):
            sandbox._spawn_plan(backend, "standard")
        return
    plan = sandbox._spawn_plan(backend, "standard")
    assert alpha.as_posix() in plan.operator_readonly
    assert plan.refusals == ()


@BOTH
def test_another_apps_update_tree_does_not_mark_a_leftover_as_installed(
    crew: Path, backend: str
) -> None:
    """``.alpha-update-old-...`` of an app named ``alpha-update-old-2026`` is not alpha's."""
    left = crew / "apps" / "alpha"
    (left / "data").mkdir(parents=True)
    (_stage(crew) / ".alpha-update-old-2026-update-new-1234-0a1b2c3d").mkdir(parents=True)
    plan = sandbox._spawn_plan(backend, "standard")
    assert left.as_posix() not in plan.operator_readonly


def test_a_manifest_back_after_the_update_trees_are_gone_still_seals(
    crew: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look misses ``app.json`` mid-swap; the update ends before the listing."""
    from kiro_crew import sandbox_app_seal

    a = _app(crew, "alpha")
    manifest = a / "app.json"
    looks: list[bool] = []
    real_is_file = Path.is_file

    def is_file(self: Path) -> bool:
        if self == manifest:
            looks.append(True)
            return len(looks) > 1  # missing at the first look only
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", is_file)
    assert sandbox_app_seal._installed(crew / "apps", "alpha")
    assert len(looks) == 2


@BOTH
def test_a_refused_operator_rule_leaves_the_app_sealed_with_its_data_open(
    crew: Path, backend: str
) -> None:
    """``/`` read-only is refused by the plan, so it must not switch the app seal off."""
    import json

    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_paths": ["/"]}}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert (a / "data").as_posix() in plan.operator_writable


def test_a_rule_holding_a_stand_in_root_withholds_no_data_exception(crew: Path) -> None:
    """The namespace plan refuses a rule over its stand-in root, so ``data/`` stays open."""
    from kiro_crew.sandbox_app_seal import app_tree_layer

    a = _app(crew, "alpha")
    rule = str(crew.parent)
    _, open_ = app_tree_layer(frozenset(), (), (rule,), (str(crew),))
    assert str(a / "data") in open_
    _, open_ = app_tree_layer(frozenset(), (), (rule,))
    assert str(a / "data") not in open_


def test_an_unlistable_apps_folder_fails_the_spawn_closed(
    crew: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing error other than "no apps" raises, so the spawn never runs unsealed."""
    _app(crew, "alpha")
    real_scandir = os.scandir
    apps = str(crew / "apps")

    def scandir(path: Any = ".") -> Any:
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == apps:
            raise PermissionError(13, "Permission denied", apps)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(PermissionError):
        sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")


def test_a_rule_on_the_data_folder_itself_adds_no_exception_for_it(crew: Path) -> None:
    """The operator sealed ``data/``: an exception equal to its entry would only be refused."""
    from kiro_crew.sandbox_app_seal import app_tree_layer

    a = _app(crew, "alpha")
    readonly, open_ = app_tree_layer(frozenset(), (), (str(a / "data"),))
    assert str(a) in readonly
    assert open_ == ()
