"""Each reader of git file names reads every name as git means it.

git C-quotes a name that holds a control character, a double quote, a backslash or
(``core.quotePath``, on by default) a non-ASCII byte, in line output and in patch
headers alike. It writes a TAB after a name holding a space on a patch's ``---`` and
``+++`` lines, and a path given after ``--`` is a glob unless it is read literally.
Every test here runs one reader on a real repository holding such names, and
asserts it reads each name as git means it and no other file.

``-z`` output is how a list of names is read. A patch has no ``-z`` form, so its
paths go through ``scripts/git_names.py``, which reads them as ``git apply`` does.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from git_version_helpers import git_version
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows file names cannot hold a double quote, a backslash or a control character",
)

#: One name per way git can misread it: quoted for a control character, a quote, a
#: backslash or a non-ASCII byte; a TAB after it in a patch for a space; and a
#: `` b/`` inside it on the ``diff --git`` line.
ODD = (
    "sp ace.py",
    'say"hi".py',
    "tab\there.py",
    "form\x0cfeed.py",
    "caf\u00e9.py",
    "tool b/helper.py",
    "back\\slash.py",
    "new\nline.py",
    "carriage\rreturn.py",
)
#: A name a glob pathspec reads as a pattern, and the other file that pattern matches.
GLOB, DECOY = "te[s]t_mod.py", "test_mod.py"


def _load(rel: str, name: str) -> ModuleType:
    """The script at *rel*, imported under *name*, a name no other test module uses.

    Registered in ``sys.modules`` because a dataclass resolves its own module there.
    """
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    # The floor strips the host's pathspec modes, template directory and `-c` config.
    # GIT_CONFIG_COUNT entries are rebuilt from the maintenance-off keys alone, so a
    # host's core.hooksPath or diff prefix there never reaches a fixture commit.
    base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_CONFIG_")}
    base.update(git_maintenance_off_entries(base))
    for key in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        if key in os.environ:
            base[key] = os.environ[key]
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**base, **(env or {})},
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


def _commit(repo: Path, files: dict[str, str], message: str, *, when: str | None = None) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    dates = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    _git(repo, "commit", "-q", "-m", message, env=dates)
    return _git(repo, "rev-parse", "HEAD").strip()


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, files, "base")
    return repo


@pytest.fixture
def odd_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """``(repo, base, head)``: ``base..head`` edits every odd name and GLOB.

    A later commit, dated after it, edits only DECOY, so a reader that takes GLOB
    for a pattern reads that commit too.
    """
    repo = _repo(tmp_path, {name: "x = 1\n" for name in (*ODD, GLOB, DECOY)})
    base = _git(repo, "rev-parse", "HEAD").strip()
    head = _commit(
        repo, {name: "x = 2\n" for name in (*ODD, GLOB)}, "edit", when="2030-01-01T00:00:00Z"
    )
    _commit(repo, {DECOY: "x = 1\ny = 2\nz = 3\n"}, "decoy", when="2031-01-01T00:00:00Z")
    return repo, base, head


def _renames_repo(tmp_path: Path) -> Path:
    """Two inexact renames committed, two more staged, and an edit inside c.txt."""
    body = "".join(f"line {n}\n" for n in range(30))
    repo = _repo(tmp_path, {"a.txt": body, "b.txt": "b" + body, "c.txt": body})
    for old, new in (("a.txt", "a2.txt"), ("b.txt", "b2.txt")):
        _git(repo, "mv", old, new)
        (repo / new).write_text((repo / new).read_text(encoding="utf-8") + "end\n", "utf-8")
    _commit(repo, {"c.txt": body.replace("line 15\n", "line fifteen\n")}, "move")
    for old, new in (("a2.txt", "a3.txt"), ("b2.txt", "b3.txt")):
        _git(repo, "mv", old, new)
        (repo / new).write_text((repo / new).read_text(encoding="utf-8") + "more\n", "utf-8")
    _git(repo, "add", "-A")
    return repo


#: An older git ignores the two prefix keys, so no host setting of them reaches a reader.
needs_prefix_config = pytest.mark.skipif(
    git_version() < (2, 45), reason="git < 2.45 reads neither diff.srcPrefix nor diff.dstPrefix"
)

#: A host setting the pinned set must neutralize, and a call whose output it changes.
_HOST_OUTPUT_SETTINGS = [
    ("status.renames", "false", ("status", "--porcelain=v1", "-z")),
    ("status.renameLimit", "1", ("status", "--porcelain=v1", "-z")),
    ("diff.renameLimit", "1", ("diff", "--name-status", "-z", "HEAD~1", "HEAD")),
    ("diff.context", "0", ("diff", "HEAD~1", "HEAD", "--", "c.txt")),
    pytest.param(
        "diff.srcPrefix",
        "x/",
        ("diff", "HEAD~1", "HEAD", "--", "c.txt"),
        marks=needs_prefix_config,
    ),
    pytest.param(
        "diff.dstPrefix",
        "y/",
        ("diff", "HEAD~1", "HEAD", "--", "c.txt"),
        marks=needs_prefix_config,
    ),
    ("log.follow", "true", ("log", "--format=%s", "--", "a2.txt")),
]


@pytest.mark.parametrize(("key", "value", "call"), _HOST_OUTPUT_SETTINGS, ids=lambda v: str(v))
def test_the_pinned_set_neutralizes_a_host_setting(
    tmp_path: Path, key: str, value: str, call: tuple[str, ...]
) -> None:
    names = _load("scripts/git_names.py", "git_names_host_setting")
    repo = _renames_repo(tmp_path)
    host = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": value}
    # Positive control: plain git prints something else under the host setting.
    assert _git(repo, *call, env=host) != _git(repo, *call)
    pinned = list(names.git_argv(*call)[1:])
    assert _git(repo, *pinned, env=host) == _git(repo, *pinned)


def test_patch_header_paths_read_as_git_apply_reads_them() -> None:
    names = _load("scripts/git_names.py", "git_names_under_test")
    assert names.header_path("+++ b/sp ace.py\t") == "sp ace.py"
    assert names.header_path('+++ "b/say\\"hi\\".py"') == 'say"hi".py'
    assert names.header_path('--- "a/caf\\303\\251.py"') == "caf\u00e9.py"
    assert names.header_path('+++ "b/tab\\there.py"') == "tab\there.py"
    assert names.header_path("+++ /dev/null") is None
    assert names.diff_git_path("diff --git a/tool b/x.py b/tool b/x.py") == "tool b/x.py"
    assert names.diff_git_path('diff --git "a/new\\nline.py" "b/new\\nline.py"') == "new\nline.py"
    assert names.diff_git_path("diff --git a/old.py b/new.py") is None
    with pytest.raises(ValueError):
        names.unquote('"bad\\q"')


def test_take_away_check_reads_every_changed_name(tmp_path: Path) -> None:
    take_away = _load(".github/scripts/take_away_check.py", "take_away_check_names")
    names = [
        f"src/kiro_crew/{stem}_migration.py"
        for stem in ("sp ace", 'say"hi"', "caf\u00e9", "tool b/x")
    ]
    repo = _repo(tmp_path, {name: "x = 1\n" for name in names})
    _commit(repo, {name: "x = 2\n" for name in names}, "edit")
    diff = _git(repo, "diff", "HEAD~1", "HEAD")

    assert {fd.path for fd in take_away.parse_diff(diff)} == set(names)
    assert sorted(take_away.detect(diff)) == sorted(
        f"migration: {n} added or changed" for n in names
    )


#: An added line holding a CR before a forged ``diff --git`` header. Read with newline
#: translation, the header becomes a line of its own, and the diff lines after it are
#: taken for that file's.
CR_FORGED = "a = 1\rdiff --git a/test/test_t.py b/test/test_t.py"


def test_take_away_check_keeps_a_cr_inside_an_added_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    take_away = _load(".github/scripts/take_away_check.py", "take_away_check_cr")
    module = "src/kiro_crew/cr_mod.py"
    filler = "".join(f"x{n} = {n}\n" for n in range(10))
    repo = _repo(tmp_path, {module: "a = 1\n" + filler + "def public_fn():\n    pass\n"})
    _commit(repo, {module: CR_FORGED + "\n" + filler}, "edit")
    diff_file = tmp_path / "pr.diff"
    _git(repo, "diff", f"--output={diff_file}", "HEAD~1", "HEAD")
    monkeypatch.setenv("PR_BODY", "")

    assert take_away.main(["take_away_check.py", str(diff_file)]) == 1


#: A name that, printed as it is, would start a line of its own as a workflow command.
FORGED = "src/kiro_crew/x\n::error::forged_migration.py"


def _command_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("::error::forged")]


def test_shown_quotes_only_a_name_with_a_control_character() -> None:
    names = _load("scripts/git_names.py", "git_names_shown")
    docs_only = _load(".github/scripts/docs_only.py", "docs_only_shown")
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_shown")
    for name in (*ODD, GLOB, FORGED, "plain.py"):
        printed = names.shown(name)
        assert "\n" not in printed and "\r" not in printed
        assert names.unquote(printed) == name
        assert docs_only.shown(name) == printed
        assert sibling.shown(name) == printed
    assert names.shown('say"hi".py') == 'say"hi".py'
    assert names.shown(FORGED) == '"src/kiro_crew/x\\n::error::forged_migration.py"'


def test_shown_never_prints_two_names_alike() -> None:
    """A name spelled as git's quoted form of another name is quoted itself, so a
    printed line names one file only."""
    names = _load("scripts/git_names.py", "git_names_collision")
    docs_only = _load(".github/scripts/docs_only.py", "docs_only_collision")
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_collision")
    signals = load_skill_script(
        "prepare_pr_diff_signals_collision", PREPARE_PR / "scripts" / "diff_signals.py"
    )
    spelled = names.shown("new\nline.py")
    assert spelled == '"new\\nline.py"'
    for module in (names, docs_only, sibling, signals):
        assert module.shown(spelled) != spelled
        assert names.unquote(module.shown(spelled)) == spelled
    assert names.shown('"lead.py') == '"\\"lead.py"'


@pytest.mark.parametrize(
    ("separator", "octets"),
    [("\x85", "\\302\\205"), ("\u2028", "\\342\\200\\250"), ("\u2029", "\\342\\200\\251")],
)
def test_shown_quotes_a_unicode_line_separator_as_git_does(separator: str, octets: str) -> None:
    """``str.splitlines()`` ends a line at these, and the sibling check reads a name
    as one ``\\S+`` token; git's own quoted spelling is one line and one token."""
    names = _load("scripts/git_names.py", "git_names_separator")
    docs_only = _load(".github/scripts/docs_only.py", "docs_only_separator")
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_separator")
    signals = load_skill_script(
        "prepare_pr_diff_signals_separator", PREPARE_PR / "scripts" / "diff_signals.py"
    )
    name = f"docs/a{separator}b.md"
    printed = names.shown(name)
    assert printed == f'"docs/a{octets}b.md"'
    assert len(printed.splitlines()) == 1 and printed.split() == [printed]
    assert names.unquote(printed) == name
    assert docs_only.shown(name) == sibling.shown(name) == signals.shown(name) == printed


