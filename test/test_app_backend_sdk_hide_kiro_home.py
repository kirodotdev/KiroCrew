"""``hide_kiro_home`` on the backend SDK's sandboxed spawns (seam level 94).

What is pinned: the keyword is published at its level, keyword only with default
``False``, on every name that takes ``hide_data_home``, and is refused without it or when
it is not a bool, before anything is prepared. With it, the planned masks hide kiro-cli's
own folders whole (``~/.kiro``, and the folder ``KIRO_HOME`` names) in a default, a
relocated, a nested and a linked layout, a name kiro-cli adds later included, while the
four governance ceilings of every data home stay readable and nothing else is opened.
A caller path that is, holds or sits in a ceiling is refused with the same message with
or without the keyword; a working directory in kiro-cli's folders outside the app's own
``data_dir`` is refused; a ``KIRO_HOME`` that is or holds the home directory is refused,
and so is a data home reached through a link inside kiro-cli's folder, while a link there
to another folder or to nothing refuses nothing; an absent folder adds nothing. Both backends are handed the folder as one root. In the
launcher's own stages, a ceiling copy below the folder's mask is given its folder in the
stand-in when no window made it, and is restored read-only. On a host with a real
backend, a child reads each ceiling's bytes and opens none for writing, what it creates
stays off the machine, and a second child reads each ceiling's original bytes after the
first changed its own copy.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import inspect
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import pytest
import test_sandbox_launcher_program as launcher_tests

from kiro_crew import sandbox
from kiro_crew import sandbox_launcher_program as launcher
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.backend_sdk import children
from kiro_crew.apps.backend_sdk import data_home_mask as mask_mod
from kiro_crew.apps.backend_sdk import spawn as sdk_spawn
from kiro_crew.apps.context import AppContext
from kiro_crew.config import paths as config_paths
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="no sandbox backend on Windows: every such spawn refuses"
)

#: The App Kit seam level that publishes the keyword.
_LEVEL = 94
APP = "hkh-app"
_SPAWN_NAMES = ("sandboxed_argv", "sandboxed_argv_async", "run_sandboxed", "run_sandboxed_async")
_ALL_NAMES = (*_SPAWN_NAMES, "start_child", "start_sandboxed_child")
#: A security policy the platform context composes from: every SDK name resolves it
#: before it prepares a spawn.
_POLICY = '{"version": 1, "boot": {}}'
#: The three file ceilings, each with bytes that read as the default.
_CEILING_FILES = {
    "security_policy.json": _POLICY,
    "admission_policy.json": "{}",
    "computer_use.json": '{"enabled": false}',
}
#: A file inside the ``profiles`` ceiling; governance reads only its ``.json`` files.
_PROFILES_MARKER = "marker.txt"
#: Names kiro-cli keeps, or may keep, in its folder, and one it does not have yet.
_KIRO_NAMES = (
    "agents",
    "hooks",
    "mates",
    "settings",
    "steering",
    "prompts",
    "skills",
    "powers",
    "specs",
    "workspace-roots",
    "keys",
    "crew-auth-staging",
    "sessions",
    "session-leases",
    "logs",
    "cloud-cache",
    "crew-venv",
    "a-name-kiro-cli-adds-later",
)
_LAYOUTS = ("default", "relocated", "inside", "inside-stale", "linked", "kiro-home")


@dataclass(frozen=True)
class _Layout:
    home: Path
    kiro: Path
    live: Path
    homes: tuple[Path, ...]
    kiro_home: Path | None

    @property
    def data_dir(self) -> Path:
        return self.live / "apps" / APP / "data"

    def ctx(self) -> AppContext:
        return AppContext(name=APP, data_dir=self.data_dir)


def _plant_ceilings(home: Path) -> None:
    (home / "profiles").mkdir(parents=True, exist_ok=True)
    (home / "profiles" / _PROFILES_MARKER).write_text(f"profiles of {home}", encoding="utf-8")
    for leaf, text in _CEILING_FILES.items():
        (home / leaf).write_text(text, encoding="utf-8")


def _plant_kiro_folder(folder: Path) -> None:
    for name in ("agents", "hooks", "settings", "steering"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    (folder / "settings" / "mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    (folder / "agents" / "default.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def make_layout(tmp_path, monkeypatch):
    """Build one data-home layout under a home of its own and point the process at it.

    ``default``: the data home at ``~/.kiro/crew``. ``relocated``: the data home outside
    ``~/.kiro``. ``inside``: a relocated data home inside ``~/.kiro``, and
    ``inside-stale`` the same with a default home left beside it. ``linked``: ``~/.kiro``
    a link to another folder. ``kiro-home``: the default layout with ``KIRO_HOME`` set.
    """

    def make(name: str) -> _Layout:
        home = (tmp_path / "home").resolve()
        home.mkdir()
        kiro = home / ".kiro"
        if name == "linked":
            (home / "real-kiro").mkdir()
            kiro.symlink_to(home / "real-kiro")
        else:
            kiro.mkdir()
        _plant_kiro_folder(kiro)
        if name == "relocated":
            live = home / "srv" / "crew"
        elif name in ("inside", "inside-stale"):
            live = kiro / "other"
        else:
            live = kiro / "crew"
        homes = (live, kiro / "crew") if name == "inside-stale" else (live,)
        for data_home in homes:
            _plant_ceilings(data_home)
        (live / "apps" / APP / "data").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("KIROCREW_HOME", str(live))
        # config_dir() memoizes on the raw string, the floor's reset leaves that entry,
        # and pytest gives a case the tmp_path name of the passed case before it, so
        # without this kiro-home is answered with linked's resolved real-kiro/crew.
        monkeypatch.setattr(config_paths, "_config_dir_memo", None)
        for variable in ("KIRO_HOME", "KIROCREW_APP_NAME", "KIROCREW_APP_DATA_DIR"):
            monkeypatch.delenv(variable, raising=False)
        kiro_home = None
        if name == "kiro-home":
            kiro_home = home / "kh"
            _plant_kiro_folder(kiro_home)
            monkeypatch.setenv("KIRO_HOME", str(kiro_home))
        return _Layout(home, kiro, live, homes, kiro_home)

    return make


class _Prepare:
    """A stand-in chokepoint: records each call and returns a plan with no cleanup."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return (["/bin/wrapped", *args[0]], {"PATH": "/usr/bin"}, None)


