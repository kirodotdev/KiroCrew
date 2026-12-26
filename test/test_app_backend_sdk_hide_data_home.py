"""``hide_data_home`` on the backend SDK's sandboxed spawns (seam level 71).

What is pinned: the keyword hides every root of the data home after the caller's own
paths and the level-21 secrets, keeps exactly the four governance ceilings readable
(the files as exposed copies, ``profiles`` as a read-only window) and nothing writable
but one window, the child's working directory, and only when that resolves strictly
inside the calling app's own ``data_dir``. Every other working directory in the data
home, a ``..``, a link out of ``data_dir``, another app's directory, a protected leaf's
subtree, a context that is not the app's own and a directory swapped between the check
and the start are refused before anything runs, on every spawn name. Both backends are
handed the same subtree (the namespace plan and the Seatbelt profile text), and on a
host with a real backend a child in the exempt directory writes there and reads no
masked sibling, no chat and no ceiling it could change.
"""

from __future__ import annotations

import asyncio
import errno
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import children
from kiro_crew.apps.backend_sdk import data_home_mask as mask_mod
from kiro_crew.apps.backend_sdk import spawn as sdk_spawn
from kiro_crew.apps.context import AppContext
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="no sandbox backend on Windows: every such spawn refuses"
)

APP = "hdh-app"
OTHER = "hdh-other"
_SPAWN_NAMES = ("sandboxed_argv", "sandboxed_argv_async", "run_sandboxed", "run_sandboxed_async")
_SRC = Path(kiro_crew.__file__).resolve().parent
#: A security policy the platform context composes from: every SDK name resolves it
#: before it prepares a spawn, and a malformed one refuses the spawn.
_POLICY = '{"version": 1, "boot": {}}'


class _Prepare:
    """A stand-in chokepoint: records each call, runs *on_call*, returns *cleanup*."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []
        self.on_call = lambda: None
        self.cleanup: str | None = None

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        self.on_call()
        return (["/bin/wrapped", *args[0]], {"PATH": "/usr/bin"}, self.cleanup)


class _PrepareAsync(_Prepare):
    async def __call__(self, *args, **kwargs):  # type: ignore[override]
        return super().__call__(*args, **kwargs)


class _Stop(Exception):
    """Raised by a stand-in process start once it has recorded its arguments."""


class _Rebound:
    """A stand-in for a module, bound in the module under test alone."""

    def __init__(self, real: object, **overrides: object) -> None:
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


@pytest.fixture
def crew(tmp_path, monkeypatch) -> Path:
    """A data home of its own at ``~/.kiro/crew``, with two apps' data directories."""
    home = (tmp_path / "home").resolve()
    data_home = home / ".kiro" / "crew"
    for name in (APP, OTHER, "meetings"):
        (data_home / "apps" / name / "data").mkdir(parents=True)
    (data_home / "sessions").mkdir()
    (data_home / "profiles").mkdir()
    (data_home / "security_policy.json").write_text(_POLICY, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)
    return data_home


def _ctx(crew: Path, name: str = APP) -> AppContext:
    return AppContext(name=name, data_dir=crew / "apps" / name / "data")


def _scratch(crew: Path, name: str = APP) -> Path:
    scratch = crew / "apps" / name / "data" / "scratch"
    scratch.mkdir(exist_ok=True)
    return scratch


@pytest.fixture
def chokepoint(monkeypatch, crew):
    """Both chokepoints recorded, the mask reported as applied, no child run."""
    prepare, prepare_async = _Prepare(), _PrepareAsync()
    asked: list[str] = []
    ran: list[dict] = []

    def applies(mode):
        asked.append(mode)
        return True

    def run_limited(argv, **kwargs):
        ran.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    async def create(*_argv, **kwargs):
        ran.append(kwargs)
        raise _Stop

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", prepare)
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", prepare_async)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", applies)
    monkeypatch.setattr("kiro_crew.sandbox.run_limited", run_limited)
    monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", create)
    return prepare, prepare_async, asked, ran


