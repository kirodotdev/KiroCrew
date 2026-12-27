"""A test helper writes only inside a temporary folder.

The conftest floor holds only in a run that loads it. ``_seed()`` is driven here from a
folder outside the checkout, in a child process with no conftest, whose account home is a
folder under ``tmp_path``. A table then judges one write per row in process, and the scan
below holds every helper to the same call.
"""

from __future__ import annotations

import ast
import json
import os
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, nullcontext, suppress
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

#: The one child process every case below runs in, outside pytest. Each request names a script,
#: its arguments, folder and environment, and the stand-in for the account's home, which
#: ``HOME`` cannot move. The product and test modules a case loaded are dropped after it, so
#: the next case loads them under its own environment.
_SERVER = """
import contextlib, io, json, os, runpy, sys, tempfile, traceback, types
try:
    import pwd
except ImportError:
    pwd = None
ours = tuple(os.path.join(os.path.realpath(sys.argv[1]), name, "") for name in ("src", "test"))
answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
os.dup2(2, 1)
path = list(sys.path)
for line in sys.stdin:
    case = json.loads(line)
    os.environ.clear()
    os.environ.update(case["env"])
    os.chdir(case["cwd"])
    tempfile.tempdir = None
    if pwd:
        pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_dir=case["account"])
    sys.argv, sys.path[:] = case["argv"], path
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            runpy.run_path(sys.argv[0], run_name="__main__")
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
            if code and not isinstance(exc.code, int):
                print(exc.code, file=sys.stderr)
        except BaseException:
            code = 1
            traceback.print_exc()
    for name, module in list(sys.modules.items()):
        if os.path.realpath(getattr(module, "__file__", None) or "").startswith(ours):
            del sys.modules[name]
    os.chdir(os.path.dirname(sys.executable))
    print(json.dumps([code, out.getvalue(), err.getvalue()]), file=answers, flush=True)
"""

#: One case serves both halves: the live home is refused, then an isolated one is written.
_SEED_TWICE = """
import os, sys
import member_goals_helpers
assert not [name for name in sys.modules if name.split(".")[-1].startswith("conftest")]
try:
    member_goals_helpers._seed()
except RuntimeError as exc:
    print(exc)
else:
    sys.exit("the live home was written")
os.environ.update(KIROCREW_HOME=sys.argv[1], KIRO_HOME=sys.argv[2])
member_goals_helpers._seed()
"""


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


_PROBES = "test/real_adapters/harness_probe"


@pytest.fixture(scope="module")
def child(tmp_path_factory) -> Iterator[Callable[..., subprocess.CompletedProcess[str]]]:
    """Runs a script in the module's one child: ``child(argv, cwd, temp, account, home, crew)``,
    with *temp* as the only temp folder."""
    root, own = repo_root(), tmp_path_factory.mktemp("child")
    base = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "LANG")}
    paths = (root / "src", root / "test", root / _PROBES)
    base["PYTHONPATH"] = os.pathsep.join(map(str, paths))
    base["PYTHONDONTWRITEBYTECODE"] = "1"
    answers: queue.Queue[str] = queue.Queue()
    with (own / "stderr.log").open("w+", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-c", _SERVER, str(root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            **UTF8_TEXT,
            cwd=own,
            env={**base, "HOME": str(own), "USERPROFILE": str(own)},
        )
        assert process.stdin and process.stdout

        def read() -> None:
            for line in process.stdout:
                answers.put(line)
            answers.put("")  # the child is gone

        reader = threading.Thread(target=read, daemon=True)
        reader.start()

        def run(argv, cwd, temp, account, home, crew, **extra):
            case_env = {
                **base,
                **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temp)),
                "USERPROFILE": str(account),
                "HOME": str(home),
                **({"KIROCREW_HOME": str(crew)} if crew else {}),
                **extra,
            }
            case = {"argv": argv, "cwd": str(cwd), "env": case_env, "account": str(account)}
            try:
                print(json.dumps(case), file=process.stdin, flush=True)
                answer = answers.get(timeout=FALLBACK_TIMEOUT_SECS)
            except (OSError, queue.Empty):  # OSError: an earlier case ended the child
                process.kill()
                answer = ""
            said = (own / "stderr.log").read_text(encoding="utf-8", errors="replace")
            assert answer, f"the child gave no answer for {argv}: {said}"
            return subprocess.CompletedProcess(argv, *json.loads(answer))

        try:
            yield run
        finally:
            with suppress(OSError):
                process.stdin.close()
            try:
                process.wait(timeout=FALLBACK_TIMEOUT_SECS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=FALLBACK_TIMEOUT_SECS)
            reader.join(timeout=FALLBACK_TIMEOUT_SECS)
            process.stdout.close()


