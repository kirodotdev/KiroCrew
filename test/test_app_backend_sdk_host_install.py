"""The backend SDK's install names (seam level 72).

What is pinned: ``frontend_build_argv`` and ``running_package_dir`` are exported at level
72 and bound lazily; each answers with a list or a path, starts nothing and carries no
environment; the build argv is this interpreter running a fixed program that hands its
three paths to ``frontend.build_and_stage``, which builds and stages a checkout inside the
staging lock; a path that does not name one place is refused before a list is built; the
package directory is the loaded package's; ``refresh=True`` on ``node_bin_dirs`` walks the
Node search again where the plain call keeps its first answer; and the documented argv of
the gateway's own CLI, ``isolated_python_argv("-P", "-m", "kiro_crew", ...)`` (level 22),
is core's own builder. ``refresh`` is not in ``_KEYWORD_LEVELS``: nearly every app tree
names the word, so the pin tool would count it in all of them.
"""

from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import env, frontend, platform_compat
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import host_install
from kiro_crew.testing.wait import default_timeout

# The build cases share one interpreter child (``build_verdicts``), and the group keeps it
# off any worker another module's cold children run on (D8).
pytestmark = pytest.mark.xdist_group(name="app_backend_sdk_host_install_children")

_NAMES = ("frontend_build_argv", "running_package_dir")


# ── the names and their level ───────────────────────────────────────────────


def test_the_names_are_exported_at_seam_level_seventy_two() -> None:
    for name in _NAMES:
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._LAZY_EXPORTS[name] == "host_install", name
        assert sdk._EXPORT_LEVELS[name] == 72 <= sdk.SDK_LEVEL, name
        assert callable(getattr(sdk, name)), name
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "host_install"}
    assert routed == set(host_install.__all__) == set(_NAMES)


def test_refresh_is_not_a_keyword_the_pin_tool_counts() -> None:
    # Nearly every app tree names the word "refresh" (a page or a list it refreshes), and
    # the pin tool counts a listed keyword as a whole word, so listing it would pin every
    # such tree at 72. An app that passes it checks ``SDK_LEVEL`` itself.
    assert "refresh" not in sdk._KEYWORD_LEVELS
    assert "refresh" not in sdk._EXPORT_LEVELS


def test_no_name_starts_a_process(monkeypatch, tmp_path) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("an SDK argv builder started a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr("asyncio.create_subprocess_exec", refuse)
    before = dict(os.environ)
    tool = str(tmp_path / "tool")
    assert isinstance(sdk.frontend_build_argv(str(tmp_path), npm=tool, git=tool), list)
    assert isinstance(sdk.running_package_dir(), Path)
    assert dict(os.environ) == before


# ── the gateway's own CLI ───────────────────────────────────────────────────


def test_the_documented_cli_argv_is_the_gateways_own_builder() -> None:
    # No install name builds it: the level-22 builder with ``-P -m kiro_crew`` is the
    # argv the gateway gives its own CLI children, and the one the docs give apps.
    argv = sdk.isolated_python_argv("-P", "-m", "kiro_crew", "pod", "ls", "--json")
    assert argv == platform_compat.isolated_python_argv(
        "-P", "-m", "kiro_crew", "pod", "ls", "--json"
    )
    assert argv[0] == sys.executable


# ── frontend_build_argv ─────────────────────────────────────────────────────


def test_frontend_build_argv_runs_the_fixed_program_on_the_paths_it_names(tmp_path) -> None:
    repo, npm, git = tmp_path / "checkout", tmp_path / "npm", tmp_path / "git"
    argv = sdk.frontend_build_argv(repo, npm=npm, git=str(git))
    program = host_install._FRONTEND_BUILD_PROGRAM
    assert argv == platform_compat.isolated_python_argv(
        "-P", "-c", program, str(repo), str(npm), str(git)
    )
    assert argv[0] == sys.executable
    assert argv[-6:] == ["-P", "-c", program, str(repo), str(npm), str(git)]
    assert type(argv) is list and all(type(arg) is str for arg in argv)
    # The paths travel as argv entries, never as program text.
    assert str(tmp_path) not in program


def test_the_gateways_build_still_takes_what_the_program_passes() -> None:
    parameters = inspect.signature(frontend.build_and_stage).parameters
    assert list(parameters)[0] == "proj_path"
    assert {"npm", "git"} <= set(parameters)


@pytest.mark.parametrize("field", ["repo", "npm", "git"])
@pytest.mark.parametrize("bad", ["", "relative/path", "npm", "/x\x00y"])
def test_a_path_that_names_no_one_place_is_refused(tmp_path, field, bad) -> None:
    paths = {"repo": str(tmp_path), "npm": str(tmp_path / "npm"), "git": str(tmp_path / "git")}
    paths[field] = bad
    with pytest.raises(ValueError, match=field):
        sdk.frontend_build_argv(paths["repo"], npm=paths["npm"], git=paths["git"])


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="a drive-relative path is Windows only")
@pytest.mark.parametrize("bad", ["\\checkout", "C:checkout"])
def test_a_windows_path_without_its_drive_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="repo"):
        sdk.frontend_build_argv(bad, npm="C:\\node\\npm.cmd", git="C:\\git\\git.exe")