def _spawn_with_cwd(name: str, cwd, data_home, **options):
    """Run spawn name *name* with *cwd*; ``("ran", kwargs)`` or the raised exception."""
    if name == "run_sandboxed":
        sdk.run_sandboxed(["tool"], hide_data_home=data_home, cwd=cwd, **options)
    elif name == "run_sandboxed_async":
        with pytest.raises(_Stop):
            _run(sdk.run_sandboxed_async(["tool"], hide_data_home=data_home, cwd=cwd, **options))
    else:
        _run(
            children.start_child(
                APP, ["tool"], source="app_context", hide_data_home=data_home, cwd=cwd, **options
            )
        )


_CWD_NAMES = ("run_sandboxed", "run_sandboxed_async", "start_child")


# ── the keyword ────────────────────────────────────────────────────────────


def test_the_keyword_is_a_level_seventy_one_keyword_on_every_spawn_name() -> None:
    assert sdk._KEYWORD_LEVELS["hide_data_home"] == 71 <= sdk.SDK_LEVEL
    assert "hide_data_home" not in sdk.__all__
    for fn in (
        *(getattr(sdk, name) for name in _SPAWN_NAMES),
        sdk.start_sandboxed_child,
        children.start_child,
    ):
        parameter = inspect.signature(fn).parameters["hide_data_home"]
        assert parameter.default is False, fn
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, fn


@pytest.mark.parametrize(
    "knob", ["extra_visible_dirs", "extra_private_dirs", "extra_readonly_windows", "exempt_dirs"]
)
def test_no_name_offers_a_list_that_opens_a_window(knob) -> None:
    for fn in (*(getattr(sdk, name) for name in _SPAWN_NAMES), sdk.start_sandboxed_child):
        assert knob not in inspect.signature(fn).parameters, fn


def test_off_leaves_the_chokepoint_call_unchanged(chokepoint) -> None:
    prepare, _, asked, _ = chokepoint
    sdk.sandboxed_argv(["ls"], hide_data_home=False)
    assert prepare.calls == [((["ls"], "standard"), {"env": None, "strip_python_env": False})]
    assert asked == []


@pytest.mark.parametrize("value", [1, "yes", None, object()])
def test_a_value_that_is_neither_a_bool_nor_a_context_is_refused(chokepoint, value) -> None:
    prepare, _, _, _ = chokepoint
    with pytest.raises(TypeError):
        sdk.sandboxed_argv(["ls"], hide_data_home=value)
    assert prepare.calls == []


def test_the_pin_tool_holds_an_app_that_passes_it_at_level_seventy_one(
    monkeypatch, tmp_path
) -> None:
    import importlib.util

    from builtin_adoption_helpers import NAME, repository_manifest, write_tree

    path = _SRC.parents[1] / "scripts" / "adoption_pin.py"
    spec = importlib.util.spec_from_file_location("adoption_pin_tool", path)
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "adoption_pin_tool", tool)
    spec.loader.exec_module(tool)
    source = (
        "from kiro_crew.apps import backend_sdk\n"
        "backend_sdk.run_sandboxed(['x'], hide_data_home=True, cwd='scratch')\n"
    )
    tree = write_tree(tmp_path / "tree", repository_manifest(), {"backend/_host.py": source})
    uses = tool._seam_level_uses(tree)
    seam = f"{sdk.__name__}.hide_data_home"
    assert uses[seam] == 71
    refusal = tool._sdk_level_refusal(NAME, 70, uses)
    assert refusal is not None and "--min-sdk-level 71" in refusal and seam in refusal
    assert tool._sdk_level_refusal(NAME, 71, uses) is None


# ── what is hidden and what stays readable ─────────────────────────────────


def test_the_whole_data_home_is_hidden_after_the_secrets(chokepoint, crew) -> None:
    prepare, _, asked, _ = chokepoint
    sdk.sandboxed_argv(["ls"], mode="strict", hide_data_home=True)
    ((args, kwargs),) = prepare.calls
    assert args == (["ls"], "strict")
    hidden = kwargs["extra_hidden_dirs"]
    assert hidden[-1] == str(crew)
    assert set(sdk_spawn._data_home_secret_dirs()) <= set(hidden)
    assert "extra_private_dirs" not in kwargs, "no working directory, so nothing writable"
    assert asked == ["strict"]