def test_the_runner_env_keeps_git_config_and_drops_pathspec_modes() -> None:
    """A ``GIT_CONFIG_COUNT`` entry can carry the ``safe.directory`` git needs; the
    ``-c`` pins outrank it, so only the pathspec modes and ``GIT_DIFF_OPTS``, which
    outranks ``--unified=0``, are dropped."""
    names = _load("scripts/git_names.py", "git_names_env")
    tool = load_skill_script("prepare_pr_tool_argv_env", PREPARE_PR / "scripts" / "_tool_argv.py")
    environ = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": "*",
        "GIT_LITERAL_PATHSPECS": "1",
        "GIT_ICASE_PATHSPECS": "1",
        "GIT_DIFF_OPTS": "--unified=3",
        "PATH": "/bin",
    }
    kept = {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "PATH"}
    assert set(names.git_env(environ)) == kept
    assert set(tool.git_output_env(environ)) == kept


def test_take_away_check_prints_a_name_on_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    take_away = _load(".github/scripts/take_away_check.py", "take_away_check_forged")
    repo = _repo(tmp_path, {FORGED: "x = 1\n"})
    _commit(repo, {FORGED: "x = 2\n"}, "edit")
    diff_file = tmp_path / "pr.diff"
    diff_file.write_text(_git(repo, "diff", "HEAD~1", "HEAD"), encoding="utf-8")

    assert take_away.main(["take_away_check.py", str(diff_file)]) == 1
    out = capsys.readouterr().out
    assert "migration: " + take_away._GIT_NAMES.shown(FORGED) in out
    assert _command_lines(out) == []