@pytest.fixture
def account(tmp_path: Path) -> Path:
    """A stand-in for the account's home folder, with a config someone relies on."""
    home = tmp_path / "account"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "crew" / "config.json").write_text('{"agents": {"mine": {}}}\n')
    return home


def test_seed_in_a_plain_script_refuses_the_real_home_and_writes_an_isolated_one(
    tmp_path, account, child
) -> None:
    outside = tmp_path / "outside"  # the case's temp folder
    crew, kiro = outside / "crew", outside / "kiro"
    for folder in (outside, crew, kiro):
        folder.mkdir()
    probe = outside / "probe.py"
    probe.write_text(_SEED_TWICE, encoding="utf-8")
    drive = dict(zip(("HOMEDRIVE", "HOMEPATH"), os.path.splitdrive(str(account))))
    # Importing the product may refresh its own pointer file beside ``.kiro``; no helper does.
    before = _tree(account / ".kiro")
    argv = [str(probe), str(crew), str(kiro)]
    result = child(argv, outside, outside, account, account, None, **drive)
    assert _tree(account / ".kiro") == before
    assert result.returncode == 0, result.stderr
    assert "outside the temp folder" in result.stdout, result.stdout
    assert (crew / "config.json").is_file()


# ── scripts that take the folder they write under ────────────────────────────

#: Script -> its arguments after the root.
_ROOTED_SCRIPTS = {
    f"{_PROBES}/drive.py": (),
    f"{_PROBES}/harness_smoke.py": (),
    f"{_PROBES}/permission_probe.py": (),
    "test/codex_nested_sandbox/driver.py": ("no-pair", "off", "yes", "direct"),
}
_SEED_ALL = """
import drive
drive.refuse_a_real_home()
drive.write_spec()
drive.seed_decoys()
drive.seed_providers(1)
print(*(path.relative_to(drive.ROOT).as_posix() for path in drive.SEEDED), sep="\\n")
"""


@pytest.fixture
def lived_in(account) -> Path:
    """*account* with the agent files and harness settings a script would replace."""
    for name in (".kiro/agents/kirocrew.json", ".kiro/settings/mcp.json", ".codex/config.toml"):
        (account / name).parent.mkdir(parents=True, exist_ok=True)
        (account / name).write_text("mine\n")
    return account


@pytest.mark.parametrize("script", _ROOTED_SCRIPTS)
@pytest.mark.parametrize("root", ["the home", "a folder of the home", "a folder of links"])
def test_a_rooted_script_stops_before_it_writes_a_real_home(
    tmp_path, lived_in, child, script, root
) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    cwd, home, crew = lived_in, lived_in, lived_in / ".kiro" / "crew"
    if root == "a folder of the home":
        cwd = lived_in / "probe"
        cwd.mkdir()
    elif root == "a folder of links":
        cwd, home, crew = temp, temp / "home", temp / "crew"
        home.mkdir()
        for name in (".kiro", ".codex"):
            _link(home / name, lived_in / name)
    before = _tree(lived_in), _tree(temp)
    argv = [str(repo_root() / script)]
    if script.startswith(_PROBES):
        argv.append("claude")
    result = child([*argv, ".", *_ROOTED_SCRIPTS[script]], cwd, temp, lived_in, home, crew)
    assert (_tree(lived_in), _tree(temp)) == before
    assert result.returncode != 0
    refusal = "leads outside the root" if root == "a folder of links" else "not inside the root"
    assert refusal in result.stderr, result.stderr


