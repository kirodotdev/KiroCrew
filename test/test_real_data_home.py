"""A test helper writes only inside a temporary folder.

The conftest floor holds only in a run that loads it. ``_seed()`` is driven here from a
folder outside the checkout, in a child process with no conftest, whose account home is a
folder under ``tmp_path``. A table then judges one write per row in process, and the scan
below holds every helper to the same call.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest_opt_in import make_escaping_link
from member_essential_context_helpers import env  # noqa: F401 - a fixture
from source_corpus import repo_files, repo_root
from subagent_continuable_helpers import continuation_runtime  # noqa: F401 - a fixture

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

try:
    import pwd
except ImportError:  # Windows
    pwd = None  # type: ignore[assignment]

pytestmark = pytest.mark.xdist_group(name="tree_scan_real_data_home")

_GUARD = "refuse_real_home"

#: Runs outside pytest: the stand-in replaces the account's home, which ``HOME`` cannot move.
#: One child serves both halves: the live home is refused, then an isolated one is written.
_CHILD = """
import os, pathlib, sys, types
try:
    import pwd
    account = types.SimpleNamespace(pw_dir=sys.argv[1])
    pwd.getpwuid = lambda uid: account
except ImportError:
    pass
import member_goals_helpers
assert not [name for name in sys.modules if name.split(".")[-1].startswith("conftest")]
try:
    member_goals_helpers._seed()
except RuntimeError as exc:
    print(exc)
else:
    sys.exit("the live home was written")
os.environ.update(KIROCREW_HOME=sys.argv[2], KIRO_HOME=sys.argv[3])
member_goals_helpers._seed()
"""


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


@pytest.fixture
def account(tmp_path: Path) -> Path:
    """A stand-in for the account's home folder, with a config someone relies on."""
    home = tmp_path / "account"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "crew" / "config.json").write_text('{"agents": {"mine": {}}}\n')
    return home


def test_seed_in_a_plain_script_refuses_the_real_home_and_writes_an_isolated_one(
    tmp_path, account
) -> None:
    outside = tmp_path / "outside"  # the child's temp folder
    crew, kiro = outside / "crew", outside / "kiro"
    for folder in (outside, crew, kiro):
        folder.mkdir()
    probe = outside / "probe.py"
    probe.write_text(_CHILD, encoding="utf-8")
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "LANG")}
    root = repo_root()
    # Importing the product may refresh its own pointer file beside ``.kiro``; no helper does.
    before = _tree(account / ".kiro")
    result = subprocess.run(
        [sys.executable, str(probe), str(account), str(crew), str(kiro)],
        capture_output=True,
        **UTF8_TEXT,
        cwd=outside,
        env={
            **keep,
            "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root / "test"))),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(outside),
            "TEMP": str(outside),
            "TMP": str(outside),
            **dict(zip(("HOMEDRIVE", "HOMEPATH"), os.path.splitdrive(str(account)))),
            "HOME": str(account),
            "USERPROFILE": str(account),
        },
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert _tree(account / ".kiro") == before
    assert result.returncode == 0, result.stderr
    assert "outside the temp folder" in result.stdout, result.stdout
    assert (crew / "config.json").is_file()


# ── the table: one write, one verdict ────────────────────────────────────────


@dataclass
class _Place:
    tmp: Path  # holds only stand-ins, side by side
    temp: Path  # the system temp folder for the test
    home: Path  # HOME and the account's home
    live: Path  # the live data home
    mine: Path  # this session's scratch, below the live data home


@pytest.fixture
def place(tmp_path, monkeypatch) -> _Place:
    """Stand-ins side by side, so a place outside the temp folder is really outside it."""
    import real_data_home

    from kiro_crew.config import paths

    temp, home = tmp_path / "temp", tmp_path / "home"
    live = home / ".kiro" / "crew"
    temp.mkdir()
    (live / "scratch" / "mine").mkdir(parents=True)
    (live / "config.json").write_text('{"agents": {"mine": {}}}\n')
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("KIROCREW_SCRATCH", "KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.delenv(name, raising=False)
    if pwd is not None:
        monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home)))
    monkeypatch.setattr(real_data_home, "_REGISTERED", [])
    monkeypatch.setattr(real_data_home, "_WINDOWS_HOMES", (home,))
    monkeypatch.setattr(paths, "_pinned_homes", {})
    monkeypatch.setattr(paths, "_resolved_home", None)
    return _Place(tmp_path, temp, home, live, live / "scratch" / "mine")


