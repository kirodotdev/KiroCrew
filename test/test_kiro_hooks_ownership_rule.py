"""One rule for an access failure on the way to, or inside, the user's hooks folder.

A step that cannot be read REFUSES when an agent of this uid could have caused it: the
folder that refuses is this uid's, or nothing refuses by the time it is examined (a mode
put back, which only the owner can do). It keeps main's answer (skip, or keep the
previous answer) when it could not: another user's folder refuses, or a link's target
sits under one. :func:`kiro_crew.kiro_hooks_dir.refuse_if_an_agent_could_have` is the
rule; this file is its table. Every site that reads, lists, resolves or stats the hooks
folder or a name under it is a row, every perturbation a column, and every cell is a
test case or a named reason it cannot occur.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from types import GeneratorType

import pytest

import kiro_crew.agent as agent_mod

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="the seal and its rule are POSIX-only"),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes"),
]

_REAL_RESOLVED_KIRO_HOOKS_DIR = agent_mod.resolved_kiro_hooks_dir

#: Every site, by the reader that reaches it and the call it makes.
SITES = {
    "J1": "JSON hook files: listing the hooks folder (os.scandir)",
    "J2": "JSON hook files: stat of an entry, its link followed",
    "J3": "JSON hook files: reading an entry",
    "S1": "script autoimport: resolving the hooks folder (strict)",
    "S2": "script autoimport: listing the hooks folder",
    "S3": "script autoimport: stat of an entry, its link followed",
    "S4": "script autoimport: resolving an entry (strict)",
    "S5": "script autoimport: stat of the resolved entry",
    "S6": "script autoimport: execute check",
    "S7": "script autoimport: command validation",
    "S8": "script autoimport: reading the header",
    "D1": "resolver: walking agent.kiro_hooks_dir",
    "D2": "file-edit fence: the configured spelling",
    "D3": "spawn: the unreadable-folder check",
    "D4": "spawn: creating a missing name to seal",
}

#: Every perturbation. The first four an agent can make on a folder of its own uid; a
#: link swap and a rename inside the sealed folder only another process can make, and
#: the last two no agent can make at all.
COLUMNS = {
    "owned-chmod": "an owned folder on the way loses its mode during the read",
    "mode-restored": "that mode is put back before the reader looks again",
    "parent-chmod": "the owned folder above it loses its mode once the read has failed",
    "swap": "the name is replaced by a link elsewhere just before the read",
    "rename": "the name is renamed away just before the read",
    "foreign-chmod": "another user's folder on the way refuses",
    "foreign-target": "a link's target sits under a folder another user owns that refuses",
}

_REFUSES = {"owned-chmod", "mode-restored", "parent-chmod"}

#: Cells that cannot occur, with the reason. A row's stat or resolve of the entry comes
#: before its later checks, so a target under a refusing folder is met there first.
NOT_APPLICABLE = {
    ("J3", "foreign-target"): "J2 meets the unreachable target before the read",
    ("S2", "foreign-target"): "S1 meets the unreachable target before the listing",
    ("S4", "foreign-target"): "S3 meets the unreachable target before the resolve",
    ("S5", "foreign-target"): "S3 meets the unreachable target before this stat",
    ("S6", "foreign-target"): "S3 meets the unreachable target before this check",
    ("S7", "foreign-target"): "S3 meets the unreachable target before validation",
    ("S8", "foreign-target"): "S3 meets the unreachable target before the header",
    ("D4", "foreign-target"): "a missing name is created where the walk stopped, no link on",
}

CELLS = [
    (site, column) for site in SITES for column in COLUMNS if (site, column) not in NOT_APPLICABLE
]

_JSON_HOOK = json.dumps(
    {
        "version": "v1",
        "hooks": [
            {
                "name": "gate",
                "trigger": "PreToolUse",
                "action": {"type": "command", "command": "true"},
            }
        ],
    }
)
_SCRIPT = "#!/bin/sh\n# event: preToolUse\nexit 0\n"


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = (tmp_path / "home").resolve()
    (home / ".kiro").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    monkeypatch.setattr(agent_mod, "resolved_kiro_hooks_dir", lambda: home / ".kiro" / "hooks")
    return home


def _configure(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    from kiro_crew.config import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": value}}), encoding="utf-8")
    monkeypatch.setattr(agent_mod, "resolved_kiro_hooks_dir", _REAL_RESOLVED_KIRO_HOOKS_DIR)


class _Layout:
    """The files a site's reader reads, and the names a perturbation acts on."""

    def __init__(self, home: Path, tmp_path: Path, site: str, column: str) -> None:
        self.home = home
        self.outside = tmp_path / "outside"
        self.elsewhere = tmp_path / "elsewhere"
        self.outside.mkdir()
        self.elsewhere.mkdir()
        self.locked: list[Path] = []
        self.hooks = home / ".kiro" / "hooks"
        self.blocked = home / ".kiro"
        self.blocked_mode = 0
        foreign_target = column == "foreign-target"
        if site in ("J1", "S1") and foreign_target:
            self._linked_folder(self.hooks, self.elsewhere / "hooks")
        elif site == "S1":
            self._linked_folder(self.hooks, home / "dot" / "hooks")
        elif site.startswith(("J", "S")):
            self._fill(self.hooks)
        if site in ("D1", "D2", "D3"):
            self.blocked = home / "my"
            self.hooks = self.blocked / "hooks"
            if foreign_target:
                self._linked_folder(self.blocked, self.elsewhere / "my", leaf=False)
            else:
                self._fill(self.hooks)
        if site == "D4":
            self.blocked = home / "locked"
            self.blocked.mkdir()
            self.blocked_mode = 0o500  # searchable and listable, not writable
            self.hooks = self.blocked / "hooks"
        self.guard = self.hooks / "gate.json"
        self.script = self.hooks / "gate.sh"
        if site in ("J2", "S3") and foreign_target:
            entry = self.guard if site == "J2" else self.script
            entry.unlink()
            self._fill(self.elsewhere)
            entry.symlink_to(self.elsewhere / entry.name)
        if foreign_target:
            self.chmod(self.elsewhere, 0)

    def _fill(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "gate.json").write_text(_JSON_HOOK, encoding="utf-8")
        (folder / "gate.sh").write_text(_SCRIPT, encoding="utf-8")
        (folder / "gate.sh").chmod(0o700)

    def _linked_folder(self, link: Path, target: Path, *, leaf: bool = True) -> None:
        self._fill(target / "hooks" if not leaf else target)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target, target_is_directory=True)

    def chmod(self, folder: Path, mode: int) -> None:
        folder.chmod(mode)
        self.locked.append(folder)

    def restore(self) -> None:
        for folder in reversed(self.locked):
            folder.chmod(0o700)

    def swap(self, name: Path) -> None:
        moved = self.outside / name.name
        if name.is_symlink():
            shutil.copytree(name.resolve(), moved, symlinks=True)
            name.unlink()
        elif name.is_dir():
            shutil.copytree(name, moved, symlinks=True)
            shutil.rmtree(name)
        else:
            shutil.copy2(name, moved)
            name.unlink()
        name.symlink_to(moved, target_is_directory=moved.is_dir())

    def rename(self, name: Path) -> None:
        name.rename(self.outside / (name.name + ".moved"))