def test_at_the_install_tier_the_mask_is_judged_and_carried_at_that_tier(
    chokepoint, crew, monkeypatch
) -> None:
    prepare, prepare_async, asked, _ = chokepoint
    monkeypatch.setattr(sdk_spawn, "_install_tier", lambda: "cc")
    scratch = _scratch(crew)
    install = sdk.INSTALL_SANDBOX_MODE
    sdk.sandboxed_argv(["ls"], mode=install, hide_data_home=True)
    _run(sdk.sandboxed_argv_async(["ls"], mode=install, hide_data_home=True))
    sdk.run_sandboxed(["ls"], mode=install, hide_data_home=_ctx(crew), cwd=scratch)
    with pytest.raises(_Stop):
        _run(sdk.run_sandboxed_async(["ls"], mode=install, hide_data_home=_ctx(crew), cwd=scratch))
    calls = prepare.calls + prepare_async.calls
    assert [args[1] for args, _kwargs in calls] == ["cc"] * 4
    assert all(kwargs["extra_hidden_dirs"][-1] == str(crew) for _args, kwargs in calls)
    # The sync calls first (sandboxed_argv, run_sandboxed), then the async ones.
    assert [kwargs.get("extra_private_dirs") for _args, kwargs in calls] == [
        None,
        (str(scratch),),
        None,
        (str(scratch),),
    ]
    assert set(asked) == {"cc"}


def test_every_leaf_but_the_four_ceilings_is_under_the_mask(chokepoint, crew) -> None:
    prepare, _, _, _ = chokepoint
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    ((_args, kwargs),) = prepare.calls
    roots = [h for h in kwargs["extra_hidden_dirs"] if h == str(crew)]
    leaves = (
        *sandbox._CREW_HIDDEN_LEAVES,
        *sandbox._CREW_SANDBOX_VISIBLE_LEAVES,
        *sandbox._CREW_READONLY_LEAVES,
    )
    for leaf in leaves:
        path = os.path.join(str(crew), leaf)
        assert any(sdk_spawn._within(path, root) for root in roots), leaf
    readable = {
        os.path.basename(p)
        for p in (*kwargs["extra_expose_files"], *kwargs["extra_readonly_windows"])
    }
    assert readable == set(sdk_spawn.READABLE_CEILING_LEAVES)
    assert kwargs["extra_readonly_windows"] == (str(crew / "profiles"),)
    profiles = os.lstat(crew / "profiles")
    assert kwargs["extra_private_dir_ids"] == (
        (str(crew / "profiles"), profiles.st_dev, profiles.st_ino),
    )
    assert "extra_private_dirs" not in kwargs


def test_a_relocated_and_a_default_data_home_are_both_hidden(
    chokepoint, crew, tmp_path, monkeypatch
) -> None:
    prepare, _, _, _ = chokepoint
    relocated = (tmp_path / "relocated").resolve()
    (relocated / "apps").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(relocated))
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    ((_args, kwargs),) = prepare.calls
    assert {str(relocated), str(crew)} <= set(kwargs["extra_hidden_dirs"])
    for home in (relocated, crew):
        for leaf in ("security_policy.json", "admission_policy.json", "computer_use.json"):
            assert str(home / leaf) in kwargs["extra_expose_files"], (home, leaf)
        assert str(home / "profiles") in kwargs["extra_readonly_windows"], home


def test_a_default_home_that_shares_the_live_homes_identity_is_still_masked(
    chokepoint, crew, tmp_path, monkeypatch
) -> None:
    """A bind mount of the live home at a default path has the live home's identity.

    A list deduplicated by directory identity (``_masked_crew_home_roots``) keeps one of
    the two paths, as it does for that mount; the mask must still cover both.
    """
    prepare, _, _, _ = chokepoint
    relocated = (tmp_path / "relocated").resolve()
    (relocated / "apps").mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(relocated))
    monkeypatch.setattr("kiro_crew.sandbox._masked_crew_home_roots", lambda: [str(relocated)])
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    ((_args, kwargs),) = prepare.calls
    assert {str(relocated), str(crew)} <= set(kwargs["extra_hidden_dirs"])