@pytest.mark.parametrize("mapped", [None, "home", "../elsewhere/home", "/"])
def test_a_root_that_holds_the_home_is_refused_and_a_fresh_one_is_not(
    place, monkeypatch, mapped
) -> None:
    """*mapped* is the Windows home drive and path: the profile, a network home or a drive
    root. The run's ``USERPROFILE`` is in its root, and is not the account's home."""
    import real_data_home

    root = place.tmp / "root"
    if mapped is not None:
        monkeypatch.setitem(sys.modules, "pwd", None)
        monkeypatch.setattr(real_data_home, "_account_profile", lambda: str(place.home))
        monkeypatch.setenv("HOMEDRIVE", "")
        monkeypatch.setenv("HOMEPATH", str(place.tmp / mapped))
        monkeypatch.setenv("USERPROFILE", str(root / "home"))
        _read_windows_homes(monkeypatch)
    monkeypatch.setenv("KIROCREW_HOME", str(place.live))
    with pytest.raises(RuntimeError, match="is a real home or holds one"):
        real_data_home.refuse_outside_root(place.tmp, place.home / ".claude.json")
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("KIROCREW_HOME", str(root / "crew"))
    real_data_home.refuse_outside_root(root, root / "home" / ".claude.json")


@pytest.mark.skipif(os.name != "nt", reason="the Windows account's profile folder")
def test_the_account_profile_is_not_read_from_the_environment(tmp_path, monkeypatch) -> None:
    import real_data_home

    before = real_data_home._account_profile()
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert Path(before).is_dir() and Path(before) != tmp_path
    assert real_data_home._account_profile() == before


def test_the_probe_seeds_a_fresh_root_and_names_every_file_it_seeds(
    tmp_path, account, child
) -> None:
    """The root is not in the temp folder: a run's own ``TMPDIR`` is inside its root."""
    root = tmp_path / "root"
    for name in ("home", "crew", "tmp"):
        (root / name).mkdir(parents=True)
    script = tmp_path / "seed_all.py"
    script.write_text(_SEED_ALL, encoding="utf-8")
    argv = [str(script), "claude", str(root)]
    result = child(argv, root, root / "tmp", account, root / "home", root / "crew")
    assert result.returncode == 0, result.stderr
    written = {name for name, content in _tree(root).items() if content is not None}
    assert written == set(result.stdout.split())


@pytest.mark.parametrize(
    ("link", "sessions", "messages", "refused"),
    [
        ("chat-90001-1796000000.jsonl", 1, 1, False),
        ("chat-90001-1796000000.jsonl", 2, 0, False),
        ("chat-90001-1796000000.jsonl", 2, 1, True),
        ("archive", 0, 1, False),
        ("archive", 1, 1, True),
        ("archive/.rotated", 1, 1, True),
        (".msg-count", 1, 1, True),
    ],
)
def test_the_bench_seeder_checks_only_the_places_it_writes(
    tmp_path, account, child, link, sessions, messages, refused
) -> None:
    """*link*, below the transcripts, leads out of the temp folder. A long transcript's rows
    move to ``archive``, and ``.rotated`` in it keeps their record;
    ``.msg-count`` keeps message counts."""
    temp = tmp_path / "temp"
    crew = temp / "crew"
    (crew / "sessions").mkdir(parents=True)
    (crew / "memory_stores" / "store").mkdir(parents=True)
    with closing(sqlite3.connect(crew / "memory_stores" / "store" / "memory.db")) as conn:
        conn.execute("CREATE TABLE memory_items (kind TEXT, text TEXT)")
        conn.commit()
    (crew / "sessions" / link).parent.mkdir(exist_ok=True)
    _link(crew / "sessions" / link, account)
    script = repo_root() / "test" / "perf" / "tool_concurrency" / "seed_home.py"
    argv = [str(script), "builder", "store", "off", str(sessions), str(messages)]
    result = child(argv, temp, temp, account, temp / "home", crew)
    assert (result.returncode != 0) is refused, result.stderr
    assert ("outside the temp folder" in result.stderr) is refused, result.stderr
    assert (crew / "config.json").exists() is not refused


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
    monkeypatch.setattr(real_data_home, "_WINDOWS_ACCOUNT", [home])
    monkeypatch.setattr(real_data_home, "_WINDOWS_HOMES", [home])
    monkeypatch.setattr(paths, "_pinned_homes", {})
    monkeypatch.setattr(paths, "_resolved_home", None)
    return _Place(tmp_path, temp, home, live, live / "scratch" / "mine")


def _read_windows_homes(monkeypatch) -> None:
    """Read the account's homes again, as the module does when it loads."""
    import real_data_home

    account, homes = real_data_home._windows_homes()
    monkeypatch.setattr(real_data_home, "_WINDOWS_ACCOUNT", account)
    monkeypatch.setattr(real_data_home, "_WINDOWS_HOMES", homes)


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
    monkeypatch.setattr(real_data_home, "_account_profile", lambda: "")
    _read_windows_homes(monkeypatch)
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