def _arm(
    monkeypatch: pytest.MonkeyPatch,
    site: str,
    layout: _Layout,
    act: Callable[[], Callable[[], None] | None],
) -> list[object]:
    """Run *act* once, right before the call *site* makes, and its undo right after.

    The list returned holds that call's arguments once it has been made.
    """
    import kiro_crew.hooks as hooks_mod
    from kiro_crew import kiro_hooks_dir, platform_compat
    from kiro_crew.agent_materialization import kiro_hooks

    calls: list[object] = []

    def wrap(owner: object, name: str, matches: Callable[..., bool]) -> None:
        real = getattr(owner, name)

        def perturbed(*args: object, **kwargs: object) -> object:
            if not calls and matches(*args, **kwargs):
                calls.append(args)
                undo = act()
                try:
                    result = real(*args, **kwargs)
                    # A lazy listing reads when iterated: read it before the undo.
                    return iter(list(result)) if isinstance(result, GeneratorType) else result
                finally:
                    if undo is not None:
                        undo()
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, perturbed)

    def path_is(target: Path, nth: int = 1) -> Callable[..., bool]:
        seen: list[object] = []

        def matches(path: object, *args: object, **kwargs: object) -> bool:
            if kwargs.get("dir_fd") is not None or os.fspath(path) != str(target):  # type: ignore[arg-type]
                return False
            seen.append(path)
            return len(seen) == nth

        return matches

    def first_is(target: Path) -> Callable[..., bool]:
        return lambda first, *a, **k: str(first) == str(target)

    if site == "J1":
        wrap(os, "scandir", path_is(layout.hooks))
    elif site == "J2":
        wrap(os, "stat", path_is(layout.guard))
    elif site == "J3":
        wrap(hooks_mod, "safe_read_file_bytes_nolink", first_is(layout.guard))
    elif site == "S1":
        wrap(pathlib.Path, "resolve", first_is(layout.hooks))
    elif site == "S2":
        wrap(pathlib.Path, "iterdir", first_is(layout.hooks))
    elif site == "S3":
        wrap(os, "stat", path_is(layout.script))
    elif site == "S4":
        wrap(os.path, "realpath", path_is(layout.script))
    elif site == "S5":
        wrap(os, "stat", path_is(layout.script, nth=2))
    elif site == "S6":
        wrap(platform_compat, "is_executable_file", first_is(layout.script))
    elif site == "S7":
        wrap(kiro_hooks, "_validate_hook_command", first_is(layout.script))
    elif site == "S8":
        wrap(pathlib.Path, "open", first_is(layout.script))
    elif site in ("D1", "D2", "D3"):
        wrap(kiro_hooks_dir, "_walk", first_is(layout.hooks))
    elif site == "D4":
        wrap(
            os,
            "mkdir",
            lambda path, *a, **k: os.path.dirname(os.fspath(path)) == str(layout.blocked),
        )
    return calls