def test_a_host_that_cannot_carry_the_mask_refuses_before_preparing(
    chokepoint, crew, monkeypatch
) -> None:
    prepare, prepare_async, _, ran = chokepoint
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda _mode: False)
    scratch = _scratch(crew)
    with pytest.raises(sdk.SandboxUnavailableError):
        sdk.sandboxed_argv(["ls"], hide_data_home=True)
    with pytest.raises(sdk.SandboxUnavailableError):
        sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew), cwd=scratch)
    with pytest.raises(sdk.SandboxUnavailableError):
        _run(sdk.run_sandboxed_async(["ls"], hide_data_home=_ctx(crew), cwd=scratch))
    assert prepare.calls == prepare_async.calls == ran == []


def test_a_data_home_folded_onto_a_link_is_refused(chokepoint, crew, monkeypatch) -> None:
    prepare, _, _, _ = chokepoint
    link = crew.parent / "crew-link"
    link.symlink_to(crew)
    monkeypatch.setattr(
        "kiro_crew.sandbox._crew_home_alias_roots", lambda: ((str(crew), str(link), 0, 0),)
    )
    with pytest.raises(sdk.SandboxUnavailableError):
        sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert prepare.calls == []


def test_a_ceiling_that_is_not_a_plain_file_is_refused(chokepoint, crew) -> None:
    prepare, _, _, _ = chokepoint
    (crew / "computer_use.json").symlink_to(crew / "security_policy.json")
    with pytest.raises(sdk.SandboxUnavailableError):
        sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert prepare.calls == []


# ── the working directory ──────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["run_sandboxed", "run_sandboxed_async"])
def test_a_cwd_inside_the_apps_own_data_dir_is_the_one_window(
    chokepoint, crew, tmp_path, name
) -> None:
    prepare, prepare_async, _, ran = chokepoint
    scratch = _scratch(crew)
    # Named through a link outside the data home: the resolved path is what is used.
    alias = tmp_path / "alias"
    alias.symlink_to(scratch)
    _spawn_with_cwd(name, alias, _ctx(crew))
    ((_args, kwargs),) = prepare.calls or prepare_async.calls
    assert ran[0]["cwd"] == str(scratch)
    info = os.lstat(scratch)
    assert kwargs["extra_private_dirs"] == (str(scratch),)
    assert (str(scratch), info.st_dev, info.st_ino) in kwargs["extra_private_dir_ids"]
    assert str(scratch) not in kwargs["extra_readonly_windows"]
    assert kwargs["extra_hidden_dirs"][-1] == str(crew)


def test_a_sandboxed_childs_masks_are_judged_for_the_app_that_starts_it(chokepoint, crew) -> None:
    scratch = _scratch(crew)
    masks = _run(sdk_spawn._masks_off_loop((), "standard", False, True, scratch, app_name=APP))
    assert masks.cwd == str(scratch) and masks.private_dirs == (str(scratch),)
    with pytest.raises(ValueError):
        _run(sdk_spawn._masks_off_loop((), "standard", False, True, scratch, app_name=OTHER))


def test_true_names_the_app_the_gateway_spawned_this_backend_for(
    chokepoint, crew, monkeypatch
) -> None:
    prepare, _, _, ran = chokepoint
    scratch = _scratch(crew)
    with pytest.raises(ValueError, match="calling app"):
        sdk.run_sandboxed(["ls"], hide_data_home=True, cwd=scratch)
    assert prepare.calls == []
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    sdk.run_sandboxed(["ls"], hide_data_home=True, cwd=scratch)
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_private_dirs"] == (str(scratch),)
    assert ran[0]["cwd"] == str(scratch)


def test_a_cwd_outside_the_data_home_opens_no_window(chokepoint, crew, tmp_path) -> None:
    prepare, _, _, ran = chokepoint
    outside = tmp_path / "outside"
    outside.mkdir()
    sdk.run_sandboxed(["ls"], hide_data_home=True, cwd=outside)
    ((_args, kwargs),) = prepare.calls
    assert "extra_private_dirs" not in kwargs
    assert kwargs["extra_hidden_dirs"][-1] == str(crew)
    assert ran[0]["cwd"] == str(outside.resolve())