def test_ci_reasons_and_reports_print_a_name_on_one_line() -> None:
    from scripts import ci_test_map as ctm

    docs_only = _load(".github/scripts/docs_only.py", "docs_only_forged")
    brand = _load("scripts/check_brand_name.py", "check_brand_name_forged")
    _docs, why = docs_only.classify([FORGED])
    selection = ctm.select([("M", [FORGED])], {"tests": {}, "files": {}}, ["test/test_x.py"])
    violation = brand.Violation(path=FORGED, line_no=1, token="x", text="x")
    for text in (why, *selection.reasons, violation.render()):
        assert _command_lines(text) == [], text


def test_patch_readers_keep_a_name_holding_a_unicode_line_separator(tmp_path: Path) -> None:
    """``str.splitlines`` also cuts at U+2028, which git prints raw under quotePath=false."""
    from scripts import ci_test_map as ctm
    from scripts import ci_test_selection as cts

    take_away = _load(".github/scripts/take_away_check.py", "take_away_check_u2028")
    name = "src/kiro_crew/line\u2028sep_migration.py"
    repo = _repo(tmp_path, {name: "x = 1\n"})
    _commit(repo, {name: "x = 2\n"}, "edit")
    diff = _git(repo, "-c", "core.quotePath=false", "diff", "HEAD~1", "HEAD")
    listing = _git(repo, "-c", "core.quotePath=false", "diff", "--name-status", "HEAD~1", "HEAD")

    assert [fd.path for fd in take_away.parse_diff(diff)] == [name]
    assert set(cts.windows.added_lines(diff)) == {name}
    assert ctm.parse_name_status(listing) == [("M", [name])]