def _link(link: Path, to: Path) -> None:
    """A symlink to the folder *to*, or on Windows a junction, which needs no privilege."""
    if os.name == "nt":
        import _winapi  # type: ignore[import-not-found]

        _winapi.CreateJunction(str(to), str(link))
    else:
        link.symlink_to(to, target_is_directory=True)


#: Row -> whether the guard refuses the write. ``KIROCREW_SCRATCH`` names ``mine`` unless the
#: row sets it; "no permission" rows name the folder in the variable and write inside it.
_ROWS = {
    "a file in the temp folder": False,
    "a file that does not exist yet": False,
    "inside KIROCREW_SCRATCH below the live data home": False,
    "inside a registered folder": False,
    "a config save to the default live home": True,
    "a config save to a live home moved by KIROCREW_HOME": True,
    "the config of a live home moved by KIROCREW_HOME": True,
    "a config save whose backup is a link to the live home": True,
    "the parent of KIROCREW_SCRATCH": True,
    "a sibling of KIROCREW_SCRATCH": True,
    "a link in the temp folder to a live file": True,
    "a file below a linked folder in the temp folder": True,
    "the temp folder itself": True,
    "KIROCREW_SCRATCH unset": True,
    "KIROCREW_SCRATCH empty": True,
    "KIROCREW_SCRATCH a file system root": True,
    "KIROCREW_SCRATCH the home": True,
    "KIROCREW_SCRATCH the shared scratch root": True,
    "KIROCREW_SCRATCH a parent of the account's home": True,
    "KIROCREW_SCRATCH the shared scratch root of a home moved by KIROCREW_HOME": True,
    "KIROCREW_SCRATCH a shared scratch root moved by KIROCREW_SCRATCH_ROOT": True,
    "temp folder empty": True,
    "temp folder a file system root": True,
    "temp folder the home": True,
    "temp folder the shared scratch root": True,
}


def _written(row: str, p: _Place, monkeypatch) -> tuple[Path, ...]:
    """Lay out *row* and return what the helper would write; empty for a config save."""
    import real_data_home

    monkeypatch.setenv("KIROCREW_SCRATCH", str(p.mine))
    monkeypatch.setenv("KIROCREW_SCRATCH_ROOT", str(p.tmp / "shared"))
    moved = p.tmp / "moved" / "crew"
    if "moved by KIROCREW_HOME" in row:
        moved.mkdir(parents=True)
        (moved / "config.json").write_text("{}\n")
        monkeypatch.setenv("KIROCREW_HOME", str(moved))
    if row.startswith(("KIROCREW_SCRATCH ", "temp folder ")):
        named = {
            "unset": None,
            "empty": "",
            "a file system root": Path(p.tmp.anchor),
            "the home": p.home,
            "the shared scratch root": p.live / "scratch",
            "a parent of the account's home": p.tmp,
            "the shared scratch root of a home moved by KIROCREW_HOME": moved / "scratch",
            "a shared scratch root moved by KIROCREW_SCRATCH_ROOT": p.tmp / "shared",
        }[row.removeprefix("KIROCREW_SCRATCH ").removeprefix("temp folder ")]
        if row.startswith("temp folder "):
            monkeypatch.setattr(tempfile, "tempdir", None if named is None else str(named))
            monkeypatch.delenv("KIROCREW_SCRATCH")
        elif named is None:
            monkeypatch.delenv("KIROCREW_SCRATCH")
        else:
            monkeypatch.setenv("KIROCREW_SCRATCH", str(named))
        return (Path(named or p.tmp) / "kc-guard-probe.json",)
    if row == "a file in the temp folder":
        (p.temp / "a.json").write_text("{}")
        return (p.temp / "a.json",)
    if row == "a file that does not exist yet":
        return (p.temp / "new" / "a.json",)
    if row.startswith("inside KIROCREW_SCRATCH"):
        return (p.mine / "a.json",)
    if row == "inside a registered folder":
        return (real_data_home.register(p.tmp / "registered") / "a.json",)
    if row.startswith("a config save"):
        if "backup" in row:
            (p.temp / "crew").mkdir()
            _link(p.temp / "crew" / "config.json.bak", p.live)
            monkeypatch.setenv("KIROCREW_HOME", str(p.temp / "crew"))
        return ()
    if row.startswith("the config of"):
        return (moved / "config.json",)
    if row == "the parent of KIROCREW_SCRATCH":
        return (p.mine.parent / "a.json",)
    if row == "a sibling of KIROCREW_SCRATCH":
        return (p.mine.parent / "other" / "a.json",)
    if row == "a link in the temp folder to a live file":
        (p.live / "secret.py").write_text("")
        return (p.temp / make_escaping_link(p.temp, p.live),)
    if row == "a file below a linked folder in the temp folder":
        _link(p.temp / "crew", p.live)
        return (p.temp / "crew" / "config.json",)
    assert row == "the temp folder itself", row
    return (p.temp,)