def _refused_cwds(crew: Path, tmp_path: Path) -> dict[str, Path | str]:
    data = crew / "apps" / APP / "data"
    other = _scratch(crew, OTHER)
    escape = data / "escape"
    escape.symlink_to(other)
    file_cwd = data / "notes.txt"
    file_cwd.write_text("x", encoding="utf-8")
    inbound = tmp_path / "inbound"
    inbound.symlink_to(other)
    return {
        "the-data-dir-itself": data,
        "dot-dot": str(_scratch(crew)) + os.sep + ".." + os.sep + "scratch",
        "symlink-escape": escape,
        "another-apps-data-dir": other,
        "a-link-into-another-apps-data-dir": inbound,
        "the-data-home": crew,
        "a-chat-folder": crew / "sessions",
        "a-ceiling": crew / "profiles",
        "the-apps-folder": crew / "apps",
        "an-ancestor": crew / "apps" / APP,
        "not-a-directory": file_cwd,
        "missing": data / "missing",
    }


@pytest.mark.parametrize("name", _CWD_NAMES)
@pytest.mark.parametrize(
    "case",
    [
        "the-data-dir-itself",
        "dot-dot",
        "symlink-escape",
        "another-apps-data-dir",
        "a-link-into-another-apps-data-dir",
        "the-data-home",
        "a-chat-folder",
        "a-ceiling",
        "the-apps-folder",
        "an-ancestor",
        "not-a-directory",
        "missing",
    ],
)
def test_a_cwd_the_exemption_does_not_cover_refuses_before_preparing(
    chokepoint, crew, tmp_path, name, case
) -> None:
    prepare, prepare_async, _, ran = chokepoint
    cwd = _refused_cwds(crew, tmp_path)[case]
    with pytest.raises(ValueError):
        _spawn_with_cwd(name, cwd, _ctx(crew))
    assert prepare.calls == prepare_async.calls == ran == []


def test_another_apps_context_or_a_forged_data_dir_is_refused(chokepoint, crew, tmp_path) -> None:
    prepare, prepare_async, _, ran = chokepoint
    scratch = _scratch(crew)
    forged = AppContext(name=APP, data_dir=crew / "apps" / OTHER / "data")
    with pytest.raises(ValueError, match="data_dir"):
        sdk.run_sandboxed(["ls"], hide_data_home=forged, cwd=scratch)
    # The context is checked with no working directory, or one outside the data home.
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="data_dir"):
        sdk.sandboxed_argv(["ls"], hide_data_home=forged)
    with pytest.raises(ValueError, match="data_dir"):
        sdk.run_sandboxed(["ls"], hide_data_home=forged, cwd=outside)
    with pytest.raises(ValueError, match="data_dir"):
        _run(sdk.run_sandboxed_async(["ls"], hide_data_home=forged, cwd=outside))
    with pytest.raises(ValueError, match="another app"):
        _run(
            children.start_child(
                APP, ["ls"], source="app_context", hide_data_home=_ctx(crew, OTHER), cwd=scratch
            )
        )
    assert prepare.calls == prepare_async.calls == ran == []


@pytest.mark.parametrize(
    ("app", "leaf"),
    [
        # A core HIDDEN leaf inside an app's data directory.
        ("meetings", ("edits",)),
        ("meetings", ("edits", "draft")),
    ],
)
def test_a_cwd_in_a_hidden_leaf_is_refused(chokepoint, crew, app, leaf) -> None:
    prepare, _, _, _ = chokepoint
    cwd = crew / "apps" / app / "data" / Path(*leaf)
    cwd.mkdir(parents=True)
    with pytest.raises(ValueError, match="hidden or read-only"):
        sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew, app), cwd=cwd)
    assert prepare.calls == []


@pytest.mark.parametrize("declared", ["_app_declared_leaves", "_app_declared_readonly_leaves"])
@pytest.mark.parametrize("held", [False, True])
def test_a_cwd_that_holds_or_sits_in_a_declared_mask_is_refused(
    chokepoint, crew, monkeypatch, declared, held
) -> None:
    prepare, _, _, _ = chokepoint
    work = _scratch(crew)
    leaf = f"apps/{APP}/data/scratch/kept"
    (work / "kept").mkdir()
    monkeypatch.setattr(f"kiro_crew.sandbox.{declared}", lambda: (leaf,))
    cwd = work if held else work / "kept"
    with pytest.raises(ValueError, match="hidden or read-only"):
        sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew), cwd=cwd)
    assert prepare.calls == []