class _PrepareAsync(_Prepare):
    async def __call__(self, *args, **kwargs):  # type: ignore[override]
        return super().__call__(*args, **kwargs)


class _Stop(Exception):
    """Raised by a stand-in once it has recorded its arguments."""


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


@pytest.fixture
def chokepoint(monkeypatch):
    """Both chokepoints recorded, the mask reported as applied, no child run."""
    prepare, prepare_async = _Prepare(), _PrepareAsync()
    ran: list[dict] = []

    def run_limited(argv, **kwargs):
        ran.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    async def create(*_argv, **kwargs):
        ran.append(kwargs)
        raise _Stop

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", prepare)
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", prepare_async)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda _mode: True)
    monkeypatch.setattr("kiro_crew.sandbox.run_limited", run_limited)
    monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", create)
    return prepare, prepare_async, ran


def _call(name: str, **options):
    """Run spawn name *name* on ``ls`` with *options*."""
    if name == "sandboxed_argv":
        return sdk.sandboxed_argv(["ls"], **options)
    if name == "run_sandboxed":
        return sdk.run_sandboxed(["ls"], **options)
    if name == "start_child":
        return _run(children.start_child(APP, ["ls"], source="app_context", **options))
    if name == "start_sandboxed_child":
        return _run(sdk.start_sandboxed_child(["ls"], **options))
    return _run(getattr(sdk, name)(["ls"], **options))


def _planned(**options) -> sdk_spawn.SpawnMasks:
    """The masks the real resolution plans for a ``hide_data_home=True`` spawn."""
    return sdk_spawn._resolved_masks((), "standard", False, True, None, None, **options)


# ── the keyword ────────────────────────────────────────────────────────────


def test_the_keyword_is_published_at_its_level_on_every_spawn_name() -> None:
    assert sdk._KEYWORD_LEVELS["hide_kiro_home"] == _LEVEL <= sdk.SDK_LEVEL == APP_SDK_LEVEL
    assert "hide_kiro_home" not in sdk.__all__
    for fn in (
        *(getattr(sdk, name) for name in _SPAWN_NAMES),
        sdk.start_sandboxed_child,
        children.start_child,
    ):
        parameter = inspect.signature(fn).parameters["hide_kiro_home"]
        assert parameter.default is False, fn
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, fn


@pytest.mark.parametrize("name", _ALL_NAMES)
def test_the_keyword_without_hide_data_home_is_refused_before_preparing(
    chokepoint, make_layout, monkeypatch, name
) -> None:
    prepare, prepare_async, ran = chokepoint
    make_layout("default")
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    with pytest.raises(ValueError, match="hide_kiro_home=True needs hide_data_home"):
        _call(name, hide_kiro_home=True)
    assert prepare.calls == prepare_async.calls == ran == []


@pytest.mark.parametrize("value", [1, "yes", None])
@pytest.mark.parametrize("name", _ALL_NAMES)
def test_a_value_that_is_not_a_bool_is_refused_before_preparing(
    chokepoint, make_layout, monkeypatch, name, value
) -> None:
    prepare, prepare_async, ran = chokepoint
    make_layout("default")
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    with pytest.raises(TypeError, match="hide_kiro_home must be a bool"):
        _call(name, hide_data_home=True, hide_kiro_home=value)
    assert prepare.calls == prepare_async.calls == ran == []


def test_false_plans_what_hide_data_home_alone_plans(chokepoint, make_layout) -> None:
    prepare, _, _ = chokepoint
    make_layout("kiro-home")
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=False)
    first, second = prepare.calls
    assert first == second


def test_every_spawn_name_hands_the_folders_to_the_chokepoint(chokepoint, make_layout) -> None:
    prepare, prepare_async, _ = chokepoint
    layout = make_layout("kiro-home")
    options = {"hide_data_home": True, "hide_kiro_home": True}
    sdk.sandboxed_argv(["ls"], **options)
    _run(sdk.sandboxed_argv_async(["ls"], **options))
    sdk.run_sandboxed(["ls"], **options)
    with pytest.raises(_Stop):
        _run(sdk.run_sandboxed_async(["ls"], **options))
    calls = prepare.calls + prepare_async.calls
    assert len(calls) == 4
    folders = {os.path.realpath(layout.kiro), os.path.realpath(str(layout.kiro_home))}
    for _args, kwargs in calls:
        assert folders <= set(kwargs["extra_hidden_dirs"]), kwargs