def test_take_away_check_names_a_deleted_file_by_its_old_path(tmp_path: Path) -> None:
    take_away = _load(".github/scripts/take_away_check.py", "take_away_check_deleted")
    name = "src/kiro_crew/tool b/gone.py"
    repo = _repo(tmp_path, {name: "def public_helper():\n    return 1\n"})
    (repo / name).unlink()
    _git(repo, "commit", "-q", "-a", "-m", "delete")

    assert take_away.detect(_git(repo, "diff", "HEAD~1", "HEAD")) == [
        f"remove: {name} removes public def public_helper()"
    ]


#: Config a checkout can hold that changes how git prints a patch or a name.
_OUTPUT_CONFIG = [
    None,
    ("diff.mnemonicPrefix", "true"),
    ("diff.noprefix", "true"),
    ("color.ui", "always"),
    ("color.diff", "always"),
    ("core.quotePath", "false"),
    # A converter that prints nothing, set on every .py file below.
    ("diff.tc.textconv", "sh -c true"),
]


@pytest.mark.parametrize("config", _OUTPUT_CONFIG)
@pytest.mark.parametrize("mode", [None, "GIT_LITERAL_PATHSPECS", "GIT_NOGLOB_PATHSPECS"])
def test_windows_selection_reads_every_added_name(
    odd_repo: tuple[Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
    mode: str | None,
    config: tuple[str, str] | None,
) -> None:
    from scripts import ci_test_selection as cts

    repo, base, head = odd_repo
    if config:
        (repo / ".gitattributes").write_text("*.py diff=tc\n", encoding="utf-8")
        _git(repo, "config", *config)
    if mode:
        monkeypatch.setenv(mode, "1")
    assert set(cts.windows.git_added_lines(base, head, repo)) == {*ODD, GLOB}


def test_windows_selection_keeps_a_cr_inside_an_added_line(tmp_path: Path) -> None:
    from scripts import ci_test_selection as cts

    repo = _repo(tmp_path, {"a.py": "a = 0\n"})
    head = _commit(repo, {"a.py": CR_FORGED + "\nimport later\n"}, "edit")
    added = cts.windows.git_added_lines("HEAD~1", head, repo)
    assert added == {"a.py": CR_FORGED + "\nimport later\n"}


def test_windows_selection_never_reads_a_hunk_line_as_a_file_header() -> None:
    from scripts import ci_test_selection as cts

    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1,2 @@\n+++ b/b.py\n+after\n"
    assert cts.windows.added_lines(diff) == {"a.py": "++ b/b.py\nafter\n"}


def test_test_map_name_status_reads_every_name(odd_repo: tuple[Path, str, str]) -> None:
    from scripts import ci_test_map as ctm

    repo, base, head = odd_repo
    rows = ctm.parse_name_status(ctm.git_name_status(base, head, repo))
    assert {paths[-1] for _status, paths in rows} == {*ODD, GLOB}


#: A caller's export of one of these, which git refuses beside ``--literal-pathspecs``.
_PATHSPEC_MODES = [
    None,
    "GIT_LITERAL_PATHSPECS",
    "GIT_GLOB_PATHSPECS",
    "GIT_NOGLOB_PATHSPECS",
    "GIT_ICASE_PATHSPECS",
]


@pytest.mark.parametrize("config", _OUTPUT_CONFIG)
@pytest.mark.parametrize("mode", _PATHSPEC_MODES)
def test_test_map_reads_the_hunks_of_one_file_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str | None,
    config: tuple[str, str] | None,
) -> None:
    from scripts import ci_test_map as ctm

    two = "def kept():\n    return 1\n\n\ndef other():\n    return 2\n"
    repo = _repo(tmp_path, {GLOB: two, DECOY: "x = 1\n"})
    base = _git(repo, "rev-parse", "HEAD").strip()
    # DECOY's hunk adds its lines 2 and 3; read as GLOB's, they would land in `kept`
    # and on the blank line after it.
    _commit(
        repo, {GLOB: two.replace("return 2", "return 3"), DECOY: "x = 1\ny = 2\nz = 3\n"}, "edit"
    )

    if config:
        (repo / ".gitattributes").write_text("*.py diff=tc\n", encoding="utf-8")
        _git(repo, "config", *config)
    if mode:
        monkeypatch.setenv(mode, "1")
    touched = ctm.changed_functions(base, "HEAD", [("M", [GLOB])], {"functions": {GLOB: {}}}, repo)
    assert touched == {GLOB: {"other"}}