def _fold_case_under(monkeypatch, root: Path) -> None:
    """Model a case-insensitive filesystem (APFS, ext4 casefold) under *root* only.

    The model of ``test_sandbox_argv_launcher_plan``'s case-alias tests: name lookup
    folds case for ``stat`` and ``lstat``, and ``realpath`` keeps the spelling it was
    given, because it walks with ``lstat``. A symlink cannot stand in for the alias
    (``realpath`` resolves it to the protected name, which the name check refuses) and
    Linux has no directory hard links. Every path outside *root*, and every path that
    exists as spelled, goes to the real call.
    """
    real = {"stat": os.stat, "lstat": os.lstat}
    prefix = str(root) + os.sep

    def fold(path: str) -> str | None:
        resolved = str(root)
        for part in os.path.relpath(path, resolved).split(os.sep):
            try:
                entries = os.listdir(resolved)
            except OSError:
                return None
            match = next((e for e in entries if e.lower() == part.lower()), None)
            if match is None:
                return None
            resolved = os.path.join(resolved, match)
        return resolved

    def folding(name: str):
        def fake(path, *args, **kwargs):
            try:
                return real[name](path, *args, **kwargs)
            except FileNotFoundError:
                spelling = os.fspath(path) if isinstance(path, (str, os.PathLike)) else None
                folded = (
                    fold(spelling)
                    if isinstance(spelling, str) and spelling.startswith(prefix)
                    else None
                )
                if folded is None:
                    raise
                return real[name](folded, *args, **kwargs)

        return fake

    monkeypatch.setattr(os, "stat", folding("stat"))
    monkeypatch.setattr(os, "lstat", folding("lstat"))


@pytest.mark.parametrize(
    ("declared", "cwd_parts"),
    [
        # The window is the protected leaf under another case.
        (None, ("EDITS",)),
        # The window sits in the protected leaf, named in another case.
        (None, ("Edits", "draft")),
        # The window holds a declared mask, named in another case.
        ("scratch/kept", ("SCRATCH",)),
    ],
    ids=["is-the-leaf", "sits-in-the-leaf", "holds-a-declared-mask"],
)
def test_a_case_alias_of_a_protected_path_is_refused_before_preparing(
    chokepoint, crew, monkeypatch, declared, cwd_parts
) -> None:
    prepare, _, _, ran = chokepoint
    data = crew / "apps" / "meetings" / "data"
    (data / "edits" / "draft").mkdir(parents=True)
    (data / "scratch" / "kept").mkdir(parents=True)
    if declared is not None:
        monkeypatch.setattr(
            "kiro_crew.sandbox._app_declared_leaves", lambda: (f"apps/meetings/data/{declared}",)
        )
    cwd = data / Path(*cwd_parts)
    _fold_case_under(monkeypatch, crew)
    assert os.lstat(cwd).st_ino == os.lstat(data / Path(*cwd_parts).as_posix().lower()).st_ino
    with pytest.raises(ValueError, match="hidden or read-only"):
        sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew, "meetings"), cwd=cwd)
    assert prepare.calls == ran == []


def test_a_case_alias_of_an_unprotected_folder_still_opens_its_window(
    chokepoint, crew, monkeypatch
) -> None:
    prepare, _, _, ran = chokepoint
    scratch = _scratch(crew)
    _fold_case_under(monkeypatch, crew)
    alias = scratch.parent / "SCRATCH"
    sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew), cwd=alias)
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_private_dirs"] == (str(alias),)
    assert ran[0]["cwd"] == str(alias)


def test_a_cwd_that_holds_a_path_the_caller_hides_is_refused(chokepoint, crew) -> None:
    prepare, _, _, _ = chokepoint
    work = _scratch(crew)
    with pytest.raises(ValueError, match="hidden or read-only"):
        sdk.run_sandboxed(
            ["ls"], hide_data_home=_ctx(crew), cwd=work, extra_hidden_dirs=[work / "private"]
        )
    assert prepare.calls == []


# ── no swap between the check and the start ─────────────────────────────────


def _swap(path: Path):
    def swap() -> None:
        path.rename(path.with_name(path.name + "-moved"))
        path.mkdir()

    return swap


def _remove(path: Path):
    return lambda: path.rmdir()