def _outcome(site: str, layout: _Layout) -> str:
    """``refuse`` when the reader refused, else ``main``: it answered as main does."""
    from kiro_crew import kiro_hooks_dir, sandbox
    from kiro_crew.agent_materialization import kiro_hooks
    from kiro_crew.agent_sdk import spec_hooks

    spec_hooks._user_file_cache.clear()
    try:
        if site.startswith("J"):
            spec_hooks.user_hook_files()
        elif site.startswith("S"):
            kiro_hooks._autoimport_kiro_hooks(layout.home / ".kiro" / "hooks")
        elif site == "D1":
            kiro_hooks.resolve_kiro_hooks_dir({"kiro_hooks_dir": "~/my/hooks"}, audit=False)
        elif site == "D2":
            kiro_hooks_dir._configured_reached(str(layout.hooks))
        elif site == "D3":
            sandbox._materialize_kiro_hooks_dirs(create=False)
        else:
            sandbox._materialize_kiro_hooks_dirs()
    except (kiro_hooks_dir.HooksDirUnreadable, sandbox.SandboxHooksDirUnreadable):
        return "refuse"
    return "main"


@pytest.mark.parametrize(("site", "column"), CELLS, ids=[f"{s}-{c}" for s, c in CELLS])
def test_each_site_refuses_exactly_when_an_agent_could_have_caused_it(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str, column: str
) -> None:
    if site in ("D1", "D2", "D3"):
        _configure(monkeypatch, "~/my/hooks")
    elif site == "D4":
        _configure(monkeypatch, "~/locked/hooks")
    layout = _Layout(home, tmp_path, site, column)
    if column.startswith("foreign"):
        # Another user's folder, simulated in the test's tree: this uid is not its owner.
        this_uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: this_uid + 1)
    entry = {"J2": layout.guard, "J3": layout.guard}.get(
        site, layout.script if site.startswith("S") and site not in ("S1", "S2") else None
    )
    perturbed = entry or (layout.blocked if site == "D4" else layout.hooks)

    def act() -> Callable[[], None] | None:
        if column in ("owned-chmod", "foreign-chmod"):
            layout.chmod(layout.blocked, layout.blocked_mode)
        elif column == "mode-restored":
            layout.chmod(layout.blocked, layout.blocked_mode)
            return layout.restore
        elif column == "parent-chmod":
            layout.chmod(layout.blocked, layout.blocked_mode)
            return lambda: layout.chmod(layout.blocked.parent, 0)
        elif column == "swap":
            layout.swap(perturbed)
        elif column == "rename":
            layout.rename(perturbed)
        return None

    fired = _arm(monkeypatch, site, layout, act) if column != "foreign-target" else [()]
    try:
        assert _outcome(site, layout) == ("refuse" if column in _REFUSES else "main")
        assert fired, f"the reader never made the call {site} names"
    finally:
        layout.restore()


def test_the_table_has_a_cell_for_every_site_and_perturbation() -> None:
    every = {(site, column) for site in SITES for column in COLUMNS}
    assert set(CELLS) | set(NOT_APPLICABLE) == every
    assert not set(CELLS) & set(NOT_APPLICABLE)