@pytest.mark.parametrize("name", ["sandboxed_argv", "sandboxed_argv_async"])
def test_the_folders_reach_a_plan_that_keeps_session_services(
    chokepoint, make_layout, name
) -> None:
    prepare, prepare_async, _ = chokepoint
    layout = make_layout("kiro-home")
    _call(name, hide_data_home=True, hide_kiro_home=True, keep_session_services=True)
    ((_args, kwargs),) = prepare.calls + prepare_async.calls
    assert kwargs["keep_session_services"] is True, kwargs
    folders = {os.path.realpath(layout.kiro), os.path.realpath(str(layout.kiro_home))}
    assert folders <= set(kwargs["extra_hidden_dirs"]), kwargs


def test_a_sandboxed_child_hands_the_keyword_to_the_one_resolution(
    make_layout, monkeypatch
) -> None:
    make_layout("default")
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)
    seen: list[object] = []

    async def masks_off_loop(*_args, **kwargs):
        seen.append(kwargs.get("hide_kiro_home"))
        raise _Stop

    monkeypatch.setattr(sdk_spawn, "_masks_off_loop", masks_off_loop)
    with pytest.raises(_Stop):
        _run(
            children.start_child(
                APP, ["ls"], source="app_context", hide_data_home=True, hide_kiro_home=True
            )
        )
    with pytest.raises(_Stop):
        _run(sdk.start_sandboxed_child(["ls"], hide_data_home=True, hide_kiro_home=True))
    assert seen == [True, True]


# ── what is hidden and what stays readable ─────────────────────────────────


@pytest.mark.parametrize("name", _LAYOUTS)
def test_kiro_clis_folders_are_hidden_whole_and_the_ceilings_stay_readable(
    chokepoint, make_layout, name
) -> None:
    layout = make_layout(name)
    masks = _planned(hide_kiro_home=True)
    hidden = set(masks.hidden)
    kiro = os.path.realpath(layout.kiro)
    assert kiro in hidden
    folders = [kiro]
    if layout.kiro_home is not None:
        folders.append(os.path.realpath(layout.kiro_home))
        assert folders[-1] in hidden
    for folder in folders:
        for child in _KIRO_NAMES:
            path = os.path.join(folder, child)
            assert any(sdk_spawn._within(path, entry) for entry in hidden), path
    for data_home in layout.homes:
        real = os.path.realpath(data_home)
        for leaf in _CEILING_FILES:
            assert os.path.join(real, leaf) in masks.expose_files, (data_home, leaf)
        assert os.path.join(real, "profiles") in masks.readonly_windows, data_home
    readable = {os.path.basename(p) for p in (*masks.expose_files, *masks.readonly_windows)}
    assert readable == set(sdk_spawn.READABLE_CEILING_LEAVES)
    assert masks.private_dirs == () and masks.cwd is None


def test_a_name_kiro_cli_adds_later_is_under_the_folders_own_mask(chokepoint, make_layout) -> None:
    layout = make_layout("default")
    later = layout.kiro / "a-file-kiro-cli-adds-later.json"
    later.write_text("{}", encoding="utf-8")
    masks = _planned(hide_kiro_home=True)
    holders = [entry for entry in masks.hidden if sdk_spawn._within(str(later), entry)]
    assert holders == [os.path.realpath(layout.kiro)]


def test_a_kiro_home_the_gateway_refuses_reads_as_the_default_folder(
    chokepoint, make_layout, monkeypatch
) -> None:
    layout = make_layout("default")
    monkeypatch.setenv("KIRO_HOME", "/usr")
    masks = _planned(hide_kiro_home=True)
    assert os.path.realpath(layout.kiro) in masks.hidden
    assert not any(sdk_spawn._within(entry, "/usr") for entry in masks.hidden)


def test_an_absent_folder_adds_nothing(chokepoint, make_layout, monkeypatch) -> None:
    prepare, _, _ = chokepoint
    layout = make_layout("relocated")
    shutil.rmtree(layout.kiro)
    monkeypatch.setenv("KIRO_HOME", str(layout.home / "absent"))
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    alone, with_keyword = prepare.calls
    assert with_keyword == alone
    hidden = with_keyword[1]["extra_hidden_dirs"]
    assert str(layout.kiro) not in hidden and str(layout.home / "absent") not in hidden


@pytest.mark.parametrize("where", ["the-home", "above-the-home"])
def test_a_kiro_home_that_is_or_holds_the_home_directory_is_refused(
    chokepoint, make_layout, monkeypatch, where
) -> None:
    prepare, _, _ = chokepoint
    layout = make_layout("default")
    folder = layout.home if where == "the-home" else layout.home.parent
    monkeypatch.setenv("KIRO_HOME", str(folder))
    # Only the new keyword reads the folder: hide_data_home alone is unaffected.
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert len(prepare.calls) == 1
    with pytest.raises(sdk.SandboxUnavailableError, match="home directory"):
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    assert len(prepare.calls) == 1