@pytest.mark.parametrize("bad", [None, 1, b"/bytes/path", ["/x"]])
def test_a_value_that_is_no_path_is_a_type_error(tmp_path, bad) -> None:
    with pytest.raises(TypeError):
        sdk.frontend_build_argv(bad, npm=str(tmp_path / "npm"), git=str(tmp_path / "git"))
    with pytest.raises(TypeError):
        sdk.frontend_build_argv(str(tmp_path), npm=bad, git=str(tmp_path / "git"))


def test_npm_and_git_are_required_keywords(tmp_path) -> None:
    with pytest.raises(TypeError):
        sdk.frontend_build_argv(str(tmp_path), str(tmp_path / "npm"), str(tmp_path / "git"))
    with pytest.raises(TypeError):
        sdk.frontend_build_argv(str(tmp_path), npm=str(tmp_path / "npm"))  # type: ignore[call-arg]


#: The stand-in for ``npm run build``: this interpreter is the "npm", so ``npm run build``
#: runs this file, ``website/run``. It reports whether the staging lock was held while it
#: ran, then publishes a bundle as the real build does.
_FAKE_BUILD = """\
import pathlib, sys
from kiro_crew import platform_compat

lock = pathlib.Path("..", "src", "kiro_crew", "static", ".dist.staging.lock")
with open(lock, "a+") as probe:
    held = not platform_compat.try_acquire_lock(probe.fileno(), exclusive=True)
if sys.argv[1:] != ["build"]:
    sys.exit(3)
dist = pathlib.Path("dist")
dist.mkdir(exist_ok=True)
(dist / "index.html").write_text("lock held: %s" % held, encoding="utf-8")
"""


def _checkout(root: Path, build: str) -> Path:
    (root / "src" / "kiro_crew").mkdir(parents=True)
    (root / "website").mkdir()
    (root / "website" / "run").write_text(build, encoding="utf-8")
    return root


def _git() -> str:
    found = platform_compat.trusted_git_bin() or shutil.which("git")
    if not found:
        pytest.skip("no git on this host for the build-source stamp")
    return found


#: The one child the build cases share: it runs each case's argv in turn, each bounded, and
#: prints one JSON verdict per case, so the module starts one cold child, not one per case.
_DRIVER = """\
import json, subprocess, sys
cases, budget = json.loads(sys.argv[1]), float(sys.argv[2])
for case in cases:
    try:
        done = subprocess.run(
            case["argv"], cwd=case["cwd"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=budget, check=False,
        )
        verdict = {"rc": done.returncode, "out": done.stdout, "err": done.stderr}
    except subprocess.TimeoutExpired:
        verdict = {"rc": None, "out": "", "err": "no answer within %.0f s" % budget}
    print(json.dumps(dict(verdict, name=case["name"])), flush=True)
"""

_BUILDS = {"built": _FAKE_BUILD, "failed": "import sys\nsys.exit(3)\n"}