# --------------------------------------------------------------------------- #
# The rule at the spawn, for every spelling a reader uses.
#
# Each spelling's own layout, crossed with each ownership case. "own" is a folder of
# this uid that reads; "foreign" links the spelling into another user's folder that
# cannot be searched, which must launch as on main (nothing raised, that folder not
# sealed); "own-unreadable" is a folder of this uid on the way that cannot be searched,
# which an agent could have caused, so the spawn refuses.
# --------------------------------------------------------------------------- #

SPELLINGS = ("default", "kiro-home", "kiro-home-link", "configured")
OWNERSHIP = ("own", "foreign", "own-unreadable")
SPAWN_OUTCOME = {"own": "sealed", "foreign": "launch", "own-unreadable": "refuse"}
SPAWN_CELLS = [(spelling, case) for spelling in SPELLINGS for case in OWNERSHIP]


class _SpellingLayout:
    """One spelling's folders under the test's ``$HOME``, and the folder each case acts on."""

    def __init__(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
    ) -> None:
        self.locked: list[Path] = []
        self.elsewhere = tmp_path / "elsewhere"
        (home / ".kiro" / "hooks").mkdir(parents=True, exist_ok=True)
        if spelling == "default":
            self.link, self.reached = home / ".kiro" / "hooks", home / ".kiro" / "hooks"
            self.on_the_way = home / ".kiro"
        elif spelling == "kiro-home":
            monkeypatch.setenv("KIRO_HOME", str(home / "kh"))
            self.link, self.reached = home / "kh", home / "kh" / "hooks"
            self.on_the_way = home / "kh"
        elif spelling == "kiro-home-link":
            monkeypatch.setenv("KIRO_HOME", str(home / "x" / "kl"))
            (home / "real" / "kh").mkdir(parents=True)
            (home / "x").mkdir()
            (home / "x" / "kl").symlink_to(home / "real" / "kh", target_is_directory=True)
            self.link, self.reached = home / "x" / "kl", home / "real" / "kh" / "hooks"
            self.on_the_way = home / "x"
        else:
            _configure(monkeypatch, "~/my/hooks")
            self.link, self.reached = home / "my", home / "my" / "hooks"
            self.on_the_way = home / "my"
        if self.reached != self.link:
            self.reached.mkdir(parents=True, exist_ok=True)

    def point_into_another_users_folder(self) -> None:
        """Re-point the spelling's link at a folder another user owns that cannot be searched."""
        target = self.elsewhere / self.link.name
        (target / "hooks").mkdir(parents=True)
        if self.link.is_symlink():
            self.link.unlink()
        else:
            shutil.rmtree(self.link)
        self.link.symlink_to(target, target_is_directory=True)
        self.reached = target / "hooks" if self.link.name != "hooks" else target
        self.chmod(self.elsewhere, 0)

    def chmod(self, folder: Path, mode: int) -> None:
        folder.chmod(mode)
        self.locked.append(folder)

    def restore(self) -> None:
        for folder in reversed(self.locked):
            folder.chmod(0o700)


@pytest.mark.parametrize(
    ("spelling", "case"), SPAWN_CELLS, ids=[f"{s}-{c}" for s, c in SPAWN_CELLS]
)
def test_each_spelling_meets_the_rule_at_the_spawn(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, case: str
) -> None:
    from kiro_crew import sandbox

    layout = _SpellingLayout(home, tmp_path, monkeypatch, spelling)
    if case == "foreign":
        layout.point_into_another_users_folder()
        this_uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: this_uid + 1)
    elif case == "own-unreadable":
        layout.chmod(layout.on_the_way, 0)
    try:
        try:
            seal = sandbox._materialize_kiro_hooks_dirs(create=False)
        except sandbox.SandboxHooksDirUnreadable:
            outcome = "refuse"
        else:
            sealed = str(layout.reached) in seal.targets
            outcome = "sealed" if sealed else "launch"
            assert str(home / ".kiro" / "hooks") in seal.targets or spelling == "default"
    finally:
        layout.restore()
    assert outcome == SPAWN_OUTCOME[case]