@pytest.mark.parametrize(("row", "refused"), list(_ROWS.items()), ids=list(_ROWS))
def test_a_write_is_judged_by_where_it_resolves(place, monkeypatch, row, refused) -> None:
    import real_data_home

    written = _written(row, place, monkeypatch)
    before = _tree(place.home), _tree(place.tmp / "moved")
    if refused:
        with pytest.raises(RuntimeError, match="outside the temp folder"):
            real_data_home.refuse_real_home(*written)
    else:
        real_data_home.refuse_real_home(*written)
    assert (_tree(place.home), _tree(place.tmp / "moved")) == before


@pytest.mark.parametrize(
    ("homes", "root", "folder", "refused"),
    [
        ({"USERPROFILE": "home"}, "scratch", "", True),
        ({"USERPROFILE": "temp/p", "HOMEPATH": "home"}, "scratch", "", True),
        ({"USERPROFILE": "home"}, "registered", "", True),
        ({"USERPROFILE": "home"}, "temp", "", True),
        ({"USERPROFILE": "temp/p", "HOMEPATH": "home"}, "temp", "", True),
        ({}, "scratch", "temp", True),
        ({}, "registered", "temp", True),
        ({}, "temp", "temp", False),
        ({"USERPROFILE": "home"}, "registered", "temp", False),
        ({"USERPROFILE": "temp/p", "HOMEPATH": "home"}, "temp", "temp", False),
    ],
)
def test_without_pwd_the_profile_variables_name_the_account(
    place, monkeypatch, homes, root, folder, refused
) -> None:
    import real_data_home

    monkeypatch.setitem(sys.modules, "pwd", None)
    for name in ("USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.setenv(name, str(place.tmp / homes[name]) if name in homes else "")
    monkeypatch.setattr(real_data_home, "_WINDOWS_HOMES", real_data_home._windows_homes())
    named = place.tmp / folder
    monkeypatch.setenv("USERPROFILE", str(named / "later"))  # a test moves it after the load
    monkeypatch.setattr(tempfile, "tempdir", str(named) if root == "temp" else "")
    monkeypatch.setenv("KIROCREW_SCRATCH", str(named) if root == "scratch" else "")
    if root == "registered":
        real_data_home.register(named)
    with pytest.raises(RuntimeError, match="outside the") if refused else nullcontext():
        real_data_home.refuse_real_home(named / "a.json")


def test_notes_are_not_installed_through_a_linked_folder(place) -> None:
    from adopted_notes_helpers import install_adopted_notes

    _link(place.temp / "crew", place.live)
    before = _tree(place.home)
    with pytest.raises(RuntimeError, match="outside the temp folder"):
        install_adopted_notes(place.temp / "crew")
    assert _tree(place.home) == before


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_notes_create_a_new_data_home_owner_only(place, monkeypatch) -> None:
    from adopted_notes_helpers import install_adopted_notes

    home = place.temp / "new"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    assert install_adopted_notes().is_relative_to(home.resolve())
    assert home.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("fixture", ["continuation_runtime", "env"])
def test_the_home_the_save_writes_is_judged_not_the_one_the_fixture_names(
    request, tmp_path, tmp_path_factory, monkeypatch, fixture
) -> None:
    """The product ignores the first fixture's ``KIROCREW_HOME``; the second leaves it live."""
    import real_data_home

    from kiro_crew.config import paths

    account = tmp_path_factory.mktemp("account")
    live = account / ".kiro" / "crew"
    live.mkdir(parents=True)
    (live / "config.json").write_text("{}\n")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(real_data_home, "_REGISTERED", [])
    monkeypatch.delenv("KIROCREW_SCRATCH", raising=False)
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("USERPROFILE", str(account))
    monkeypatch.setenv("KIROCREW_HOME", str(live))
    monkeypatch.setattr(paths, "_pinned_homes", {})
    monkeypatch.setattr(paths, "_resolved_home", None)
    if fixture == "continuation_runtime":
        monkeypatch.setattr(paths, "_valid_override_home", lambda: None)
    before = _tree(account)
    with pytest.raises(RuntimeError, match="outside the temp folder"):
        request.getfixturevalue(fixture)
    assert _tree(account) == before


@pytest.mark.parametrize(
    "case",
    [
        "relative written",
        "relative registered",
        "registered then linked",
        "KIROCREW_SCRATCH",
        "tempdir",
        "~",
        "memo",
        "memo is scratch",
    ],
)
def test_a_place_is_judged_as_it_is_used(place, monkeypatch, case) -> None:
    """Each place is judged as the write reaches it, not by a later or another reading."""
    import real_data_home

    from kiro_crew.config import paths

    project = place.tmp / "project"  # holds a live data home, outside every permitted root
    (project / "crew").mkdir(parents=True)
    (project / "crew" / "config.json").write_text('{"agents": {"mine": {}}}\n')
    written: tuple[Path, ...] = (project / "crew" / "config.json",)
    monkeypatch.chdir(place.temp)
    if case == "relative written":
        written = (Path("crew") / "config.json",)
    elif case == "relative registered":
        real_data_home.register(Path("."))
    elif case == "registered then linked":
        real_data_home.register(place.tmp / "registered")
        _link(place.tmp / "registered", project)
        written = (place.tmp / "registered" / "crew" / "config.json",)
    elif case == "KIROCREW_SCRATCH":
        monkeypatch.setenv("KIROCREW_SCRATCH", ".")
    elif case == "tempdir":
        monkeypatch.setattr(tempfile, "tempdir", ".")
    elif case == "~":
        monkeypatch.setenv("HOME", str(place.temp / "home"))
        written = (Path("~") / "a.json",)
    else:
        monkeypatch.setattr(paths, "_config_dir_memo", None)
        monkeypatch.setattr(paths, "_override_home_pin", None)
        monkeypatch.setenv("KIROCREW_HOME", "crew")
        monkeypatch.chdir(project)
        paths.config_dir()
        paths._override_home_pin = None  # a reset that leaves the memo
        if case == "memo":
            written = ()
        else:
            monkeypatch.setenv("KIROCREW_SCRATCH", str(project / "crew"))
    monkeypatch.chdir(place.temp if case.startswith("memo") else project)
    with pytest.raises(RuntimeError, match="outside the temp folder"):
        real_data_home.refuse_real_home(*written)


def test_an_absolute_registered_folder_permits_after_a_chdir(place, monkeypatch) -> None:
    import real_data_home

    registered = real_data_home.register(place.tmp / "registered")
    monkeypatch.chdir(place.home)
    real_data_home.refuse_real_home(registered / "a.json")


# ── every writing helper makes the call ──────────────────────────────────────

#: The product's own answers to "where is the live config / agent folder".
_RESOLVERS = frozenset(
    {
        "config_dir",
        "config_path",
        "config_local_path",
        "data_home",
        "kiro_agents_dir",
        "kiro_agents_dir_path",
        "mate_agents_dir",
    }
)
_AGENT_RESOLVERS = frozenset({"kiro_agents_dir", "kiro_agents_dir_path", "mate_agents_dir"})
#: Creates the data home it answers, so the guard comes before it.
_HOME_MAKERS = frozenset({"config_dir", "config_path", "config_local_path", "data_home"})
_WRITES = frozenset({"write_text", "write_bytes", "atomic_write", "dump", "copyfile", "copy2"})
#: Writes the live config whatever its arguments are.
_CONFIG_WRITERS = frozenset({"update_config_locked", "run_config_write", "persist_member_config"})


def _called(node: ast.Call) -> str:
    return getattr(node.func, "attr", None) or getattr(node.func, "id", "")


def _unguarded(source: str) -> Iterator[str]:
    """The top-level functions and methods of *source* that write before the guard, or without it.

    shortcut: one function at a time and the calls named above, so a helper handed a live
    path by its caller, or one that writes through ``open``, is not seen; follow the argument
    when a helper is written that way.
    """
    tree = ast.parse(source)
    saves_config = "KiroCrewConfig" in source
    functions = [
        node
        for top in tree.body
        for node in (top.body if isinstance(top, ast.ClassDef) else [top])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for function in functions:
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        resolves = any(_called(call) in _RESOLVERS for call in calls)
        saves = [
            call.lineno
            for call in calls
            if _called(call) in _CONFIG_WRITERS
            or (saves_config and _called(call) == "save" and not (call.args or call.keywords))
        ]
        writes = saves + [call.lineno for call in calls if resolves and _called(call) in _WRITES]
        guards = [call for call in calls if _called(call) == _GUARD]
        first = min((call.lineno for call in guards), default=None)
        makes = [call.lineno for call in calls if _called(call) in _HOME_MAKERS]
        # The plain call judges a config save only, so a write to a path the helper resolves
        # itself names that path.
        resolved = makes or any(_called(call) in _AGENT_RESOLVERS for call in calls)
        named = any(call.args for call in guards)
        # The product picks the home a save writes, which may not be the one a helper names.
        plain = any(not call.args for call in guards)
        late = first is None or first >= min(writes + makes, default=first)
        if writes and (late or (resolved and not named) or (saves and not plain)):
            yield function.name


def _helper_files() -> list[Path]:
    root = repo_root()
    return [
        path
        for path in repo_files()
        if path.suffix == ".py"
        and not path.name.startswith("test_")
        and (
            path.is_relative_to(root / "test")
            or path.is_relative_to(root / "src" / "kiro_crew" / "testing")
            or (path.is_relative_to(root / "src") and "tests" in path.relative_to(root).parts)
        )
    ]


def test_every_helper_that_writes_config_or_agent_files_calls_the_guard() -> None:
    root = repo_root()
    files = _helper_files()
    assert root / "test" / "member_goals_helpers.py" in files
    missing = [
        f"{path.relative_to(root).as_posix()}::{name}"
        for path in files
        for name in _unguarded(path.read_text(encoding="utf-8"))
    ]
    assert not missing, (
        "these helpers can write this account's real config or agent files; call "
        f"real_data_home.{_GUARD}() before the first write and before config_dir() or "
        "config_path(), with the paths it writes unless "
        f"it only saves the config: {missing}"
    )


def test_the_scan_reads_folder_names_inside_the_checkout_only(monkeypatch, tmp_path) -> None:
    root = tmp_path / "tests" / "checkout"
    product, helper = root / "src" / "a.py", root / "src" / "app" / "tests" / "b.py"
    monkeypatch.setitem(globals(), "repo_root", lambda: root)
    monkeypatch.setitem(globals(), "repo_files", lambda: [product, helper])
    assert _helper_files() == [helper]


@pytest.mark.parametrize(
    "body",
    [
        "cfg = KiroCrewConfig()\n    cfg.save()",
        "config_path().write_text('{}')",
        "(mate_agents_dir() / 'a.json').write_text('{}')",
        "path = paths.kiro_agents_dir() / 'a.json'\n    path.write_bytes(b'{}')",
        "update_config_locked(change)",
        "persist_member_config(cfg, 'writer', create=True)",
    ],
)
def test_the_scan_sees_each_kind_of_write(body: str) -> None:
    guard = f"{_GUARD}()\n    {_GUARD}(target)"
    assert list(_unguarded(f"def helper():\n    {body}\n")) == ["helper"]
    assert list(_unguarded(f"def helper():\n    {guard}\n    {body}\n")) == []
    assert list(_unguarded(f"def helper():\n    {body}\n    {guard}\n")) == ["helper"]


def test_the_scan_wants_the_plain_call_for_a_config_save() -> None:
    body = "cfg = KiroCrewConfig()\n    cfg.save()"
    assert list(_unguarded(f"def helper():\n    {_GUARD}(target)\n    {body}\n")) == ["helper"]


def test_the_scan_wants_the_paths_for_an_agent_folder_write() -> None:
    body = "(mate_agents_dir() / 'a.json').write_text('{}')"
    assert list(_unguarded(f"def helper():\n    {_GUARD}()\n    {body}\n")) == ["helper"]
    assert not list(_unguarded(f"def helper():\n    {_GUARD}()\n    cfg.save()\n"))


def test_the_scan_wants_the_guard_before_the_data_home_is_created() -> None:
    write = "path.write_text('{}')"
    late = f"def helper():\n    path = config_path()\n    {_GUARD}(path)\n    {write}\n"
    start = f"def helper():\n    {_GUARD}()\n    path = config_path()\n"
    assert list(_unguarded(late)) == ["helper"]
    assert list(_unguarded(f"{start}    {write}\n")) == ["helper"]  # the path is not judged
    assert list(_unguarded(f"{start}    {_GUARD}(path)\n    {write}\n")) == []


def test_the_scan_leaves_a_read_and_a_given_folder_alone() -> None:
    assert not list(_unguarded("def read():\n    return config_path().read_text()\n"))
    assert not list(_unguarded("def given(home):\n    (home / 'a').write_text('{}')\n"))