def test_test_map_keeps_hunks_apart_under_inter_hunk_context(tmp_path: Path) -> None:
    """``diff.interHunkContext`` fuses nearby ``-U0`` hunks, so the lines between two
    edits would read as changed and the fused range would cross both functions."""
    from scripts import ci_test_map as ctm

    two = "def kept():\n    return 1\n\n\ndef other():\n    return 2\n"
    repo = _repo(tmp_path, {GLOB: two})
    base = _git(repo, "rev-parse", "HEAD").strip()
    _commit(repo, {GLOB: two.replace("return 1", "return 3").replace("return 2", "return 4")}, "e")
    _git(repo, "config", "diff.interHunkContext", "5")
    touched = ctm.changed_functions(base, "HEAD", [("M", [GLOB])], {"functions": {GLOB: {}}}, repo)
    assert touched == {GLOB: {"kept", "other"}}


def test_test_selection_lists_every_test_file(tmp_path: Path) -> None:
    from scripts import ci_test_selection as cts

    stems = ("plain", "sp ace", 'say"hi"', "caf\u00e9", "carriage\rreturn")
    tests = [f"test/test_{stem}.py" for stem in stems]
    repo = _repo(tmp_path, {name: "x = 1\n" for name in tests})
    assert sorted(cts.git_test_files(repo)) == sorted(tests)