@pytest.mark.parametrize(
    ("kirocrew_home", "refused"),
    [
        ("the-relocated-home", True),
        ("unset", True),
        ("the-kirocrew-home-link-in-kiro-folder", True),
        ("a-link-to-that-link", True),
        ("a-kirocrew-home-link-outside-every-root", False),
    ],
)
def test_a_data_home_reached_through_a_link_in_kiro_clis_folder_is_refused_one_outside_plans(
    chokepoint, make_layout, monkeypatch, kirocrew_home, refused
) -> None:
    """``~/.kiro`` a real folder and a link in it to a relocated data home.

    The mask over ``~/.kiro`` drops the link, so in the child the link reaches nothing: the
    launcher's alias check after the masks stops the child for ``~/.kiro/crew``; with
    ``KIROCREW_HOME`` unset the gateway's own spelling of the data home is gone; and with
    ``KIROCREW_HOME`` naming a link that is no default home, ``config_dir()`` returns it
    resolved, so the spelling the child inherits is the one that reaches nothing. That holds
    when ``KIROCREW_HOME`` names another link that leads to the one in ``~/.kiro``, so the
    walk follows each link it meets. The control is a ``KIROCREW_HOME`` link outside every
    root straight to the data home: the child keeps it, so nothing is refused.
    """
    prepare, _, _ = chokepoint
    layout = make_layout("relocated")
    in_kiro = layout.kiro / (
        "crew" if kirocrew_home in ("the-relocated-home", "unset") else "custom-crew"
    )
    in_kiro.symlink_to(layout.live)
    if kirocrew_home == "unset":
        monkeypatch.delenv("KIROCREW_HOME")
        monkeypatch.setattr(config_paths, "_resolve_default_home", lambda: in_kiro)
    elif kirocrew_home == "the-kirocrew-home-link-in-kiro-folder":
        monkeypatch.setenv("KIROCREW_HOME", str(in_kiro))
    elif kirocrew_home == "a-link-to-that-link":
        # Relative, so the walk reads the target from the link's own folder.
        (layout.home / "x").symlink_to(os.path.join(".kiro", "custom-crew"))
        monkeypatch.setenv("KIROCREW_HOME", str(layout.home / "x"))
    elif kirocrew_home == "a-kirocrew-home-link-outside-every-root":
        (layout.home / "y").symlink_to(layout.live)
        monkeypatch.setenv("KIROCREW_HOME", str(layout.home / "y"))
    # Only the new keyword masks ~/.kiro: hide_data_home alone keeps every link and plans.
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert len(prepare.calls) == 1
    if not refused:
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
        assert len(prepare.calls) == 2
        assert os.path.realpath(layout.kiro) in prepare.calls[1][1]["extra_hidden_dirs"]
        return
    with pytest.raises(sdk.SandboxUnavailableError, match="leads to it from inside"):
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    assert len(prepare.calls) == 1


@pytest.mark.parametrize(
    ("link_in", "refused"),
    [("kiro-clis-folder", True), ("a-folder-outside-every-root", False)],
)
def test_a_kirocrew_home_that_climbs_out_of_a_link_is_walked_as_the_kernel_reads_it(
    chokepoint, make_layout, monkeypatch, link_in, refused
) -> None:
    """``KIROCREW_HOME`` written ``<link>/../crew``, the link leading beside the data home.

    The kernel reads the ``..`` from where the link leads, so the name reaches the relocated
    data home. Folded first it reads ``<the link's folder>/crew``: in ``~/.kiro`` that is an
    older default home with ``profiles/`` and no policy, and the link would not be seen.
    In the child the mask over ``~/.kiro`` drops the link, so the name the child inherits
    reaches nothing and nothing is prepared. The control climbs out of a link outside every
    root, which the child keeps, so it plans.
    """
    prepare, _, _ = chokepoint
    layout = make_layout("relocated")
    (layout.live.parent / "sub").mkdir()
    (layout.kiro / "crew" / "profiles").mkdir(parents=True)
    folder = layout.kiro if link_in == "kiro-clis-folder" else layout.home
    (folder / "lnk").symlink_to(layout.live.parent / "sub")
    spelled = os.path.join(str(folder / "lnk"), os.pardir, "crew")
    assert os.path.realpath(spelled) == str(layout.live)
    monkeypatch.setenv("KIROCREW_HOME", spelled)
    # Only the new keyword masks ~/.kiro: hide_data_home alone keeps every link and plans.
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert len(prepare.calls) == 1
    if not refused:
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
        assert len(prepare.calls) == 2
        assert os.path.realpath(layout.kiro) in prepare.calls[1][1]["extra_hidden_dirs"]
        return
    with pytest.raises(sdk.SandboxUnavailableError, match="leads to it from inside"):
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    assert len(prepare.calls) == 1


def test_the_walk_climbs_a_dot_dot_from_where_the_link_leads(tmp_path) -> None:
    """A name ``<root>/lnk/../x`` passes through the link inside the root, so it refuses."""
    base = tmp_path.resolve()
    (base / "elsewhere" / "sub").mkdir(parents=True)
    (base / "root").mkdir()
    (base / "root" / "lnk").symlink_to(base / "elsewhere" / "sub")
    name = os.path.join(str(base / "root" / "lnk"), os.pardir, "x")
    with pytest.raises(sdk.SandboxUnavailableError, match="leads to it from inside"):
        mask_mod._refuse_a_home_link_in_a_root([name], (str(base / "root"),))