@pytest.mark.parametrize("change", [_swap, _remove], ids=["swapped", "removed"])
def test_a_cwd_changed_after_the_check_refuses_the_run(chokepoint, crew, tmp_path, change) -> None:
    prepare, prepare_async, _, ran = chokepoint
    cleanup = tmp_path / "launcher.py"
    for name in ("run_sandboxed", "run_sandboxed_async"):
        scratch = _scratch(crew)
        cleanup.write_text("", encoding="utf-8")
        for stub in (prepare, prepare_async):
            stub.on_call, stub.cleanup = change(scratch), str(cleanup)
        with pytest.raises(ValueError):
            if name == "run_sandboxed":
                sdk.run_sandboxed(["ls"], hide_data_home=_ctx(crew), cwd=scratch)
            else:
                _run(sdk.run_sandboxed_async(["ls"], hide_data_home=_ctx(crew), cwd=scratch))
        assert ran == [], name
        assert not cleanup.exists(), name
        for moved in scratch.parent.glob("scratch-moved"):
            moved.rmdir()
        if scratch.exists():
            scratch.rmdir()


def test_a_sandboxed_childs_cwd_swapped_after_the_check_starts_nothing(crew, monkeypatch) -> None:
    scratch = _scratch(crew)
    prepare, created = _PrepareAsync(), []
    prepare.on_call = _swap(scratch)

    async def create(*argv, **kwargs):
        created.append(kwargs)
        raise _Stop

    monkeypatch.setattr(
        children,
        "sandbox",
        _Rebound(sandbox, sandboxed_spawn_argv_async=prepare, create_subprocess_limited=create),
    )
    masks = mask_mod.whole_data_home((), scratch, (APP, None))
    with pytest.raises(ValueError, match="replaced"):
        _run(
            children._launch(
                APP,
                ["tool"],
                mode="standard",
                env={},
                strip_python_env=False,
                cwd=None,
                masks=masks,
                merge_stderr=False,
                has_input=False,
                stop_grace=0,
                source="app_context",
            )
        )
    assert created == []


def test_a_sandboxed_child_starts_in_the_resolved_cwd(crew, tmp_path, monkeypatch) -> None:
    scratch = _scratch(crew)
    alias = tmp_path / "alias"
    alias.symlink_to(scratch)
    prepare, created = _PrepareAsync(), []

    async def create(*argv, **kwargs):
        created.append(kwargs)
        raise _Stop

    monkeypatch.setattr(
        children,
        "sandbox",
        _Rebound(sandbox, sandboxed_spawn_argv_async=prepare, create_subprocess_limited=create),
    )
    masks = mask_mod.whole_data_home((), alias, (APP, None))
    with pytest.raises(_Stop):
        _run(
            children._launch(
                APP,
                ["tool"],
                mode="standard",
                env={},
                strip_python_env=False,
                cwd=str(alias),
                masks=masks,
                merge_stderr=False,
                has_input=False,
                stop_grace=0,
                source="app_context",
            )
        )
    assert created[0]["cwd"] == str(scratch)
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_private_dirs"] == (str(scratch),)


# ── both backends are handed the same subtree ──────────────────────────────


@pytest.fixture
def planned(crew, monkeypatch):
    monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)
    scratch = _scratch(crew)
    (scratch.parent / "sibling").mkdir()
    masks = mask_mod.whole_data_home((), scratch, (APP, None))
    return crew, scratch, masks


def test_the_namespace_plan_masks_the_root_and_opens_only_the_window(planned) -> None:
    crew, scratch, masks = planned
    options = masks.options()
    plan = sandbox._spawn_plan(
        "namespace",
        "standard",
        extra_hidden_dirs=options["extra_hidden_dirs"],
        extra_private_dirs=options["extra_private_dirs"],
        extra_private_dir_ids=options["extra_private_dir_ids"],
        extra_readonly_windows=options["extra_readonly_windows"],
        extra_expose_files=options["extra_expose_files"],
    )
    assert str(crew) in plan.sensitive_dirs
    assert set(plan.windows) == {str(scratch), str(crew / "profiles")}
    assert plan.readonly_windows == (str(crew / "profiles"),)
    info = os.lstat(scratch)
    assert plan.identities.private_dir_ids[str(scratch)] == (info.st_dev, info.st_ino)
    exposed = {path for path, _name in plan.expose}
    for leaf in ("security_policy.json", "admission_policy.json", "computer_use.json"):
        assert str(crew / leaf) in exposed, leaf
    assert not [r for r in plan.refusals if r.kind == "private-window"], plan.refusals
    # The window's own sibling and every ancestor below the root are not windows.
    for path in (scratch.parent / "sibling", scratch.parent, crew / "apps" / APP, crew / "apps"):
        assert str(path) not in plan.windows


