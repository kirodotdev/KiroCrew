"""``diff_signals.py --check-body`` and the adopted-app wheel-copy check (exit 28).

PR Hygiene's "Require an app-repo commit for an adopted app's wheel copy" step runs
``.github/scripts/adopted_wheel_copy_check.py`` from the base ref. ``--check-body``
runs the same script, read from ``origin/<base>``, with the inputs that step gives it,
so a body CI would fail fails locally first. The unit-level rules of the check live in
test_adopted_wheel_copy_check.py.

Each case calls ``diff_signals.main`` in-process, so a test starts no interpreter child
of its own (testing-conventions D8). The one child a case runs is the subject's own run
of the base ref's ``adopted_wheel_copy_check.py``.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Callable

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# One worker runs the module, so the CI-script child each case starts runs one at a
# time rather than several cold starts at once on different workers (D8).
pytestmark = pytest.mark.xdist_group(name="prepare_pr_diff_signals_adopted_child")

ROOT = Path(__file__).resolve().parent.parent
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = PREPARE_PR / "scripts" / "diff_signals.py"
CHECK = ROOT / ".github" / "scripts" / "adopted_wheel_copy_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-hygiene.yml"
# The paths PR Hygiene's step reads, spelt as .github/workflows/pr-hygiene.yml spells them.
CHECK_PATH = ".github/scripts/adopted_wheel_copy_check.py"
PINS_PATH = "src/kiro_crew/apps/adoption-pins.json"

ds = load_skill_script("prepare_pr_diff_signals_adopted_under_test", SCRIPT)

SLUG = "KiroCrewCaptain/kirocrew-app-papyrus"
PINS = json.dumps(
    {"schemaVersion": 1, "pins": [{"name": "papyrus", "repository": "https://github.com/" + SLUG}]}
)
PAGE = "website/src/apps/papyrus/Page.tsx"
OTHER = "website/src/apps/notes/Page.tsx"
# The frame satisfies the screenshot check (exit 31): these cases change pages.
BODY = "## What changed\n\n{} changes.\n\n![after](https://example.com/after.png)\n"
APP_REPO_LINE = "\nApp repo: {}#13\n".format(SLUG)
CI_MESSAGE = "This PR changes the wheel copy of an adopted app."
PIN_ROW_MESSAGE = "papyrus: this PR adds or changes its pin row"
PASS_MESSAGE = "No adopted app's wheel copy changes without its app-repo commit."


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    env.update(
        {
            "GIT_TEMPLATE_DIR": "",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
    )
    env.update(git_maintenance_off_entries(env))
    return env


def _git(cwd: Path, *args: str) -> str:
    argv, refused = ds._tool_argv().resolve(["git", *args])
    assert refused is None
    return subprocess.run(
        argv,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


def _write(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _make_repo(root: Path, *, with_script: bool = True, pinned: bool = True) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, PAGE, "export const x = 1;\n")
    _write(repo, OTHER, "export const x = 1;\n")
    if pinned:
        _write(repo, PINS_PATH, PINS)
    if with_script:
        _write(repo, CHECK_PATH, CHECK.read_text(encoding="utf-8"))
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def _change(repo: Path, path: str) -> None:
    _write(repo, path, "export const x = 2;\n")
    _git(repo, "commit", "-q", "-am", "feat: change " + path)


def _change_pin_row(repo: Path) -> str:
    """Commit a change to papyrus's pin row; return the merge base's sha."""
    merge_base = _git(repo, "rev-parse", "HEAD").strip()
    pins = json.loads(PINS)
    pins["pins"][0]["version"] = "0.2.4"
    _write(repo, PINS_PATH, json.dumps(pins))
    _git(repo, "commit", "-q", "-am", "feat: pin papyrus 0.2.4")
    return merge_base


def _pinned_no_line(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _with_line(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE) + APP_REPO_LINE


def _unpinned(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, OTHER)
    return repo, BODY.format(OTHER)


def _weakened(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change(repo, PAGE)
    _write(repo, CHECK_PATH, "import sys\nsys.exit(0)\n")
    _git(repo, "commit", "-q", "-am", "weaken")
    return repo, BODY.format(PAGE + " and " + CHECK_PATH)


def _pinned_after_cut(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, pinned=False)
    fork_point = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo, PINS_PATH, PINS)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "pin papyrus")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "checkout", "-q", "-b", "topic", fork_point)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _no_script(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, with_script=False)
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _subdir_relative(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    # diff.relative shortens a subdirectory run's name-status paths unless git reads the root.
    _git(repo, "config", "diff.relative", "true")
    _change(repo, PAGE)
    return repo, BODY.format(PAGE)


def _pin_row_no_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    _change_pin_row(repo)
    return repo, BODY.format(PINS_PATH)


def _pin_row_with_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root)
    merge_base = _change_pin_row(repo)
    return repo, BODY.format(PINS_PATH) + "\nWheel-copy base: papyrus@{}\n".format(merge_base)


def _first_pin_row_no_base(root: Path) -> tuple[Path, str]:
    repo = _make_repo(root, pinned=False)
    _write(repo, PINS_PATH, PINS)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "feat: pin papyrus")
    return repo, BODY.format(PINS_PATH)


CheckBody = Callable[[Callable[[Path], tuple[Path, str]], Path, str], tuple[int, str]]


@pytest.fixture
def check_body(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> CheckBody:
    """Build a case in ``root``, then run ``--check-body`` from ``start`` within it."""
    for name, value in _git_env().items():
        monkeypatch.setenv(name, value)
    for name in (*_GIT_LOCATION_VARS, "BASE_TIP", "PR_BODY", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)

    def run(build: Callable[[Path], tuple[Path, str]], root: Path, start: str) -> tuple[int, str]:
        repo, body = build(root)
        (repo / ".git" / ds.BODY_FILENAME).write_text(body, encoding="utf-8")
        monkeypatch.chdir(repo / start)
        rc = ds.main(["diff_signals.py", "main", "--check-body"])
        captured = capsys.readouterr()
        return rc, captured.out + captured.err

    return run


def test_the_check_and_pin_paths_are_the_ones_pr_hygiene_reads() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert 'git show "$BASE_TIP:{}"'.format(ds.ADOPTED_CHECK) in workflow
    assert "pins_path={}".format(ds.ADOPTION_PINS) in workflow


def test_pinned_wheel_copy_change_without_app_repo_line_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pinned_no_line, tmp_path, ".")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out
    assert "  papyrus: {} -- add 'App repo: {}@<commit>'".format(PAGE, SLUG) in out
    assert "::error::" not in out


def test_app_repo_line_passes(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_with_line, tmp_path, ".")
    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_change_outside_pinned_apps_passes(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_unpinned, tmp_path, ".")
    assert rc == 0, out
    assert PASS_MESSAGE in out
    assert "ADOPTED APP" not in out


def test_branch_cannot_weaken_its_own_copy_of_the_check(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_weakened, tmp_path, ".")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out


def test_pin_that_landed_on_the_base_after_the_branch_was_cut_still_holds(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pinned_after_cut, tmp_path, ".")
    assert rc == 28, out


def test_base_without_the_check_skips_it(tmp_path: Path, check_body: CheckBody) -> None:
    rc, out = check_body(_no_script, tmp_path, ".")
    assert rc == 0, out
    assert "ADOPTED APP" not in out


def test_a_run_from_a_subdirectory_reads_the_repository_root(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_subdir_relative, tmp_path, "website")
    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out
    assert "  papyrus: {} -- add".format(PAGE) in out


@pytest.mark.skipif(os.name == "nt", reason="Windows drops a trailing space from a path name")
def test_a_checkout_path_ending_in_a_space_is_kept(tmp_path: Path, check_body: CheckBody) -> None:
    def build(root: Path) -> tuple[Path, str]:
        repo, body = _with_line(root)
        # No sibling has the trimmed name, so a stripped work tree root names nothing.
        spaced = repo.with_name(repo.name + " ")
        return repo.rename(spaced), body  # rename-ok: a fresh test folder nothing else holds

    rc, out = check_body(build, tmp_path, ".")
    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_pin_row_change_without_its_wheel_copy_base_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pin_row_no_base, tmp_path, "website")
    assert rc == 28, out
    assert PIN_ROW_MESSAGE in out


def test_pin_row_change_naming_its_wheel_copy_base_passes(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_pin_row_with_base, tmp_path, "website")
    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_first_pin_row_without_its_wheel_copy_base_is_exit_28(
    tmp_path: Path, check_body: CheckBody
) -> None:
    rc, out = check_body(_first_pin_row_no_base, tmp_path, ".")
    assert rc == 28, out
    assert PIN_ROW_MESSAGE in out


def test_git_batch_launcher_skips_the_check_without_starting_it(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class WindowsOS:
        name = "nt"

        def __getattr__(self, name: str) -> object:
            return getattr(os, name)

    tool_argv = ds._tool_argv()
    real_resolve = tool_argv.resolve

    def resolve(args: list[str]):
        if args == ["git"]:
            return [os.fspath(tmp_path / "git.cmd")], None
        return real_resolve(args)

    adopted_runs: list[list[str]] = []
    real_run = ds.subprocess.run

    def capture_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if len(args) > 1 and Path(args[1]).name == Path(ds.ADOPTED_CHECK).name:
            adopted_runs.append(list(args))
        return real_run(args, **kwargs)

    monkeypatch.setattr(ds, "os", WindowsOS())
    monkeypatch.setattr(tool_argv, "resolve", resolve)
    monkeypatch.setattr(ds.subprocess, "run", capture_run)

    rc, out = check_body(_with_line, tmp_path, ".")

    assert rc == 0, out
    assert (
        "WARN: git resolved to a batch launcher - adopted-app wheel-copy check skipped; "
        "CI still runs it"
    ) in out
    assert adopted_runs == []


def test_the_checker_runs_outside_the_checkout_with_the_resolved_git(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "repo" / "checkout-git-ran"

    def pin_row_with_checkout_git(root: Path) -> tuple[Path, str]:
        repo = _make_repo(root)
        fake = "#!/bin/sh\n: > {}\nexit 99\n".format(shlex.quote(os.fspath(marker)))
        for name in ("git", "git.exe"):
            _write(repo, name, fake)
            (repo / name).chmod(0o755)
        _git(repo, "add", "--", "git", "git.exe")
        _git(repo, "commit", "-q", "-m", "test: add checkout git")
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        merge_base = _change_pin_row(repo)
        body = BODY.format(PINS_PATH) + "\nWheel-copy base: papyrus@{}\n".format(merge_base)
        return repo, body

    git_argv, refused = ds._tool_argv().resolve(["git"])
    assert refused is None
    spawned: dict[str, object] = {}
    real_run = ds.subprocess.run

    def capture_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if len(args) > 1 and Path(args[1]).name == Path(ds.ADOPTED_CHECK).name:
            spawned["args"] = list(args)
            spawned["cwd"] = kwargs.get("cwd")
            spawned["env"] = kwargs.get("env")
        return real_run(args, **kwargs)

    monkeypatch.setattr(ds.subprocess, "run", capture_run)
    monkeypatch.setenv("PATH", "." + os.pathsep + os.environ.get("PATH", ""))
    rc, out = check_body(pin_row_with_checkout_git, tmp_path, ".")

    assert rc == 0, out
    assert PASS_MESSAGE in out
    child_args = spawned["args"]
    child_cwd = Path(str(spawned["cwd"])).resolve()
    repo = (tmp_path / "repo").resolve()
    assert isinstance(child_args, list)
    assert child_cwd == Path(child_args[1]).resolve().parent
    assert child_cwd != repo and repo not in child_cwd.parents
    child_env = spawned["env"]
    assert isinstance(child_env, dict)
    assert Path(child_env["GIT_DIR"]).resolve() == (repo / ".git").resolve()
    assert Path(child_env["GIT_WORK_TREE"]).resolve() == repo
    trusted_git_dir = os.path.dirname(os.path.abspath(git_argv[0]))
    child_path = child_env["PATH"].split(os.pathsep)
    assert os.path.normcase(child_path[0]) == os.path.normcase(trusted_git_dir)
    assert "." not in child_path
    assert not marker.exists()


def test_the_checker_path_keeps_every_absolute_entry_after_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A git shim may start a program from any absolute PATH entry; a relative one stays out."""
    git_argv, refused = ds._tool_argv().resolve(["git"])
    assert refused is None
    git_dir = os.path.dirname(os.path.abspath(git_argv[0]))
    other = os.fspath(tmp_path / "tools")
    monkeypatch.setenv("PATH", os.pathsep.join(["rel-dir", other, git_dir]))

    env = ds._checkout_script_env(os.fspath(tmp_path), os.fspath(tmp_path / ".git"))

    entries = env["PATH"].split(os.pathsep)
    assert os.path.normcase(entries[0]) == os.path.normcase(git_dir)
    assert other in entries
    assert all(os.path.isabs(entry) for entry in entries)