def test_kiro_clis_folders_are_the_ones_the_kernel_reaches(tmp_path, monkeypatch) -> None:
    """``HOME`` and ``KIRO_HOME`` written ``<link>/../<name>`` name the folders past the link.

    ``~/.kiro`` is spelled from ``HOME`` as written, so its ``..`` must not be folded before
    the link is read; ``kiro_home()`` returns ``KIRO_HOME`` resolved. The folders a fold
    would name exist too, so a folded answer is seen.
    """
    base = tmp_path.resolve()
    (base / "a" / "b").mkdir(parents=True)
    (base / "lnk").symlink_to(base / "a" / "b")
    for folder in ("a/home/.kiro", "home/.kiro", "a/kh", "kh"):
        (base / folder).mkdir(parents=True)
    monkeypatch.setenv("HOME", os.path.join(str(base / "lnk"), os.pardir, "home"))
    monkeypatch.setenv("KIRO_HOME", os.path.join(str(base / "lnk"), os.pardir, "kh"))
    folders = [os.path.realpath(folder) for folder in mask_mod.kiro_folders()]
    assert folders == [str(base / "a" / "home" / ".kiro"), str(base / "a" / "kh")]


def test_a_default_home_under_a_climbing_home_is_walked_as_the_kernel_reads_it(
    chokepoint, tmp_path, monkeypatch
) -> None:
    """``KIROCREW_HOME`` unset and ``HOME`` written ``<link>/../home``.

    ``config_dir()`` hands the default home back as written, and the kernel reads it
    through the link, where ``~/.kiro/crew`` is a link to a relocated data home. Folded
    first, the name reads a decoy at ``<the link's folder>/home/.kiro/crew``, the default
    home that does resolve to the data home is not a name of it, and the link in
    ``~/.kiro`` is not seen. In the child the mask over ``~/.kiro`` drops that link, so the
    child's own ``config_dir()`` reaches no ceiling, and nothing is prepared.
    """
    prepare, _, _ = chokepoint
    base = tmp_path.resolve()
    (base / "a" / "b").mkdir(parents=True)
    (base / "lnk").symlink_to(base / "a" / "b")
    kiro = base / "a" / "home" / ".kiro"
    _plant_kiro_folder(kiro)
    relocated = base / "a" / "home" / "srv" / "crew"
    _plant_ceilings(relocated)
    (relocated / "apps" / APP / "data").mkdir(parents=True)
    (kiro / "crew").symlink_to(relocated)
    _plant_ceilings(base / "home" / ".kiro" / "crew")
    monkeypatch.setenv("HOME", os.path.join(str(base / "lnk"), os.pardir, "home"))
    for variable in ("KIROCREW_HOME", "KIRO_HOME", "KIROCREW_APP_NAME", "KIROCREW_APP_DATA_DIR"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(config_paths, "_config_dir_memo", None)
    monkeypatch.setattr(config_paths, "_resolved_home", None)
    written = str(config_paths.config_dir())
    assert os.path.realpath(written) == str(relocated)
    assert os.path.abspath(written) != str(relocated)
    # Only the new keyword masks ~/.kiro: hide_data_home alone keeps every link and plans.
    sdk.sandboxed_argv(["ls"], hide_data_home=True)
    assert len(prepare.calls) == 1
    with pytest.raises(sdk.SandboxUnavailableError, match="leads to it from inside"):
        sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    assert len(prepare.calls) == 1


def test_more_links_than_the_cap_on_the_way_to_the_data_home_are_refused(tmp_path) -> None:
    """A chain of links one longer than the cap refuses, as a link loop would; the cap plans."""
    base = tmp_path.resolve()
    elsewhere = (str(base / "elsewhere"),)
    for index in range(mask_mod._MAX_LINK_STEPS + 1):
        (base / f"l{index}").symlink_to(f"l{index + 1}")
    mask_mod._refuse_a_home_link_in_a_root([str(base / "l1")], elsewhere)
    with pytest.raises(sdk.SandboxUnavailableError, match="passes through too many links"):
        mask_mod._refuse_a_home_link_in_a_root([str(base / "l0")], elsewhere)


def test_a_link_that_cannot_be_read_on_the_way_to_the_data_home_is_refused(
    tmp_path, monkeypatch
) -> None:
    """A link whose target cannot be read leaves the path the name takes unknown, so it refuses."""
    base = tmp_path.resolve()
    (base / "a").symlink_to("b")

    def unreadable(path, *args, **kwargs):
        raise PermissionError(errno.EACCES, "denied", path)

    monkeypatch.setattr(mask_mod.os, "readlink", unreadable)
    with pytest.raises(sdk.SandboxUnavailableError, match="could not be read"):
        mask_mod._refuse_a_home_link_in_a_root([str(base / "a")], (str(base / "elsewhere"),))


@pytest.mark.parametrize("target", ["a-link-to-another-folder", "a-dangling-link"])
def test_a_link_in_kiro_clis_folder_that_is_not_the_data_home_plans(
    chokepoint, make_layout, target
) -> None:
    """``~/.kiro/crew`` a link to another folder, or to nothing, beside a relocated data home.

    It is not a name of the live data home, which the child reaches at its own path with
    its ceilings, so the link going with the mask over ``~/.kiro`` refuses nothing.
    """
    prepare, _, _ = chokepoint
    layout = make_layout("relocated")
    elsewhere = layout.home / "elsewhere"
    if target == "a-link-to-another-folder":
        elsewhere.mkdir()
    (layout.kiro / "crew").symlink_to(elsewhere)
    sdk.sandboxed_argv(["ls"], hide_data_home=True, hide_kiro_home=True)
    assert len(prepare.calls) == 1
    hidden = prepare.calls[0][1]["extra_hidden_dirs"]
    assert os.path.realpath(layout.kiro) in hidden


@pytest.mark.parametrize("target", ["kiro-folder", "data-home", "ceiling"])
@pytest.mark.parametrize(
    "options",
    [{}, {"hide_data_home": True}, {"hide_data_home": True, "hide_kiro_home": True}],
    ids=["alone", "with-hide-data-home", "with-hide-kiro-home"],
)
def test_a_caller_path_over_a_ceiling_is_refused_with_the_same_message(
    chokepoint, make_layout, target, options
) -> None:
    prepare, _, _ = chokepoint
    layout = make_layout("default")
    path = {
        "kiro-folder": layout.kiro,
        "data-home": layout.live,
        "ceiling": layout.live / "security_policy.json",
    }[target]
    with pytest.raises(ValueError) as caught:
        sdk.sandboxed_argv(["ls"], extra_hidden_dirs=[path], **options)
    ceiling = sdk_spawn._ceiling_overlap(str(path))
    assert ceiling is not None
    assert str(caught.value) == (
        f"extra_hidden_dirs may not hide {path}: it overlaps {ceiling}, "
        "which the sandbox keeps readable and never writable"
    )
    assert prepare.calls == []


# ── the working directory ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "parts"), [("default", (".kiro", "agents")), ("kiro-home", ("kh", "settings"))]
)
def test_a_cwd_in_kiro_clis_folder_outside_data_dir_is_refused(
    chokepoint, make_layout, name, parts
) -> None:
    prepare, prepare_async, ran = chokepoint
    layout = make_layout(name)
    cwd = layout.home.joinpath(*parts)
    # Without the keyword the folder is outside the data home, so it opens no window.
    sdk.run_sandboxed(["ls"], hide_data_home=layout.ctx(), cwd=cwd)
    assert ran[-1]["cwd"] == os.path.realpath(cwd)
    assert "extra_private_dirs" not in prepare.calls[-1][1]
    prepare.calls.clear()
    ran.clear()
    with pytest.raises(ValueError, match="strictly inside the app's own data_dir"):
        sdk.run_sandboxed(["ls"], hide_data_home=layout.ctx(), hide_kiro_home=True, cwd=cwd)
    with pytest.raises(ValueError, match="strictly inside the app's own data_dir"):
        _run(
            sdk.run_sandboxed_async(
                ["ls"], hide_data_home=layout.ctx(), hide_kiro_home=True, cwd=cwd
            )
        )
    assert prepare.calls == prepare_async.calls == ran == []