def test_the_seatbelt_profile_denies_the_root_but_the_window_and_the_ceilings(planned) -> None:
    crew, scratch, masks = planned
    options = masks.options()
    profile = sandbox._build_seatbelt_profile(
        "standard",
        extra_hidden_dirs=options["extra_hidden_dirs"],
        extra_private_dirs=options["extra_private_dirs"],
        extra_readonly_windows=options["extra_readonly_windows"],
        extra_expose_files=options["extra_expose_files"],
    )
    root = f"(subpath {json.dumps(str(crew))})"
    window = f"(require-not (subpath {json.dumps(str(scratch))}))"
    profiles = f"(require-not (subpath {json.dumps(str(crew / 'profiles'))}))"
    lines = profile.splitlines()
    reads = [ln.strip() for ln in lines if ln.strip().startswith("(deny file-read*") and root in ln]
    writes = [
        ln.strip() for ln in lines if ln.strip().startswith("(deny file-write*") and root in ln
    ]
    assert len(reads) == 1 and window in reads[0] and profiles in reads[0], reads
    for leaf in ("security_policy.json", "admission_policy.json", "computer_use.json"):
        assert f"(require-not (literal {json.dumps(str(crew / leaf))}))" in reads[0], leaf
    assert len(writes) == 1 and window in writes[0], writes
    # The ceilings get no write exception: the root's write deny still covers them.
    assert profiles not in writes[0]
    assert "literal" not in writes[0]
    assert not any(json.dumps(str(scratch.parent / "sibling")) in ln for ln in lines)


# ── a real child under the real backend ────────────────────────────────────

_CHILD = r"""
import json, os, sys
own, sibling, session, ceiling = sys.argv[1:5]
seen = {"cwd": os.getcwd()}
def read(name, path):
    try:
        with open(path, encoding="utf-8") as fh:
            seen[name] = {"read": fh.read()}
    except OSError as exc:
        seen[name] = {"errno": exc.errno}
def write(name, path):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("child")
        seen[name] = {"wrote": True}
    except OSError as exc:
        seen[name] = {"errno": exc.errno}
read("own", os.path.join(own, "kept.txt"))
write("own_write", os.path.join(own, "made.txt"))
read("sibling", os.path.join(sibling, "secret.txt"))
read("session", session)
read("ceiling", ceiling)
write("ceiling_write", ceiling)
print(json.dumps(seen))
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


@pytest.mark.xdist_group("hide_data_home_real_sandbox")
def test_a_real_child_keeps_its_cwd_and_reaches_nothing_else(crew, monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    sandbox.reset_backend()
    try:
        _require_backend()
        own = _scratch(crew)
        (own / "kept.txt").write_text("kept", encoding="utf-8")
        sibling = own.parent / "sibling"
        sibling.mkdir()
        (sibling / "secret.txt").write_text("sibling", encoding="utf-8")
        session = crew / "sessions" / "chat.jsonl"
        session.write_text("chat", encoding="utf-8")
        ceiling = crew / "security_policy.json"
        result = sdk.run_sandboxed(
            [sys.executable, "-c", _CHILD, str(own), str(sibling), str(session), str(ceiling)],
            hide_data_home=_ctx(crew),
            cwd=own,
            capture_output=True,
            text=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
    finally:
        sandbox.reset_backend()
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen["cwd"] == str(own)
    assert seen["own"] == {"read": "kept"}
    assert seen["own_write"] == {"wrote": True}
    assert (own / "made.txt").read_text(encoding="utf-8") == "child"
    assert "errno" in seen["sibling"], seen["sibling"]
    assert "errno" in seen["session"], seen["session"]
    assert seen["ceiling"] == {"read": _POLICY}
    assert seen["ceiling_write"].get("errno") in (errno.EACCES, errno.EPERM, errno.EROFS)
    assert ceiling.read_text(encoding="utf-8") == _POLICY