@pytest.fixture(scope="module")
def build_verdicts(tmp_path_factory) -> dict[str, dict]:
    """Each build case's exit, output and checkout, from one shared interpreter child."""
    root = tmp_path_factory.mktemp("builds")
    git = _git()
    cases = [
        {
            "name": name,
            "argv": sdk.frontend_build_argv(
                _checkout(root / name, build), npm=sys.executable, git=git
            ),
            "cwd": str(root),
        }
        for name, build in _BUILDS.items()
    ]
    # Half the test's timeout for the whole child, each case a share of it that leaves one
    # for the child's own start, so a lost run fails here by name, not at the runner's kill.
    case_budget = default_timeout() / (len(cases) + 1)
    done = subprocess.run(
        platform_compat.isolated_python_argv(
            "-P", "-c", _DRIVER, json.dumps(cases), str(case_budget)
        ),
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=default_timeout(),
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    verdicts = {v["name"]: v for v in map(json.loads, done.stdout.splitlines())}
    assert set(verdicts) == set(_BUILDS), done.stdout + done.stderr
    return {name: dict(verdict, repo=root / name) for name, verdict in verdicts.items()}


def test_the_child_builds_and_stages_the_checkout_inside_the_staging_lock(build_verdicts) -> None:
    built = build_verdicts["built"]
    assert built["rc"] == 0, built["out"] + built["err"]
    static = built["repo"] / "src" / "kiro_crew" / "static"
    assert (static / ".dist.staging.lock").is_file()
    assert (static / "dist" / "index.html").read_text(encoding="utf-8") == "lock held: True"


def test_a_failed_build_exits_one_and_stages_nothing(build_verdicts) -> None:
    failed = build_verdicts["failed"]
    assert failed["rc"] == 1, failed["out"] + failed["err"]
    assert "build failed" in failed["out"]
    assert not (failed["repo"] / "src" / "kiro_crew" / "static" / "dist").exists()


# ── running_package_dir ─────────────────────────────────────────────────────


def test_running_package_dir_is_the_loaded_package() -> None:
    found = sdk.running_package_dir()
    assert isinstance(found, Path)
    assert found == Path(kiro_crew.__file__).resolve().parent
    assert found == Path(host_install.__file__).resolve().parents[2]
    assert found.name == "kiro_crew" and (found / "__init__.py").is_file()


def test_running_package_dir_reads_the_package_at_call_time(monkeypatch, tmp_path) -> None:
    moved = tmp_path / "elsewhere" / "kiro_crew"
    moved.mkdir(parents=True)
    monkeypatch.setattr(kiro_crew, "__file__", str(moved / "__init__.py"))
    assert sdk.running_package_dir() == moved.resolve()


# ── node_bin_dirs(refresh=) ─────────────────────────────────────────────────


@pytest.fixture
def _fresh_node_search():
    """The gateway's kept Node answer, dropped before and after: the test changes it."""
    env.node_bin_dirs.cache_clear()
    yield
    env.node_bin_dirs.cache_clear()


@pytest.mark.usefixtures("_fresh_node_search")
def test_refresh_walks_again_where_the_plain_call_keeps_its_answer(monkeypatch, tmp_path) -> None:
    first, second = tmp_path / "first" / "bin", tmp_path / "second" / "bin"
    for folder in (first, second):
        folder.mkdir(parents=True)
    named = {str(first), str(second)}
    monkeypatch.setattr(env, "_has_node", lambda d: str(d) in named)
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", str(first))
    assert sdk.node_bin_dirs(refresh=True) == (str(first),)

    # A Node installed after the first walk, recorded where the search reads it.
    monkeypatch.setenv("KIROCREW_NODE_BIN_DIR", str(second))
    assert sdk.node_bin_dirs() == (str(first),)
    assert sdk.node_bin_dirs(refresh=False) == (str(first),)
    assert sdk.node_bin_dirs(refresh=True) == (str(second),)
    # The new answer is the process's: the plain call and the gateway's own read it.
    assert sdk.node_bin_dirs() == (str(second),)
    assert env.node_bin_dirs() == (str(second),)


def test_only_refresh_drops_the_kept_answer(monkeypatch) -> None:
    events: list[str] = []

    def search() -> tuple[str, ...]:
        events.append("walk")
        return ("/opt/node/bin",)

    search.cache_clear = lambda: events.append("clear")  # type: ignore[attr-defined]
    monkeypatch.setattr(env, "node_bin_dirs", search)
    assert sdk.node_bin_dirs() == ("/opt/node/bin",)
    assert sdk.node_bin_dirs(refresh=False) == ("/opt/node/bin",)
    assert events == ["walk", "walk"]
    assert sdk.node_bin_dirs(refresh=True) == ("/opt/node/bin",)
    assert events == ["walk", "walk", "clear", "walk"]


@pytest.mark.parametrize("bad", [1, 0, "yes", None])
def test_refresh_must_be_a_bool(bad) -> None:
    with pytest.raises(TypeError):
        sdk.node_bin_dirs(refresh=bad)


def test_refresh_is_keyword_only() -> None:
    with pytest.raises(TypeError):
        sdk.node_bin_dirs(True)  # type: ignore[misc]
    assert list(inspect.signature(sdk.node_bin_dirs).parameters) == ["refresh"]