def test_a_cwd_inside_the_apps_own_data_dir_keeps_its_window(chokepoint, make_layout) -> None:
    prepare, _, ran = chokepoint
    layout = make_layout("default")
    scratch = layout.data_dir / "scratch"
    scratch.mkdir()
    sdk.run_sandboxed(["ls"], hide_data_home=layout.ctx(), hide_kiro_home=True, cwd=scratch)
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_private_dirs"] == (str(scratch),)
    assert os.path.realpath(layout.kiro) in kwargs["extra_hidden_dirs"]
    assert ran[0]["cwd"] == str(scratch)


# ── both backends are handed the folder as one root ────────────────────────


def test_both_backends_mask_the_folder_and_open_only_the_ceilings(make_layout, monkeypatch) -> None:
    layout = make_layout("default")
    monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)
    options = mask_mod.whole_data_home((), None, None, hide_kiro_home=True).options()
    kiro = os.path.realpath(layout.kiro)
    crew = os.path.realpath(layout.live)
    profiles = os.path.join(crew, "profiles")
    plan = sandbox._spawn_plan("namespace", "standard", **options)
    assert kiro in plan.sensitive_dirs
    assert set(plan.windows) == {profiles}
    assert plan.readonly_windows == (profiles,)
    exposed = {path for path, _name in plan.expose}
    for leaf in _CEILING_FILES:
        assert os.path.join(crew, leaf) in exposed, leaf
    assert not [r for r in plan.refusals if r.kind == "private-window"], plan.refusals
    profile = sandbox._build_seatbelt_profile(
        "standard",
        extra_hidden_dirs=options["extra_hidden_dirs"],
        extra_readonly_windows=options["extra_readonly_windows"],
        extra_expose_files=options["extra_expose_files"],
    )
    root = f"(subpath {json.dumps(kiro)})"
    window = f"(require-not (subpath {json.dumps(profiles)}))"
    lines = [ln.strip() for ln in profile.splitlines()]
    reads = [ln for ln in lines if ln.startswith("(deny file-read*") and root in ln]
    writes = [ln for ln in lines if ln.startswith("(deny file-write*") and root in ln]
    assert len(reads) == 1 and window in reads[0], reads
    for leaf in _CEILING_FILES:
        assert f"(require-not (literal {json.dumps(os.path.join(crew, leaf))}))" in reads[0]
    # Nothing in the folder is writable: the ceilings get no write exception.
    assert len(writes) == 1 and window not in writes[0] and "literal" not in writes[0], writes