@pytest.mark.parametrize("mode", ["GIT_ICASE_PATHSPECS", "GIT_GLOB_PATHSPECS"])
def test_an_inherited_pathspec_mode_does_not_stop_the_check(
    tmp_path: Path, check_body: CheckBody, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """ls-tree refuses a pathspec mode, so an inherited one must not reach the pin reads."""

    def pinned_no_line_under_mode(root: Path) -> tuple[Path, str]:
        built = _pinned_no_line(root)
        monkeypatch.setenv(mode, "1")
        return built

    rc, out = check_body(pinned_no_line_under_mode, tmp_path, ".")

    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out


def test_a_test_name_holding_a_line_separator_stays_a_test_name(
    tmp_path: Path, check_body: CheckBody, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under core.quotePath=false git prints U+2028 as it is, and the check's splitlines()
    would cut the ``.test.ts`` off; CI's git quotes the name, so the change is test-only."""
    test_file = "website/src/apps/papyrus/a\u2028.test.ts"

    def line_separator_test_file(root: Path) -> tuple[Path, str]:
        repo = _make_repo(root)
        try:
            _write(repo, test_file, "export {};\n")
        except (OSError, UnicodeError):
            pytest.skip("this file system cannot hold a name with U+2028")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", "test: add a papyrus test")
        # Appended after the fixture's own entries, which keep auto maintenance off.
        count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
        monkeypatch.setenv("GIT_CONFIG_KEY_{}".format(count), "core.quotePath")
        monkeypatch.setenv("GIT_CONFIG_VALUE_{}".format(count), "false")
        monkeypatch.setenv("GIT_CONFIG_COUNT", str(count + 1))
        return repo, BODY.format("website/src/apps/papyrus tests")

    rc, out = check_body(line_separator_test_file, tmp_path, ".")

    assert rc == 0, out
    assert PASS_MESSAGE in out


def test_a_pin_table_that_is_not_utf_8_fails_as_in_ci(
    tmp_path: Path, check_body: CheckBody
) -> None:
    """CI copies each pin table's bytes, and the check's strict UTF-8 read fails on them."""

    def pin_row_with_a_bad_byte(root: Path) -> tuple[Path, str]:
        repo = _make_repo(root)
        merge_base = _git(repo, "rev-parse", "HEAD").strip()
        pins = json.loads(PINS)
        pins["pins"][0]["version"] = "0.2.4"
        table = json.dumps(pins).encode("utf-8").replace(b'"0.2.4"', b'"0.2.4\xff"')
        (repo / PINS_PATH).write_bytes(table)
        _git(repo, "commit", "-q", "-am", "feat: pin papyrus 0.2.4")
        body = BODY.format(PINS_PATH) + "\nWheel-copy base: papyrus@{}\n".format(merge_base)
        return repo, body

    rc, out = check_body(pin_row_with_a_bad_byte, tmp_path, ".")

    assert rc == 28, out
    assert "UnicodeDecodeError" in out


NON_ASCII_PAGE = "website/src/apps/papyrus/Scroll\U0001f4dc.tsx"


def _non_ascii_page(root: Path) -> tuple[Path, str]:
    """A pinned app's new page whose name no legacy code page can spell, with no ``App repo:``."""
    repo = _make_repo(root)
    try:
        _write(repo, NON_ASCII_PAGE, "export const x = 1;\n")
    except (OSError, UnicodeError):
        pytest.skip("this file system cannot hold a non-ASCII name")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "feat: add a papyrus page")
    return repo, BODY.format("website/src/apps/papyrus pages")


def test_a_non_ascii_wheel_copy_name_prints_under_a_legacy_output_encoding(
    tmp_path: Path, check_body: CheckBody, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An inherited ``PYTHONIOENCODING=ascii`` stands in for a legacy Windows pipe encoding."""
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    rc, out = check_body(_non_ascii_page, tmp_path, ".")

    assert rc == 28, out
    assert "  papyrus: {} -- add 'App repo: {}@<commit>'".format(NON_ASCII_PAGE, SLUG) in out
    assert "UnicodeEncodeError" not in out


def test_a_non_ascii_wheel_copy_name_prints_escaped_on_a_legacy_parent_stdout(
    tmp_path: Path, check_body: CheckBody, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A strict cp1252 stdout stands in for ``--check-body`` redirected to a Windows log."""
    buf = io.BytesIO()
    stdout = io.TextIOWrapper(buf, encoding="cp1252", errors="strict", newline="\n")
    # Scoped, so leaving the block restores capsys's stream before capsys tears down.
    with monkeypatch.context() as scoped:
        scoped.setattr(sys, "stdout", stdout)
        rc, captured = check_body(_non_ascii_page, tmp_path, ".")
    stdout.flush()
    out = buf.getvalue().decode("cp1252") + captured

    assert rc == 28, out
    assert "ADOPTED APP: " + CI_MESSAGE in out
    assert "  papyrus: website/src/apps/papyrus/Scroll\\U0001f4dc.tsx -- add" in out
    assert "UnicodeEncodeError" not in out


def test_the_adopted_checker_refuses_a_temporary_directory_inside_the_checkout(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pin_row_with_inside_tmp(root: Path) -> tuple[Path, str]:
        repo, body = _pin_row_with_base(root)
        temp_root = repo / "tmp"
        temp_root.mkdir()
        monkeypatch.setattr(ds.tempfile, "tempdir", os.fspath(temp_root))
        return repo, body

    rc, out = check_body(pin_row_with_inside_tmp, tmp_path, ".")

    assert rc == 2
    assert "temporary directory inside the work tree" in out
    assert ds.ADOPTED_CHECK in out


def test_an_unreadable_pin_table_is_exit_2_not_an_absent_table(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_run = ds.run

    def failing_ls_tree(argv, *args, **kwargs):
        if "ls-tree" in argv and ds.ADOPTION_PINS in argv:
            return 128, "", "fatal: unable to read tree"
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(ds, "run", failing_ls_tree)
    rc, out = check_body(_pinned_no_line, tmp_path, ".")

    assert rc == 2, out
    assert "unable to read tree" in out


def test_an_unreadable_check_from_a_subdirectory_is_exit_2_not_an_absent_check(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_run = ds.run

    def failing_show(argv, *args, **kwargs):
        if "show" in argv and argv[-1].endswith(":" + ds.ADOPTED_CHECK):
            return 128, "", "fatal: unable to read the blob"
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(ds, "run", failing_show)
    rc, out = check_body(_subdir_relative, tmp_path, "website")

    assert rc == 2, out
    assert "unable to read the blob" in out


def test_a_failed_scratch_write_is_exit_2_not_a_traceback(
    tmp_path: Path,
    check_body: CheckBody,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FullTemp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise OSError(28, "No space left on device")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(ds.tempfile, "TemporaryDirectory", FullTemp)
    rc, out = check_body(_pinned_no_line, tmp_path, ".")

    assert rc == 2, out
    assert "cannot run {}".format(ds.ADOPTED_CHECK) in out