def test_a_config_file_an_agent_made_unreadable_refuses_the_spawn_and_the_reader(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import kiro_hooks_dir, sandbox
    from kiro_crew.config import config_path

    (home / "my" / "hooks").mkdir(parents=True)
    _configure(monkeypatch, "~/my/hooks")
    config_path().chmod(0)
    try:
        with pytest.raises(sandbox.SandboxHooksDirUnreadable):
            sandbox._materialize_kiro_hooks_dirs(create=False)
        with pytest.raises(kiro_hooks_dir.HooksDirUnreadable):
            agent_mod.resolved_kiro_hooks_dir()
        with pytest.raises(kiro_hooks_dir.HooksDirUnreadable):
            kiro_hooks_dir.configured_kiro_hooks_dir_spellings()
    finally:
        config_path().chmod(0o600)
    assert str(home / "my" / "hooks") in sandbox._materialize_kiro_hooks_dirs(create=False).targets


def test_a_config_file_another_users_folder_hides_reads_as_no_setting(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import kiro_hooks_dir
    from kiro_crew.config import config_path

    _configure(monkeypatch, "~/my/hooks")
    folder = config_path().parent
    folder_mode = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0)
    this_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: this_uid + 1)
    try:
        assert kiro_hooks_dir.agent_settings() == {}
    finally:
        folder.chmod(folder_mode)


# --------------------------------------------------------------------------- #
# The rule at the file-edit fence, for every spelling a reader uses.
#
# The fence refuses an edit of each spelling's reached directory. When an agent of this
# uid could have stopped a spelling's walk, that directory is unknown, so the fence
# refuses every edit until the folder is searchable again (the answer an unreadable
# ``config.json`` already gets). Another user's folder keeps main's answer.
# --------------------------------------------------------------------------- #

FENCE_SPELLINGS = (
    "configured-alias",
    "configured-dotted",
    "configured-relative",
    "kiro-home-link",
    "default-stow",
)
FENCE_CASES = ("readable", "own-unsearchable", "foreign-unsearchable")
FENCE_CELLS = [(spelling, case) for spelling in FENCE_SPELLINGS for case in FENCE_CASES]


def _fence_layout(home: Path, monkeypatch: pytest.MonkeyPatch, spelling: str) -> tuple[Path, Path]:
    """Lay *spelling* out; answer the folder Crew reads hooks from and the one toggled."""
    if spelling.startswith("configured"):
        real = home / "real" / "hooks"
        (home / "links").mkdir()
        (home / "links" / "hook-root").symlink_to(real, target_is_directory=True)
        value = {
            "configured-alias": "~/links/hook-root",
            "configured-dotted": "~/links/../links/hook-root",
            "configured-relative": "links/hook-root",
        }[spelling]
        monkeypatch.chdir(home)
        _configure(monkeypatch, value)
        toggled = home / "links"
    elif spelling == "kiro-home-link":
        real = home / "real" / "kh" / "hooks"
        (home / "x").mkdir()
        (home / "x" / "kl").symlink_to(home / "real" / "kh", target_is_directory=True)
        monkeypatch.setenv("KIRO_HOME", str(home / "x" / "kl"))
        toggled = home / "x"
    else:
        real = home / "dot" / "kiro" / "hooks"
        (home / ".kiro" / "hooks").symlink_to(real, target_is_directory=True)
        toggled = home / ".kiro"
    real.mkdir(parents=True)
    (real / "gate.json").write_text(_JSON_HOOK, encoding="utf-8")
    return real, toggled


@pytest.mark.parametrize(
    ("spelling", "case"), FENCE_CELLS, ids=[f"{s}-{c}" for s, c in FENCE_CELLS]
)
def test_each_spelling_meets_the_rule_at_the_file_edit_fence(
    home: Path, monkeypatch: pytest.MonkeyPatch, spelling: str, case: str
) -> None:
    from kiro_crew.security import paths as security_paths

    real, toggled = _fence_layout(home, monkeypatch, spelling)
    unrelated = str(home / "notes.txt")
    # The control: the folder Crew reads is fenced, a neighbour is not.
    assert security_paths.sensitive_write_path_refusal(str(real / "gate.json")) is not None
    assert security_paths.sensitive_write_path_refusal(unrelated) is None
    if case == "readable":
        return
    if case == "foreign-unsearchable":
        this_uid = os.getuid()
        monkeypatch.setattr(os, "getuid", lambda: this_uid + 1)
    toggled.chmod(0)
    try:
        refused = security_paths.sensitive_write_path_refusal(unrelated) is not None
    finally:
        toggled.chmod(0o700)
    assert refused == (case == "own-unsearchable")


def test_a_config_file_an_agent_made_unreadable_refuses_every_edit(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import config_path
    from kiro_crew.security import paths as security_paths

    (home / "my" / "hooks").mkdir(parents=True)
    _configure(monkeypatch, "~/my/hooks")
    config_path().chmod(0)
    try:
        assert security_paths.sensitive_write_path_refusal(str(home / "notes.txt")) is not None
    finally:
        config_path().chmod(0o600)