# ── the folders a ceiling copy is written in, in the mask's stand-in ───────

#: ``case -> (copies, other file names, windows, folders asked for, folders made)``, every
#: path relative to the mask. "Made" is what no window of the stand-in made already.
_PARENT_CASES = {
    # A relocated data home, and an older default one in kiro-cli's folder that holds a
    # ceiling file and no ``profiles``: no window made ``crew``, so the stand-in is given it.
    "no-window-made-the-folder": (["crew/security_policy.json"], [], [], ["crew"], ["crew"]),
    # The default data home: its ``profiles`` window already made ``crew``, so asking again
    # changes nothing.
    "a-window-made-the-folder": (
        ["crew/security_policy.json", "crew/computer_use.json"],
        [],
        ["crew/profiles"],
        ["crew"],
        [],
    ),
    # A copy directly in the mask, as ``~/.aws/config`` is in ``~/.aws``, needs no folder.
    "the-copy-is-in-the-mask-itself": (["config"], [], [], [], []),
    # A folder is never made where a copy or a file mask goes.
    "a-file-goes-on-the-folder": (["crew/x/security_policy.json"], ["crew"], [], [], []),
}


@pytest.mark.parametrize("case", sorted(_PARENT_CASES))
def test_a_ceiling_copy_below_a_mask_is_given_its_folder_in_the_stand_in(case) -> None:
    copies, file_names, windows, asked_for, made = _PARENT_CASES[case]
    mask = "/home/someone/.kiro"
    absolute = [os.path.join(mask, copy) for copy in copies]
    asked = launcher._exposed_parents_below(
        mask + os.sep, absolute, [*absolute, *(os.path.join(mask, name) for name in file_names)]
    )
    assert asked == asked_for
    by_windows = {
        os.sep.join(window.split(os.sep)[: i + 1])
        for window in windows
        for i in range(window.count(os.sep) + 1)
    }
    assert [folder for folder in asked if folder not in by_windows] == made


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the launcher stages pin with os.O_PATH and mount through /proc/self/fd, "
    "neither of which exists outside Linux",
)
def test_a_ceiling_copy_below_kiro_clis_folder_is_restored_with_no_window_above_it(
    tmp_path,
) -> None:
    """The launcher's own stages, on a data home in kiro-cli's folder with no ``profiles``.

    The copy's folder is made in the folder's stand-in before it is mounted, so the copy
    is restored read-only, and the rest of kiro-cli's folder stays hidden and unchanged.
    """
    kiro = tmp_path / "home" / ".kiro"
    _plant_kiro_folder(kiro)
    policy = kiro / "crew" / "security_policy.json"
    policy.parent.mkdir()
    policy.write_text(_POLICY, encoding="utf-8")
    host_mode = stat.S_IMODE(policy.stat().st_mode)
    libc = launcher_tests.CoveringLibc()
    plan = launcher_tests.payload(
        sensitive_dirs=[str(kiro)], expose_files=[[str(policy), policy.name]]
    )
    run = launcher_tests.launch(tmp_path, plan, libc=libc)
    launcher.preread_exposed_files(run)
    launcher.place_masks(run)

    assert run.masked_names.get(str(kiro)) is not None, "kiro-cli's folder was masked"
    assert sorted(os.listdir(kiro)) == ["crew"]
    assert os.listdir(kiro / "crew") == [policy.name]
    assert policy.read_text(encoding="utf-8") == _POLICY
    assert stat.S_IMODE(policy.stat().st_mode) == 0o444
    (moved,) = libc.aside.values()
    host = Path(moved)
    assert (host / "crew" / policy.name).read_text(encoding="utf-8") == _POLICY
    assert stat.S_IMODE((host / "crew" / policy.name).stat().st_mode) == host_mode
    assert sorted(os.listdir(host)) == ["agents", "crew", "hooks", "settings", "steering"]


# ── a real child under the real backend ────────────────────────────────────