def test_main_red_skip_reads_every_changed_name(
    odd_repo: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    skip = _load("scripts/ci_main_red_skip.py", "ci_main_red_skip_names")
    repo, base, _head = odd_repo
    monkeypatch.chdir(repo)
    assert skip.changed_paths(base) == {*ODD, GLOB, DECOY}


def test_sibling_list_check_reads_every_changed_name(
    odd_repo: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_names")
    repo, base, head = odd_repo
    monkeypatch.chdir(repo)
    assert sibling.changed_paths(base, head) == {*ODD, GLOB}


def test_sibling_list_check_takes_the_one_line_spelling_of_a_changed_name(
    odd_repo: tuple[Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_spelled")
    repo, base, head = odd_repo
    monkeypatch.chdir(repo)
    lines = "\n".join(
        f"Sibling: {sibling.shown(name)} -- changed here" for name in ("new\nline.py", "plain.py")
    )
    body = f"## Sibling sweep\n\nSwept: `git grep -n x`\n{lines}\n"
    for key, value in {
        "PR_TITLE": "fix: x",
        "PR_BODY": body,
        "MERGE_BASE": base,
        "HEAD_SHA": head,
    }.items():
        monkeypatch.setenv(key, value)

    sibling.main()
    out = capsys.readouterr().out
    assert "new\\nline.py" not in out
    assert "'plain.py' is not in the head tree or the diff" in out


def test_backend_lint_scope_reads_every_name_a_merge_changes(tmp_path: Path) -> None:
    scope = _load(".github/scripts/backend_lint_scope.py", "backend_lint_scope_names")
    repo = _repo(tmp_path, {"README.md": "hi\n"})
    _git(repo, "checkout", "-q", "-b", "side")
    _commit(repo, {name: "x = 2\n" for name in (*ODD, GLOB)}, "edit")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "side")
    assert set(scope.changed_paths(cwd=str(repo)) or []) == {*ODD, GLOB}


@pytest.mark.parametrize(
    "rel",
    [
        "scripts/check_brand_name.py",
        "scripts/check_harness_parity.py",
        "scripts/check_memory_store_seam.py",
    ],
)
def test_tree_scans_list_every_tracked_name(
    rel: str, odd_repo: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _load(rel, Path(rel).stem + "_names")
    repo, _base, _head = odd_repo
    monkeypatch.setattr(gate, "REPO_ROOT", repo)
    monkeypatch.setattr(gate, "in_scope", lambda _path: True)
    assert set(gate.tracked_files()) == {*ODD, GLOB, DECOY}


def test_repo_top_level_reads_every_entry(odd_repo: tuple[Path, str, str]) -> None:
    reads = _load("scripts/check_cwd_relative_repo_reads.py", "check_cwd_relative_repo_reads_names")
    repo, _base, _head = odd_repo
    assert reads.repo_top_level(repo) == {name.split("/")[0] for name in (*ODD, GLOB, DECOY)}


@pytest.mark.parametrize("mode", _PATHSPEC_MODES)
def test_tips_catalog_dates_a_file_by_its_own_commits(
    odd_repo: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    tips = _load("scripts/generate_tips_catalog.py", "generate_tips_catalog_names")
    repo, _base, head = odd_repo
    own = float(_git(repo, "show", "-s", "--format=%ct", head).strip())
    if mode:
        monkeypatch.setenv(mode, "1")
    assert tips._get_git_mtime(repo / GLOB) == own


def test_diff_signals_reads_quoted_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signals = load_skill_script(
        "prepare_pr_diff_signals_names", PREPARE_PR / "scripts" / "diff_signals.py"
    )
    repo = _repo(tmp_path, {"README.md": "hi\n"})
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _commit(repo, {"config/caf\u00e9.yaml": "a: 1\n"}, "config")
    monkeypatch.chdir(repo)

    assert signals.main(["diff_signals.py", "main"]) == 0
    assert "! config/infra file changed" in capsys.readouterr().out
    listing = _git(repo, "diff", "--name-status", "HEAD~1", "HEAD")
    assert signals.changed_paths(listing) == ["config/caf\u00e9.yaml"]


def test_diff_signals_body_check_keeps_a_last_name_that_ends_in_a_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signals = load_skill_script(
        "prepare_pr_diff_signals_space", PREPARE_PR / "scripts" / "diff_signals.py"
    )
    repo = _repo(tmp_path, {"README.md": "hi\n"})
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _commit(repo, {"notes/plan ": "a\n"}, "a name ending in a space")
    (repo / ".git" / signals.BODY_FILENAME).write_text("## What changed\n\nNothing.\n")
    monkeypatch.chdir(repo)

    signals.main(["diff_signals.py", "main", "--check-body"])
    out = capsys.readouterr().out
    assert "    notes/plan \n" in out
    assert "A\tnotes/plan \n" in out


def test_diff_signals_takes_a_body_that_names_the_quoted_spelling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    signals = load_skill_script(
        "prepare_pr_diff_signals_quoted", PREPARE_PR / "scripts" / "diff_signals.py"
    )
    listing = 'M\t"src/kiro_crew/tab\\there.py"'
    named = '## What changed\n\n`"src/kiro_crew/tab\\there.py"` reads its input.\n'
    assert signals.unaccounted_areas(signals.changed_paths(listing), named) == []

    signals.check_body("## What changed\n\nNothing.\n", listing)
    out = capsys.readouterr().out
    assert '    "src/kiro_crew/tab\\there.py"\n' in out
    assert signals.shown("tab\there.py") == _load("scripts/git_names.py", "git_names_ds").shown(
        "tab\there.py"
    )


def test_pr_hygiene_feeds_the_take_away_check_a_pinned_diff() -> None:
    workflow = (ROOT / ".github" / "workflows" / "pr-hygiene.yml").read_text(encoding="utf-8")
    step = workflow[: workflow.index("take_away_check.py")]
    command = step[step.rindex("git -c diff.renameLimit=1000 diff") :]
    for flag in (
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--find-renames",
        "--src-prefix=a/",
        "--dst-prefix=b/",
    ):
        assert flag in command, flag


def test_tips_catalog_date_read_runs_no_signature_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signed commit under log.showSignature would start the configured gpg."""
    tips = _load("scripts/generate_tips_catalog.py", "generate_tips_catalog_sig")
    seen: list[list[str]] = []

    def record(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "1\n", "")

    monkeypatch.setattr(tips.subprocess, "run", record)
    tips._get_git_mtime(tmp_path / "doc.md")
    argv = seen[0]
    assert argv[argv.index("log.showSignature=false") - 1] == "-c"
    assert argv.index("log.showSignature=false") < argv.index("log")


@pytest.mark.parametrize("mode", _PATHSPEC_MODES)
def test_resolve_profile_lists_every_profile_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    profile = load_skill_script(
        "prepare_pr_resolve_profile_names", PREPARE_PR / "scripts" / "resolve_profile.py"
    )
    stems = ("plain", 'say"hi"', "caf\u00e9", " lead", "carriage\rreturn")
    files = [f"prof/{stem}.toml" for stem in stems]
    repo = _repo(tmp_path, {name: "x = 1\n" for name in files})
    if mode:
        # ls-tree refuses a path under the glob and icase modes.
        monkeypatch.setenv(mode, "1")
    assert sorted(profile._ref_ls(str(repo), "HEAD", "prof/")) == sorted(files)


def test_update_check_compares_an_assume_unchanged_quoted_name(
    odd_repo: tuple[Path, str, str],
) -> None:
    from kiro_crew.platform import update_governance

    repo, _base, _head = odd_repo
    _git(repo, "update-index", "--assume-unchanged", "caf\u00e9.py", 'say"hi".py')
    assert update_governance.hidden_worktree_edits(str(repo)) == []
    (repo / 'say"hi".py').write_text("edited behind the bit\n", encoding="utf-8")
    assert update_governance.hidden_worktree_edits(str(repo)) == ['say"hi".py']


def _ratchet_scope(repo: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """``scripts/ratchet_scope.py`` pointed at *repo*. Its own git calls inherit the
    process environment, so an exported git location is dropped for the test."""
    from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS

    for var in _GIT_LOCATION_VARS:
        monkeypatch.delenv(var, raising=False)
    scope = _load("scripts/ratchet_scope.py", "ratchet_scope_names")
    monkeypatch.setattr(scope, "ROOT", repo)
    return scope


@pytest.mark.parametrize("config", _OUTPUT_CONFIG)
def test_ratchet_scope_reads_the_added_lines_of_every_name(
    odd_repo: tuple[Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
    config: tuple[str, str] | None,
) -> None:
    repo, base, _head = odd_repo
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    if config:
        (repo / ".gitattributes").write_text("*.py diff=tc\n", encoding="utf-8")
        _git(repo, "config", *config)
    scope = _ratchet_scope(repo, monkeypatch)
    added = scope.added_lines("refs/remotes/origin/main...HEAD")
    assert added == {**{name: {1} for name in (*ODD, GLOB)}, DECOY: {2, 3}}


@pytest.mark.parametrize("inserted", ["++ b/b.py", CR_FORGED], ids=["plus-line", "cr-forged"])
def test_ratchet_scope_never_reads_an_added_line_as_a_file_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inserted: str
) -> None:
    """The inserted line, read as a header, would give the next hunk to another file."""
    body = "".join(f"line {n}\n" for n in range(1, 11))
    repo = _repo(tmp_path, {"a.py": body})
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    edited = body.replace("line 1\n", f"line 1\n{inserted}\n").replace("line 9\n", "line nine\n")
    (repo / "a.py").write_text(edited, encoding="utf-8")
    scope = _ratchet_scope(repo, monkeypatch)
    assert scope.added_lines("refs/remotes/origin/main...HEAD") == {"a.py": {2, 10}}


@pytest.mark.parametrize("mode", _PATHSPEC_MODES)
def test_ratchet_scope_reads_the_added_lines_of_one_file_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    repo = _repo(tmp_path, {GLOB: "x = 1\n", DECOY: "x = 1\n"})
    base = _git(repo, "rev-parse", "HEAD").strip()
    (repo / GLOB).write_text("x = 1\ny = 2\n", encoding="utf-8")
    # Read as a glob, GLOB also matches DECOY, whose lines 2 and 3 are added.
    (repo / DECOY).write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    scope = _ratchet_scope(repo, monkeypatch)
    if mode:
        monkeypatch.setenv(mode, "1")
    assert scope.added_lines_at(base, GLOB) == {2}


def test_skill_split_reads_every_skill_at_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    split = _load("scripts/check_skill_split.py", "check_skill_split_names")
    stems = ("plain", "sp ace", 'say"hi"', "caf\u00e9", "carriage\rreturn")
    cores = {stem: f"src/kiro_crew/builtin_skills/{stem}/SKILL.md" for stem in stems}
    repo = _repo(tmp_path, {core: "# s\n\nkeep me\nlose me\n" for core in cores.values()})
    for core in cores.values():
        (repo / core).write_text("# s\n\nkeep me\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    assert sorted(split._base_skill_files("HEAD")) == sorted(cores.values())
    assert split.main(["--base", "HEAD"]) == 1
    lost = [line for line in capsys.readouterr().out.split("\n") if line.startswith("MISSING ")]
    assert sorted(lost) == sorted(f"MISSING {stem}: lose me" for stem in stems)


def test_fix_contract_judges_every_changed_and_untracked_name(
    odd_repo: tuple[Path, str, str],
) -> None:
    contract = load_skill_script(
        "check_fix_contract_names",
        ROOT / "src/kiro_crew/builtin_skills/security-conductor/scripts/check_fix_contract.py",
    )
    repo, base, _head = odd_repo
    (repo / "sp ace.py").write_text("x = 3\n", encoding="utf-8")
    untracked = ("un caf\u00e9.py", 'un"q".py', "un\rcr.py")
    for name in untracked:
        (repo / name).write_text("u\n", encoding="utf-8")
    tracked = {contract.normalise_path(name) for name in (*ODD, GLOB, DECOY)}

    committed, working, problem = contract.changed_paths(repo, base)
    assert (sorted(committed), working, problem) == (sorted(tracked), ["sp ace.py"], "")
    assert sorted(contract.untracked_paths(repo)[0]) == sorted(untracked)
    assert contract.tracked_paths(repo) == (tracked, "")


#: Exported by a hook or launcher for its own checkout, each would make a reader read
#: another repository or index; a trace written to stdout lands in the output parsed.
_FOREIGN_GIT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_TRACE", "GIT_TRACE2")


def test_runner_envs_drop_relocation_and_trace_variables() -> None:
    names = _load("scripts/git_names.py", "git_names_foreign_env")
    tool_argv = load_skill_script(
        "prepare_pr_tool_argv_foreign_env", PREPARE_PR / "scripts" / "_tool_argv.py"
    )
    environ = {key: "x" for key in _FOREIGN_GIT_ENV} | {"GIT_CONFIG_COUNT": "0", "PATH": "/bin"}
    for env in (names.git_env(environ), tool_argv.git_output_env(environ)):
        assert env == {"GIT_CONFIG_COUNT": "0", "PATH": "/bin"}


@pytest.mark.parametrize("key", ["GIT_DIR", "GIT_TRACE"])
def test_readers_read_the_repository_they_run_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    odd_repo: tuple[Path, str, str],
    key: str,
) -> None:
    skip = _load("scripts/ci_main_red_skip.py", "ci_main_red_skip_foreign_env")
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_foreign_env")
    repo, base, head = odd_repo
    (tmp_path / "elsewhere").mkdir()
    other = _repo(tmp_path / "elsewhere", {"other.py": "x = 1\n"})
    monkeypatch.chdir(repo)
    monkeypatch.setenv(key, str(other / ".git") if key == "GIT_DIR" else "/dev/stdout")
    assert skip.changed_paths(base) == {*ODD, GLOB, DECOY}
    assert sibling.changed_paths(base, head) == {*ODD, GLOB}


def _gitlink_repo(tmp_path: Path) -> tuple[Path, str]:
    """``(repo, base)``: ``base..HEAD`` moves a gitlink whose ``.gitmodules`` entry, in
    the tree itself, says ``ignore = all``."""
    repo = _repo(tmp_path, {".gitmodules": '[submodule "sm"]\n\tpath = sm\n\turl = ./sm\n'})
    one = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{one},sm")
    _git(repo, "commit", "-q", "-m", "gitlink")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "update-index", "--cacheinfo", f"160000,{base},sm")
    (repo / ".gitmodules").write_text(
        '[submodule "sm"]\n\tpath = sm\n\turl = ./sm\n\tignore = all\n', encoding="utf-8"
    )
    _git(repo, "add", ".gitmodules")
    _git(repo, "commit", "-q", "-m", "move it, ignored")
    return repo, base


def test_readers_list_a_gitlink_the_tree_says_to_ignore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skip = _load("scripts/ci_main_red_skip.py", "ci_main_red_skip_gitlink")
    sibling = _load(".github/scripts/sibling_list_check.py", "sibling_list_check_gitlink")
    repo, base = _gitlink_repo(tmp_path)
    monkeypatch.chdir(repo)
    # Positive control: plain git leaves the gitlink out.
    assert "sm" not in _git(repo, "diff", "--name-only", base, "HEAD").split()
    assert skip.changed_paths(base) == {".gitmodules", "sm"}
    assert sibling.changed_paths(base, "HEAD") == {".gitmodules", "sm"}


def test_patch_runners_pin_the_diff_algorithm_and_list_every_gitlink() -> None:
    names = _load("scripts/git_names.py", "git_names_patch_options")
    tool_argv = load_skill_script(
        "prepare_pr_tool_argv_options", PREPARE_PR / "scripts" / "_tool_argv.py"
    )
    wanted = ["--ignore-submodules=none", "--diff-algorithm=myers", "--indent-heuristic"]
    for argv in (names.git_argv("diff", "HEAD"), tool_argv.git_output(["git", "log", "HEAD"])):
        assert all(flag in argv for flag in wanted), argv
    assert list(names._PATCH_OPTIONS) == list(tool_argv._PATCH_OPTIONS)


def test_remote_git_panel_reads_its_own_root_with_a_short_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.remote_session import workspace_tools as wt

    repo = _repo(tmp_path, {"a.txt": "a\n"})
    (tmp_path / "elsewhere").mkdir()
    other = _repo(tmp_path / "elsewhere", {"b.txt": "b\n"})
    _git(other, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    _git(repo, "config", "core.abbrev", "no")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    rows = wt.browse(wt.Workspace(str(repo)), {"op": "git_log"})["output"].splitlines()
    assert [row.split("\t")[3] for row in rows] == ["base"]
    assert len(rows[0].split("\t")[0]) < 40