_CHILD = r"""
import hashlib, json, os, sys

spec = json.loads(sys.argv[1])
seen = {"read": {}, "write": {}, "create": {}, "change": {}}


def code(exc):
    return exc.errno if exc.errno is not None else -1


def attempt(action):
    try:
        action()
    except OSError as exc:
        return code(exc)
    return 0


def open_close(path, flags):
    os.close(os.open(path, flags))


def make_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, b"child")
    finally:
        os.close(fd)


def rewrite(path):
    with open(path, "wb") as fh:
        fh.write(b"child")


def replace(path):
    spare = path + ".child"
    make_file(spare)
    os.replace(spare, path)


for label, path in spec["read"].items():
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        seen["read"][label] = {"errno": code(exc)}
    else:
        seen["read"][label] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
for label, path in spec["write"].items():
    seen["write"][label] = {
        "rw": attempt(lambda: open_close(path, os.O_RDWR)),
        "truncate": attempt(lambda: open_close(path, os.O_WRONLY | os.O_TRUNC)),
    }
for label, path in spec["create"].items():
    made = (lambda: os.mkdir(path)) if label.endswith("dir") else (lambda: make_file(path))
    seen["create"][label] = attempt(made)
for label, (how, path) in spec["change"].items():
    if how == "chmod-and-rewrite":
        chmod = attempt(lambda: os.chmod(path, 0o644))
        seen["change"][label] = [chmod, attempt(lambda: rewrite(path))]
    elif how == "unlink":
        seen["change"][label] = [attempt(lambda: os.unlink(path))]
    else:
        seen["change"][label] = [attempt(lambda: replace(path))]
print(json.dumps(seen))
"""


class _Identity(NamedTuple):
    size: int
    sha256: str
    mtime_ns: int
    inode: int


def _identity(path: Path) -> _Identity:
    data = path.read_bytes()
    info = os.stat(path)
    return _Identity(len(data), hashlib.sha256(data).hexdigest(), info.st_mtime_ns, info.st_ino)


def _tree(root: Path, skip: set[str]) -> list[tuple[str, str, int | None]]:
    """``(relative path, mode, size of a file)`` of every entry under *root*, *skip* left out."""
    base = os.path.realpath(root)
    found: list[tuple[str, str, int | None]] = []
    for current, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if os.path.join(current, d) not in skip]
        for name in (*dirs, *files):
            path = os.path.join(current, name)
            info = os.lstat(path)
            size = info.st_size if stat.S_ISREG(info.st_mode) else None
            found.append((os.path.relpath(path, base), stat.filemode(info.st_mode), size))
    return sorted(found)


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


def _child(spec: dict, cwd: Path) -> dict:
    full = {"read": {}, "write": {}, "create": {}, "change": {}, **spec}
    result = sdk.run_sandboxed(
        [sys.executable, "-c", _CHILD, json.dumps(full)],
        hide_data_home=True,
        hide_kiro_home=True,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.xdist_group("hide_kiro_home_real_sandbox")
@pytest.mark.parametrize("name", ["default", "relocated", "inside", "inside-stale", "kiro-home"])
def test_a_real_child_reads_the_ceilings_and_leaves_the_machine_unchanged(
    make_layout, monkeypatch, record_property, name
) -> None:
    layout = make_layout(name)
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    work = layout.home.parent / "work"
    work.mkdir()
    ceilings = {
        f"{index}/{leaf}": data_home / leaf
        for index, data_home in enumerate(layout.homes)
        for leaf in (*_CEILING_FILES, f"profiles/{_PROFILES_MARKER}")
    }
    folders = {"kiro": layout.kiro}
    if layout.kiro_home is not None:
        folders["kh"] = layout.kiro_home
    kept = {f"{key}/settings": folder / "settings" / "mcp.json" for key, folder in folders.items()}
    made = {
        f"{key}/{kind}": folder / f"made-by-the-child-{kind}"
        for key, folder in folders.items()
        for kind in ("file", "dir")
    }
    changes = {
        f"{index}/{leaf}": (how, str(data_home / leaf))
        for index, data_home in enumerate(layout.homes)
        for leaf, how in zip(_CEILING_FILES, ("chmod-and-rewrite", "unlink", "replace"))
    }
    skip = {os.path.realpath(data_home) for data_home in layout.homes}
    sandbox.reset_backend()
    try:
        _require_backend()
        # A spawn first creates, on the machine, the files its seals need: so one runs
        # before the snapshot, and the snapshot shows only what the children leave.
        _child({}, work)
        before = {key: _tree(folder, skip) for key, folder in folders.items()}
        host = {label: _identity(path) for label, path in ceilings.items()}
        first = _child(
            {
                "read": {
                    **{k: str(p) for k, p in ceilings.items()},
                    **{k: str(p) for k, p in kept.items()},
                },
                "write": {k: str(p) for k, p in ceilings.items()},
                "create": {k: str(p) for k, p in made.items()},
                "change": changes,
            },
            work,
        )
        second = _child({"read": {k: str(p) for k, p in ceilings.items()}}, work)
    finally:
        sandbox.reset_backend()
    # What a child does to its own copy is reported, not judged: the copy is its own.
    record_property("changes_to_own_copies", json.dumps(first["change"], sort_keys=True))
    record_property("creates", json.dumps(first["create"], sort_keys=True))
    allowed = {errno.EACCES, errno.EROFS, errno.EPERM}
    for label, path in ceilings.items():
        want = {"size": host[label].size, "sha256": host[label].sha256}
        assert first["read"][label] == want, label
        assert second["read"][label] == want, label
        assert set(first["write"][label].values()) <= allowed, (label, first["write"][label])
        assert _identity(path) == host[label], label
    for label in kept:
        assert "errno" in first["read"][label], (label, first["read"][label])
    for label, path in made.items():
        assert not os.path.lexists(path), label
    assert {key: _tree(folder, skip) for key, folder in folders.items()} == before
