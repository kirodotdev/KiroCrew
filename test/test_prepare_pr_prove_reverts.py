"""Tests for how prepare-pr prove builds and applies production reverts."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from functools import partial
from pathlib import Path

import pytest
from prepare_pr_prove_helpers import _repo_template  # noqa: F401 - autouse fixture
from prepare_pr_prove_helpers import (
    _ADDED_TEST,
    _FIXED_LINE,
    _FIXED_MOD,
    _FIXED_TEST,
    _LIMITS,
    _PNG,
    _READER_PROVEN_LINE,
    _TEST_ONLY_LINE,
    EXIT_NOT_PROVEN,
    EXIT_NOTHING_TO_PROVE,
    EXIT_PROVEN,
    PROVE,
    _a_test_that_checks_the_rename_and_content,
    _a_test_that_reads_bytes,
    _a_test_that_the_old_path_is_gone,
    _commit_files,
    _git,
    _load_prove,
    _repo,
)
from python_script_child import PythonScriptChild

# A cold interpreter start per case, fanned out to several workers at once, stalls a
# whole shard (D8). So every prove.py run here goes through one child, and the group
# keeps the module, with the pytest runs prove.py starts, on one worker.
pytestmark = pytest.mark.xdist_group(name="prepare_pr_prove_reverts_child")

_PROVE_CHILD = PythonScriptChild(PROVE)


@pytest.fixture(scope="module", autouse=True)
def _prove_child():
    """Stop the module's one prove.py child after its last case."""
    yield
    _PROVE_CHILD.close()


def _run(repo: Path, *extra: str) -> subprocess.CompletedProcess:
    return _PROVE_CHILD.run(["--base", "main", *extra], cwd=str(repo))


def test_per_hunk_names_the_hunk_no_test_catches(tmp_path: Path) -> None:
    """Whole-diff mode cannot see a partially-tested change; per-hunk can.

    Both buggy functions must exist on the BASE commit so the feature diff is two
    separate hunks in one file.  Introducing the second function on the branch
    would make the diff one large hunk and there would be nothing to attribute.
    """
    repo = tmp_path / "two"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    # Two independent off-by-ones, far enough apart to stay separate hunks.
    (repo / "mod.py").write_text(
        "def last_char(s):\n    return s[len(s) - 2]\n"
        + "\n" * 12
        + "def second_char(s):\n    return s[2]\n"
    )
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "two bugs")
    _git(repo, "checkout", "-q", "-b", "feature")

    (repo / "mod.py").write_text(
        "def last_char(s):\n    return s[len(s) - 1]\n"
        + "\n" * 12
        + "def second_char(s):\n    return s[1]\n"
    )
    # Only the first fix is covered.
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix both, test one")

    r = _run(repo, "--per-hunk")
    assert r.returncode == EXIT_NOT_PROVEN, r.stdout + r.stderr
    assert "uncaught: mod.py:" in r.stdout


def test_split_hunks_repeats_the_file_header_for_each_hunk() -> None:
    """Each emitted patch must carry its file header or git apply cannot place it."""
    prove = _load_prove()

    patch = (
        "diff --git a/mod.py b/mod.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/mod.py\n"
        "+++ b/mod.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-a\n"
        "+b\n"
        "@@ -20,2 +20,2 @@\n"
        "-c\n"
        "+d\n"
    )
    hunks = prove.split_hunks(patch)
    assert [label for label, _, _ in hunks] == ["mod.py:1", "mod.py:20"]
    for _, path, text in hunks:
        assert path == "mod.py"
        assert text.startswith("diff --git a/mod.py b/mod.py")
        assert text.count("@@ -") == 1


def test_split_hunks_separates_rename_mode_and_content_mutations() -> None:
    prove = _load_prove()
    rename = (
        "diff --git a/limits.cfg b/config/limits.cfg\n"
        "similarity index 90%\n"
        "rename from limits.cfg\n"
        "rename to config/limits.cfg\n"
    )
    mode = (
        "diff --git a/config/limits.cfg b/config/limits.cfg\n"
        "old mode 100644\n"
        "new mode 100755\n"
    )
    first = (
        "diff --git a/config/limits.cfg b/config/limits.cfg\n"
        "--- a/config/limits.cfg\n"
        "+++ b/config/limits.cfg\n"
        "@@ -1 +1 @@\n"
        "-key1 = 1\n"
        "+key1 = 2\n"
    )
    second = (
        "diff --git a/config/limits.cfg b/config/limits.cfg\n"
        "--- a/config/limits.cfg\n"
        "+++ b/config/limits.cfg\n"
        "@@ -20 +20 @@\n"
        "-key20 = 20\n"
        "+key20 = 21\n"
    )
    patch = (
        "diff --git a/limits.cfg b/config/limits.cfg\n"
        "old mode 100644\n"
        "new mode 100755\n"
        "similarity index 90%\n"
        "rename from limits.cfg\n"
        "rename to config/limits.cfg\n"
        "index 1111111..2222222\n"
        "--- a/limits.cfg\n"
        "+++ b/config/limits.cfg\n"
        + first.split("+++ b/config/limits.cfg\n", 1)[1]
        + second.split("+++ b/config/limits.cfg\n", 1)[1]
    )

    assert prove.split_hunks(patch) == [
        ("config/limits.cfg (rename)", "config/limits.cfg", rename),
        ("config/limits.cfg (mode)", "config/limits.cfg", mode),
        ("config/limits.cfg:1", "config/limits.cfg", first),
        ("config/limits.cfg:20", "config/limits.cfg", second),
    ]


def test_split_hunks_separates_mode_metadata_from_content_hunks() -> None:
    prove = _load_prove()
    mode = "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"
    first = (
        "diff --git a/run.sh b/run.sh\n"
        "--- a/run.sh\n"
        "+++ b/run.sh\n"
        "@@ -1 +1 @@\n"
        "-echo one\n"
        "+echo two\n"
    )
    second = (
        "diff --git a/run.sh b/run.sh\n"
        "--- a/run.sh\n"
        "+++ b/run.sh\n"
        "@@ -20 +20 @@\n"
        "-echo twenty\n"
        "+echo twenty-one\n"
    )
    patch = (
        mode
        + "index 1111111..2222222\n"
        + "--- a/run.sh\n"
        + "+++ b/run.sh\n"
        + first.split("+++ b/run.sh\n", 1)[1]
        + second.split("+++ b/run.sh\n", 1)[1]
    )

    assert prove.split_hunks(patch) == [
        ("run.sh (mode)", "run.sh", mode),
        ("run.sh:1", "run.sh", first),
        ("run.sh:20", "run.sh", second),
    ]


def test_split_hunks_reheads_binary_content_with_its_full_index() -> None:
    prove = _load_prove()
    index = (
        "index 1111111111111111111111111111111111111111"
        "..2222222222222222222222222222222222222222\n"
    )
    mode = "diff --git a/tool.bin b/tool.bin\nold mode 100644\nnew mode 100755\n"
    binary = (
        "diff --git a/tool.bin b/tool.bin\n" + index + "GIT binary patch\n"
        "literal 9\n"
        "QcmYdEOi4{qNKVUR000F94*&oF\n"
        "\n"
        "literal 9\n"
        "QcmYdEOi4{qNKVUR000F94*&oF\n"
        "\n"
    )
    patch = (
        "diff --git a/tool.bin b/tool.bin\n"
        "old mode 100644\n"
        "new mode 100755\n" + index + binary.split(index, 1)[1]
    )

    assert prove.split_hunks(patch) == [
        ("tool.bin (mode)", "tool.bin", mode),
        ("tool.bin", "tool.bin", binary),
    ]


def test_split_hunks_keeps_a_type_change_pair_as_one_patch() -> None:
    prove = _load_prove()
    deleted = (
        "diff --git a/thing.cfg b/thing.cfg\n"
        "deleted file mode 100644\n"
        "index 1111111..0000000\n"
        "--- a/thing.cfg\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-value\n"
    )
    added = (
        "diff --git a/thing.cfg b/thing.cfg\n"
        "new file mode 120000\n"
        "index 0000000..2222222\n"
        "--- /dev/null\n"
        "+++ b/thing.cfg\n"
        "@@ -0,0 +1 @@\n"
        "+target.cfg\n"
    )

    assert prove.split_hunks(deleted + added) == [("thing.cfg", "thing.cfg", deleted + added)]


_EDIT_AT_LINE_4 = "@@ -4 +4 @@\n-key3 = 3\n+key3 = 33\n"
_NAMESAKE_EDIT = (
    "diff --git a/y.cfg b/y.cfg\n"
    "index 645ffe4..6e34a1a 100644\n"
    "--- a/y.cfg\n"
    "+++ b/y.cfg\n"
    "@@ -6 +6 @@\n"
    "-other5 = 5\n"
    "+other5 = 55\n"
)


@pytest.mark.parametrize(
    ("patch", "expected", "labels"),
    [
        pytest.param(
            "diff --git a/old.cfg b/x b/y.cfg\n"
            "similarity index 94%\n"
            "rename from old.cfg\n"
            "rename to x b/y.cfg\n"
            "index c0c1401..da7921b 100644\n"
            "--- a/old.cfg\n"
            "+++ b/x b/y.cfg\t\n" + _EDIT_AT_LINE_4 + _NAMESAKE_EDIT,
            [
                "diff --git a/old.cfg b/x b/y.cfg\n"
                "similarity index 94%\n"
                "rename from old.cfg\n"
                "rename to x b/y.cfg\n",
                "diff --git a/x b/y.cfg b/x b/y.cfg\n--- a/x b/y.cfg\n+++ b/x b/y.cfg\n"
                + _EDIT_AT_LINE_4,
                _NAMESAKE_EDIT,
            ],
            ["x b/y.cfg (rename)", "x b/y.cfg:4", "y.cfg:6"],
            id="moved-beside-the-file-its-tail-names",
        ),
        pytest.param(
            "diff --git a/x b/run.sh b/x b/run.sh\n"
            "old mode 100644\n"
            "new mode 100755\n"
            "index c0c1401..da7921b\n"
            "--- a/x b/run.sh\t\n"
            "+++ b/x b/run.sh\t\n" + _EDIT_AT_LINE_4,
            [
                "diff --git a/x b/run.sh b/x b/run.sh\nold mode 100644\nnew mode 100755\n",
                "diff --git a/x b/run.sh b/x b/run.sh\n--- a/x b/run.sh\n+++ b/x b/run.sh\n"
                + _EDIT_AT_LINE_4,
            ],
            ["x b/run.sh (mode)", "x b/run.sh:4"],
            id="mode-change-and-edit",
        ),
        pytest.param(
            "diff --git a/x b/y b/x b/y\n"
            "index 645ffe4..6e34a1a 100644\n"
            "--- a/x b/y\t\n"
            "+++ b/x b/y\t\n" + _EDIT_AT_LINE_4 + "diff --git a/x b/y b/x b/y\n"
            "similarity index 94%\n"
            "rename from x\n"
            "rename to y b/x b/y\n"
            "index c0c1401..da7921b 100644\n"
            "--- a/x\n"
            "+++ b/y b/x b/y\t\n" + _EDIT_AT_LINE_4,
            [
                "diff --git a/x b/y b/x b/y\n"
                "index 645ffe4..6e34a1a 100644\n"
                "--- a/x b/y\t\n"
                "+++ b/x b/y\t\n" + _EDIT_AT_LINE_4,
                "diff --git a/x b/y b/x b/y\n"
                "similarity index 94%\n"
                "rename from x\n"
                "rename to y b/x b/y\n",
                "diff --git a/y b/x b/y b/y b/x b/y\n"
                "--- a/y b/x b/y\n"
                "+++ b/y b/x b/y\n" + _EDIT_AT_LINE_4,
            ],
            ["x b/y:4", "y b/x b/y (rename)", "y b/x b/y:4"],
            id="rename-printing-a-modified-file's-line",
        ),
        pytest.param(
            "diff --git a/x b/y b/z\n"
            "similarity index 94%\n"
            "rename from x\n"
            "rename to y b/z\n"
            "index c0c1401..da7921b 100644\n"
            "--- a/x\n"
            "+++ b/y b/z\t\n" + _EDIT_AT_LINE_4 + "diff --git a/x b/y b/z\n"
            "similarity index 97%\n"
            "rename from x b/y\n"
            "rename to z\n"
            "index 645ffe4..6e34a1a 100644\n"
            "--- a/x b/y\t\n"
            "+++ b/z\n" + _EDIT_AT_LINE_4,
            [
                "diff --git a/x b/y b/z\nsimilarity index 94%\nrename from x\nrename to y b/z\n",
                "diff --git a/y b/z b/y b/z\n--- a/y b/z\n+++ b/y b/z\n" + _EDIT_AT_LINE_4,
                "diff --git a/x b/y b/z\nsimilarity index 97%\nrename from x b/y\nrename to z\n",
                "diff --git a/z b/z\n--- a/z\n+++ b/z\n" + _EDIT_AT_LINE_4,
            ],
            ["y b/z (rename)", "y b/z:4", "z (rename)", "z:4"],
            id="two-renames-printing-one-line",
        ),
    ],
)
def test_split_hunks_reverts_a_path_holding_b_slash_by_itself(
    patch: str, expected: list[str], labels: list[str]
) -> None:
    """A path that holds `` b/`` is headed at its own name, grouped with no other file
    and named by its labels."""
    prove = _load_prove()

    hunks = prove.split_hunks(patch)

    assert [text for _, _, text in hunks] == expected
    assert [label for label, _, _ in hunks] == labels


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        pytest.param(
            ["diff --git a/x b/y b/z\n", "rename from x b/y\n", "rename to z\n"], "z", id="rename"
        ),
        pytest.param(
            ["diff --git a/a b/a b b/a b/a b\n", "old mode 100644\n"],
            "a b/a b",
            id="both-halves-hold-b-slash",
        ),
        pytest.param(
            ['diff --git "a/q\\"t.sh" "b/q\\"t.sh"\n', "old mode 100644\n"], 'q"t.sh', id="quoted"
        ),
        pytest.param(
            [
                'diff --git "a/q\\"t" "b/q\\"t.cfg"\n',
                'rename from "q\\"t"\n',
                'rename to "q\\"t.cfg"\n',
            ],
            'q"t.cfg',
            id="quoted-rename",
        ),
        pytest.param(
            ['diff --git "a/x b/q\\fy\\001" "b/x b/q\\fy\\001"\n', "deleted file mode 100644\n"],
            "x b/q\fy\x01",
            id="quoted-with-b-slash-and-escapes",
        ),
        pytest.param(
            ['diff --git "a/q\\\\101" "b/q\\\\101"\n', "old mode 100644\n"],
            "q\\101",
            id="quoted-backslash-before-digits",
        ),
        pytest.param(
            ["diff --git a/x b/y\n", "copy from x\n", "copy to y\n"], None, id="different-halves"
        ),
    ],
)
def test_the_post_image_path_is_read_exactly_or_not_at_all(
    lines: list[str], expected: str | None
) -> None:
    assert _load_prove()._post_image_path(lines) == expected


def test_split_hunks_refuses_a_block_whose_path_it_cannot_read() -> None:
    """A guessed path would judge the revert by another file's kind."""
    prove = _load_prove()

    with pytest.raises(EnvironmentError, match="diff --git a/x b/y"):
        prove.split_hunks("diff --git a/x b/y\ncopy from x\ncopy to y\n")


def test_split_hunks_keeps_a_file_with_no_hunk_as_one_patch() -> None:
    """A binary file, a mode change and an empty file have no hunk, and are reverted whole."""
    prove = _load_prove()
    binary = (
        "diff --git a/blob.bin b/blob.bin\n"
        "index 1111111..2222222 100644\n"
        "GIT binary patch\n"
        "literal 9\n"
        "QcmYdEOi4{qNKVUR000F94*&oF\n"
        "\n"
        "literal 9\n"
        "QcmYdEOi4{qNKVUR000F94*&oF\n"
        "\n"
    )
    mode = "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755\n"
    empty = (
        "diff --git a/pkg/__init__.py b/pkg/__init__.py\n"
        "new file mode 100644\n"
        "index 0000000..e69de29\n"
    )
    text = (
        "diff --git a/mod.py b/mod.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/mod.py\n"
        "+++ b/mod.py\n"
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )

    hunks = prove.split_hunks(binary + mode + empty + text)

    assert hunks == [
        ("blob.bin", "blob.bin", binary),
        ("run.sh", "run.sh", mode),
        ("pkg/__init__.py", "pkg/__init__.py", empty),
        ("mod.py:1", "mod.py", text),
    ]


def test_split_hunks_breaks_lines_only_at_a_newline() -> None:
    """A file git diffs as text, such as a binary file under a ``diff`` attribute, can hold
    a carriage return, a form feed or another character splitlines() breaks on. A piece
    after one of them that starts like a hunk or a file header is still the same line."""
    prove = _load_prove()
    patch = (
        "diff --git a/blob.dat b/blob.dat\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        "+++ b/blob.dat\n"
        "@@ -0,0 +1,2 @@\n"
        "+\x00\x01 weights\r@@ -1 +1 @@\x0c\x02\n"
        "+\x1ediff --git a/x b/x\u2028end\n"
    )

    assert prove.split_hunks(patch) == [("blob.dat:1", "blob.dat", patch)]


def test_git_apply_feeds_the_patch_as_the_exact_bytes(monkeypatch, tmp_path: Path) -> None:
    """The revert and the restore must hand git apply the patch's own bytes.

    A text-mode pipe on Windows writes every ``\\n`` as ``\\r\\n``, so an LF patch
    reaches git as CRLF and no hunk applies to the LF files.  The fake below does
    what such a pipe does to a str input, so a text-mode caller fails here on any
    platform; a bytes caller passes through untouched.
    """
    prove = _load_prove()
    patch = "diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-a\n+b\n"
    seen: list[bytes] = []

    def fake_run(cmd, **kwargs):
        data = kwargs.get("input")
        if isinstance(data, str) or kwargs.get("text") or kwargs.get("encoding"):
            data = str(data).replace("\n", "\r\n").encode("utf-8")
        seen.append(data)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(prove.subprocess, "run", fake_run)
    for args in (["-R"], []):
        r = prove._git_apply(args, patch, tmp_path)
        assert r.returncode == 0
    assert seen == [patch.encode("utf-8")] * 2
    assert all(b"\r" not in data for data in seen)


def test_a_crlf_production_file_round_trips_through_the_revert(tmp_path: Path) -> None:
    """A diff of a CRLF file must keep its CRs on the way to git apply.

    Capturing the diff in text mode reads it with universal newlines, which
    turns ``\\r\\n`` into ``\\n`` on every platform; the stripped patch does not
    match the file and the revert fails with "patch does not apply".
    """
    repo = tmp_path / "crlf"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / ".gitattributes").write_bytes(b"mod.py -text\n")
    (repo / "mod.py").write_bytes(b"def last_char(s):\r\n    return s[len(s) - 2]\r\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "mod.py").write_bytes(b"def last_char(s):\r\n    return s[len(s) - 1]\r\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
    )
    _git(repo, "commit", "-aqm", "fix off-by-one")

    r = _run(repo)
    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr


_PER_HUNK_VALUES = "".join(f"key{n} = {n}\n" for n in range(40))
_PER_HUNK_EDITED = _PER_HUNK_VALUES.replace("key3 = 3", "key3 = 33").replace(
    "key30 = 30", "key30 = 300"
)
_WINDOWS_MODE_SKIP = pytest.mark.skipif(
    sys.platform == "win32", reason="git ignores executable-bit changes on Windows"
)
_WINDOWS_SYMLINK_SKIP = pytest.mark.skipif(
    sys.platform == "win32", reason="creating symlinks requires an optional Windows privilege"
)


def _file_side_test(body: str) -> str:
    return "import os\nfrom pathlib import Path\n\nHERE = Path(__file__).parent\n\n\n" + body


def _base_then_feature(repo: Path, files: dict[str, str | bytes]) -> None:
    _git(repo, "checkout", "-q", "main")
    if files:
        _commit_files(repo, files)
    _git(repo, "checkout", "-q", "-B", "feature")


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _a_mode_change(repo: Path) -> None:
    _base_then_feature(repo, {"run.sh": _PER_HUNK_VALUES})
    _make_executable(repo / "run.sh")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_executable():\n    assert os.access(HERE / 'run.sh', os.X_OK)\n"
            )
        },
    )


def _a_mode_change_and_an_edit(repo: Path) -> None:
    _base_then_feature(repo, {"run.sh": _PER_HUNK_VALUES})
    (repo / "run.sh").write_text(_PER_HUNK_EDITED, encoding="utf-8")
    _make_executable(repo / "run.sh")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_executable():\n    assert os.access(HERE / 'run.sh', os.X_OK)\n"
            )
        },
    )


def _a_move_and_a_mode_change(repo: Path) -> None:
    _base_then_feature(repo, {"run.sh": _PER_HUNK_VALUES})
    (repo / "run.sh").unlink()
    path = repo / "bin" / "run.sh"
    path.parent.mkdir(parents=True)
    path.write_text(_PER_HUNK_VALUES, encoding="utf-8")
    _make_executable(path)
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not (HERE / 'run.sh').exists()\n"
            )
        },
    )


def _an_added_file(repo: Path) -> None:
    _base_then_feature(repo, {})
    _commit_files(
        repo,
        {
            "data.cfg": _PER_HUNK_VALUES,
            "test_mod.py": _file_side_test(
                "def test_added():\n    assert (HERE / 'data.cfg').exists()\n"
            ),
        },
    )


def _a_deleted_file(repo: Path) -> None:
    _base_then_feature(repo, {"old.cfg": _PER_HUNK_VALUES})
    (repo / "old.cfg").unlink()
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_deleted():\n    assert not (HERE / 'old.cfg').exists()\n"
            )
        },
    )


def _binary_contents() -> tuple[bytes, bytes]:
    before = b"\x00\x01 weights v1 " + bytes(range(256)) * 4
    after = b"\x00\x01 weights v2 " + bytes(range(256)) * 4
    return before, after


def _a_binary_move_and_change(repo: Path) -> None:
    before, after = _binary_contents()
    _base_then_feature(repo, {"w.bin": before})
    (repo / "w.bin").unlink()
    path = repo / "model" / "w.bin"
    path.parent.mkdir()
    path.write_bytes(after)
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not (HERE / 'w.bin').exists()\n"
            )
        },
    )


def _a_binary_mode_change_and_content_change(repo: Path) -> None:
    before, after = _binary_contents()
    _base_then_feature(repo, {"tool.bin": before})
    path = repo / "tool.bin"
    path.write_bytes(after)
    _make_executable(path)
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_executable():\n    assert os.access(HERE / 'tool.bin', os.X_OK)\n"
            )
        },
    )


def _an_added_symlink(repo: Path) -> None:
    _base_then_feature(repo, {"target.cfg": _PER_HUNK_VALUES})
    os.symlink("target.cfg", repo / "link.cfg")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_link():\n    assert (HERE / 'link.cfg').is_symlink()\n"
            )
        },
    )


def _a_retargeted_symlink(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    (repo / "a.cfg").write_text(_PER_HUNK_VALUES, encoding="utf-8")
    (repo / "b.cfg").write_text(_PER_HUNK_VALUES, encoding="utf-8")
    os.symlink("a.cfg", repo / "link.cfg")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base link")
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / "link.cfg").unlink()
    os.symlink("b.cfg", repo / "link.cfg")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_target():\n    assert os.readlink(HERE / 'link.cfg') == 'b.cfg'\n"
            )
        },
    )


def _a_moved_and_retargeted_symlink(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    os.symlink("a-long-target-name-for-similarity.cfg", repo / "link.cfg")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base link")
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / "link.cfg").unlink()
    (repo / "links").mkdir()
    os.symlink("a-long-target-name-for-similarity2.cfg", repo / "links" / "link.cfg")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not os.path.lexists(HERE / 'link.cfg')\n"
            )
        },
    )


def _a_file_replaced_by_a_symlink(repo: Path) -> None:
    _base_then_feature(repo, {"a.cfg": _PER_HUNK_VALUES, "thing.cfg": _PER_HUNK_VALUES})
    (repo / "thing.cfg").unlink()
    os.symlink("a.cfg", repo / "thing.cfg")
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_is_link():\n    assert (HERE / 'thing.cfg').is_symlink()\n"
            )
        },
    )


def _a_symlink_replaced_by_a_file(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    (repo / "a.cfg").write_text(_PER_HUNK_VALUES, encoding="utf-8")
    os.symlink("a.cfg", repo / "thing.cfg")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base link")
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / "thing.cfg").unlink()
    _commit_files(
        repo,
        {
            "thing.cfg": _PER_HUNK_EDITED,
            "test_mod.py": _file_side_test(
                "def test_is_file():\n    assert not (HERE / 'thing.cfg').is_symlink()\n"
            ),
        },
    )


def _a_submodule_bump(
    repo: Path, *, setting: tuple[str, str] | None = None, with_caught_change: bool = False
) -> None:
    _git(repo, "checkout", "-q", "main")
    first = "1" * 40
    second = "2" * 40
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{first},sub")
    _git(repo, "commit", "-qm", "base gitlink")
    (repo / "sub").mkdir()
    _git(repo, "checkout", "-q", "-B", "feature")
    if with_caught_change:
        (repo / "mod.py").write_text(_FIXED_MOD, encoding="utf-8")
        (repo / "test_mod.py").write_text(_FIXED_TEST, encoding="utf-8")
    else:
        (repo / "test_mod.py").write_text(_ADDED_TEST, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{second},sub")
    _git(repo, "commit", "-qm", "bump gitlink")
    if setting is not None:
        _git(repo, "config", *setting)


def _a_default_submodule_bump(repo: Path) -> None:
    _a_submodule_bump(repo)


def _a_submodule_bump_with_log_setting(repo: Path) -> None:
    _a_submodule_bump(repo, setting=("diff.submodule", "log"))


def _a_submodule_bump_with_ignore_setting(repo: Path) -> None:
    _a_submodule_bump(
        repo,
        setting=("diff.ignoreSubmodules", "all"),
        with_caught_change=True,
    )


@pytest.mark.parametrize(
    ("builder", "expected_exit", "expected_uncaught", "whole_exit"),
    [
        pytest.param(_a_mode_change, EXIT_PROVEN, (), None, id="mode", marks=_WINDOWS_MODE_SKIP),
        pytest.param(
            _a_mode_change_and_an_edit,
            EXIT_NOT_PROVEN,
            ("  uncaught: run.sh:1", "  uncaught: run.sh:28"),
            None,
            id="mode-and-edit",
            marks=_WINDOWS_MODE_SKIP,
        ),
        pytest.param(
            _a_move_and_a_mode_change,
            EXIT_NOT_PROVEN,
            ("  uncaught: bin/run.sh (mode)",),
            None,
            id="rename-and-mode",
            marks=_WINDOWS_MODE_SKIP,
        ),
        pytest.param(_an_added_file, EXIT_PROVEN, (), None, id="add"),
        pytest.param(_a_deleted_file, EXIT_PROVEN, (), None, id="delete"),
        pytest.param(
            _a_binary_move_and_change,
            EXIT_NOT_PROVEN,
            ("  uncaught: model/w.bin",),
            None,
            id="binary-move-and-change",
        ),
        pytest.param(
            _a_binary_mode_change_and_content_change,
            EXIT_NOT_PROVEN,
            ("  uncaught: tool.bin",),
            None,
            id="binary-mode-and-change",
            marks=_WINDOWS_MODE_SKIP,
        ),
        pytest.param(
            _an_added_symlink,
            EXIT_PROVEN,
            (),
            None,
            id="symlink-added",
            marks=_WINDOWS_SYMLINK_SKIP,
        ),
        pytest.param(
            _a_retargeted_symlink,
            EXIT_PROVEN,
            (),
            None,
            id="symlink-retargeted",
            marks=_WINDOWS_SYMLINK_SKIP,
        ),
        pytest.param(
            _a_moved_and_retargeted_symlink,
            EXIT_NOT_PROVEN,
            ("  uncaught: links/link.cfg:1",),
            None,
            id="symlink-moved-and-retargeted",
            marks=_WINDOWS_SYMLINK_SKIP,
        ),
        pytest.param(
            _a_file_replaced_by_a_symlink,
            EXIT_PROVEN,
            (),
            None,
            id="file-to-symlink",
            marks=_WINDOWS_SYMLINK_SKIP,
        ),
        pytest.param(
            _a_symlink_replaced_by_a_file,
            EXIT_PROVEN,
            (),
            None,
            id="symlink-to-file",
            marks=_WINDOWS_SYMLINK_SKIP,
        ),
        pytest.param(
            _a_default_submodule_bump,
            EXIT_NOT_PROVEN,
            ("  uncaught: sub:1",),
            None,
            id="submodule-bump",
        ),
        pytest.param(
            _a_submodule_bump_with_log_setting,
            EXIT_NOT_PROVEN,
            ("  uncaught: sub:1",),
            EXIT_NOT_PROVEN,
            id="submodule-bump-callers-diff-submodule-log",
        ),
        pytest.param(
            _a_submodule_bump_with_ignore_setting,
            EXIT_NOT_PROVEN,
            ("  uncaught: sub:1",),
            None,
            id="submodule-bump-callers-ignore-submodules-all",
        ),
    ],
)
def test_each_per_hunk_change_kind_is_measured_independently(
    tmp_path: Path,
    builder,
    expected_exit: int,
    expected_uncaught: tuple[str, ...],
    whole_exit: int | None,
) -> None:
    repo = _repo(tmp_path)
    builder(repo)

    result = _run(repo, "--per-hunk")

    assert result.returncode == expected_exit, result.stdout + result.stderr
    assert sorted(
        line for line in result.stdout.splitlines() if line.startswith("  uncaught:")
    ) == sorted(expected_uncaught)
    if whole_exit is not None:
        whole = _run(repo)
        assert whole.returncode == whole_exit, whole.stdout + whole.stderr


def _a_move_into_a_path_holding_b_slash(repo: Path) -> None:
    other = "".join(f"other{n} = {n}\n" for n in range(40))
    _base_then_feature(repo, {"old.cfg": _PER_HUNK_VALUES, "y.cfg": other})
    (repo / "old.cfg").unlink()
    _commit_files(
        repo,
        {
            "x b/y.cfg": _PER_HUNK_EDITED,
            "y.cfg": other.replace("other5 = 5", "other5 = 55"),
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not (HERE / 'old.cfg').exists()\n"
            ),
        },
    )


def _a_mode_change_and_an_edit_on_a_path_holding_b_slash(repo: Path) -> None:
    _base_then_feature(repo, {"x b/run.sh": _PER_HUNK_VALUES, "run.sh": _PER_HUNK_VALUES})
    path = repo / "x b" / "run.sh"
    path.write_text(_PER_HUNK_EDITED, encoding="utf-8")
    _make_executable(path)
    _commit_files(
        repo,
        {
            "test_mod.py": _file_side_test(
                "def test_executable():\n"
                "    assert os.access(HERE / 'x b' / 'run.sh', os.X_OK)\n"
            )
        },
    )


def _a_move_whose_header_reads_like_a_modified_file(repo: Path) -> None:
    other = "".join(f"other{n} = {n}\n" for n in range(40))
    _base_then_feature(repo, {"x": _PER_HUNK_VALUES, "x b/y": other})
    (repo / "x").unlink()
    _commit_files(
        repo,
        {
            "y b/x b/y": _PER_HUNK_EDITED,
            "x b/y": other.replace("other5 = 5", "other5 = 55"),
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not (HERE / 'x').exists()\n"
            ),
        },
    )


def _two_moves_whose_headers_read_alike(repo: Path) -> None:
    other = "".join(f"other{n} = {n}\n" for n in range(40))
    _base_then_feature(repo, {"x": _PER_HUNK_VALUES, "x b/y": other})
    (repo / "x").unlink()
    (repo / "x b" / "y").unlink()
    _commit_files(
        repo,
        {
            "y b/z": _PER_HUNK_EDITED,
            "z": other.replace("other5 = 5", "other5 = 55"),
            "test_mod.py": _file_side_test(
                "def test_moved():\n    assert not (HERE / 'x').exists()\n"
            ),
        },
    )


@pytest.mark.parametrize(
    ("builder", "expected_uncaught"),
    [
        pytest.param(
            _a_move_into_a_path_holding_b_slash,
            ("x b/y.cfg:1", "x b/y.cfg:28", "y.cfg:3"),
            id="move-and-edit",
        ),
        pytest.param(
            _a_mode_change_and_an_edit_on_a_path_holding_b_slash,
            ("x b/run.sh:1", "x b/run.sh:28"),
            id="mode-change-and-edit",
            marks=_WINDOWS_MODE_SKIP,
        ),
        pytest.param(
            _a_move_whose_header_reads_like_a_modified_file,
            ("x b/y:3", "y b/x b/y:1", "y b/x b/y:28"),
            id="move-printing-a-modified-file's-line",
        ),
        pytest.param(
            _two_moves_whose_headers_read_alike,
            ("y b/z:1", "y b/z:28", "z (rename)", "z:3"),
            id="two-moves-printing-one-line",
        ),
    ],
)
def test_a_file_whose_path_holds_b_slash_is_reverted_by_itself(
    tmp_path: Path, builder, expected_uncaught: tuple[str, ...]
) -> None:
    """Its edits are reverted in that file, so a test that sees only the move or the
    mode leaves them uncaught, and each uncaught line names that file."""
    repo = _repo(tmp_path)
    builder(repo)

    result = _run(repo, "--per-hunk")

    assert result.returncode == EXIT_NOT_PROVEN, result.stdout + result.stderr
    assert sorted(
        line[len("  uncaught: ") :]
        for line in result.stdout.splitlines()
        if line.startswith("  uncaught: ")
    ) == sorted(expected_uncaught)


_WINDOWS_QUOTED_NAME_SKIP = pytest.mark.skipif(
    sys.platform == "win32",
    reason="a Windows file name cannot hold a control character or a double quote",
)


def _an_edit_no_test_checks(repo: Path, name: str) -> None:
    _base_then_feature(repo, {name: _PER_HUNK_VALUES})
    _commit_files(repo, {name: _PER_HUNK_EDITED, "test_mod.py": _ADDED_TEST})


def _a_mode_change_and_an_edit_no_test_checks(repo: Path, name: str) -> None:
    _base_then_feature(repo, {name: _PER_HUNK_VALUES})
    (repo / name).write_text(_PER_HUNK_EDITED, encoding="utf-8")
    _make_executable(repo / name)
    _commit_files(repo, {"test_mod.py": _ADDED_TEST})


def _a_move_and_an_edit_no_test_checks(repo: Path, old: str, new: str) -> None:
    _base_then_feature(repo, {old: _PER_HUNK_VALUES})
    (repo / old).unlink()
    _commit_files(repo, {new: _PER_HUNK_EDITED, "test_mod.py": _ADDED_TEST})


def _a_deletion_no_test_checks(repo: Path, name: str) -> None:
    _base_then_feature(repo, {name: _PER_HUNK_VALUES})
    (repo / name).unlink()
    _commit_files(repo, {"test_mod.py": _ADDED_TEST})


@pytest.mark.parametrize(
    ("builder", "expected_exit", "expected_lines"),
    [
        pytest.param(
            partial(_an_edit_no_test_checks, name="tool b/docs/helper.py"),
            EXIT_NOT_PROVEN,
            ["  uncaught: tool b/docs/helper.py:1", "  uncaught: tool b/docs/helper.py:28"],
            id="b-slash",
        ),
        pytest.param(
            partial(_an_edit_no_test_checks, name="notes\f.md"),
            EXIT_NOTHING_TO_PROVE,
            ['  unprovable: "notes\\f.md":1', '  unprovable: "notes\\f.md":28'],
            id="form-feed",
            marks=_WINDOWS_QUOTED_NAME_SKIP,
        ),
        pytest.param(
            partial(_a_mode_change_and_an_edit_no_test_checks, name='run"me.sh'),
            EXIT_NOT_PROVEN,
            [
                '  uncaught: "run\\"me.sh" (mode)',
                '  uncaught: "run\\"me.sh":1',
                '  uncaught: "run\\"me.sh":28',
            ],
            id="double-quote",
            marks=[_WINDOWS_QUOTED_NAME_SKIP, _WINDOWS_MODE_SKIP],
        ),
        pytest.param(
            partial(_a_move_and_an_edit_no_test_checks, old="helper.py", new='tool"s/helper.py'),
            EXIT_NOT_PROVEN,
            [
                '  uncaught: "tool\\"s/helper.py" (rename)',
                '  uncaught: "tool\\"s/helper.py":1',
                '  uncaught: "tool\\"s/helper.py":28',
            ],
            id="rename",
            marks=_WINDOWS_QUOTED_NAME_SKIP,
        ),
        pytest.param(
            partial(_a_deletion_no_test_checks, name="tool b/docs/helper.py"),
            EXIT_NOT_PROVEN,
            ["  uncaught: tool b/docs/helper.py:0"],
            id="deletion",
        ),
    ],
)
def test_per_hunk_reads_a_path_that_holds_b_slash_or_that_git_quotes(
    tmp_path: Path, builder, expected_exit: int, expected_lines: list[str]
) -> None:
    """Each revert is judged by the file it reverts, so per-hunk agrees with the whole
    diff, and each line names that file as git prints it. ``docs/helper.py`` would be
    prose, and the whole quoted header names no file."""
    repo = _repo(tmp_path)
    builder(repo)

    per_hunk = _run(repo, "--per-hunk")
    whole = _run(repo)

    assert per_hunk.returncode == expected_exit, per_hunk.stdout + per_hunk.stderr
    assert [line for line in per_hunk.stdout.splitlines() if line.startswith("  ")] == (
        expected_lines
    )
    assert whole.returncode == expected_exit, whole.stdout + whole.stderr


@pytest.mark.parametrize(
    ("mode", "expected_exit"),
    [((), EXIT_PROVEN), (("--per-hunk",), EXIT_NOT_PROVEN)],
    ids=["whole-diff", "per-hunk"],
)
def test_a_rename_does_not_prove_its_content_hunks(
    tmp_path: Path, mode, expected_exit: int
) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    before = "".join(f"key{n} = {n}\n" for n in range(1, 41))
    _commit_files(repo, {"limits.cfg": before})
    _git(repo, "checkout", "-q", "-B", "feature")
    after = before.replace("key5 = 5", "key5 = 50").replace("key30 = 30", "key30 = 300")
    (repo / "limits.cfg").unlink()
    _commit_files(
        repo,
        {
            "config/limits.cfg": after,
            "test_mod.py": _a_test_that_the_old_path_is_gone("limits.cfg"),
        },
    )

    r = _run(repo, *mode)

    assert r.returncode == expected_exit, r.stdout + r.stderr
    if mode:
        assert [line for line in r.stdout.splitlines() if line.startswith("  uncaught:")] == [
            "  uncaught: config/limits.cfg:2",
            "  uncaught: config/limits.cfg:27",
        ]
    else:
        assert (
            r.stdout.rstrip()
            .splitlines()[-1]
            .startswith("Proof: PROVEN test_mod.py::test_the_old_path_is_gone (head ")
        ), r.stdout


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
@pytest.mark.parametrize(
    ("old", "new", "before", "after", "test", "expected_exit", "expected_line"),
    [
        pytest.param(
            "limits.cfg",
            "config/limits.cfg",
            _LIMITS,
            _LIMITS,
            _a_test_that_the_old_path_is_gone("limits.cfg"),
            EXIT_PROVEN,
            "Proof: PROVEN test_mod.py::test_the_old_path_is_gone (head ",
            id="renamed-file",
        ),
        pytest.param(
            "limits.cfg",
            "config/limits.cfg",
            _LIMITS,
            _LIMITS.replace("max = 9", "max = 10"),
            _a_test_that_checks_the_rename_and_content(
                "limits.cfg", "config/limits.cfg", "max = 10"
            ),
            EXIT_PROVEN,
            "Proof: PROVEN test_mod.py::test_the_rename_and_content (head ",
            id="renamed-file-with-a-change",
        ),
        pytest.param(
            "docs/old.png",
            "docs/new.png",
            _PNG,
            _PNG,
            _ADDED_TEST,
            EXIT_NOTHING_TO_PROVE,
            _TEST_ONLY_LINE,
            id="renamed-image",
        ),
    ],
)
def test_a_renamed_file_is_reverted_as_a_rename(
    tmp_path: Path,
    old: str,
    new: str,
    before: str | bytes,
    after: str | bytes,
    test: str,
    expected_exit: int,
    expected_line: str,
    mode,
) -> None:
    """A rename and each changed content hunk are caught independently."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _commit_files(repo, {old: before})
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / old).unlink()
    _commit_files(repo, {new: after, "test_mod.py": test})

    r = _run(repo, *mode)

    assert r.returncode == expected_exit, r.stdout + r.stderr
    assert r.stdout.rstrip().splitlines()[-1].startswith(expected_line), r.stdout


def test_changed_paths_names_a_rename_by_its_new_path_and_keeps_the_former_one(
    tmp_path: Path,
) -> None:
    prove = _load_prove()
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _commit_files(repo, {"limits.cfg": _LIMITS})
    _git(repo, "checkout", "-q", "-B", "feature")
    base = prove._git_ok(["rev-parse", "HEAD"], repo).strip()
    (repo / "limits.cfg").unlink()
    _commit_files(repo, {"config/limits.cfg": _LIMITS, "test_mod.py": _ADDED_TEST})

    changed, renamed_from = prove.changed_paths(repo, base, "HEAD")

    assert sorted(changed) == ["config/limits.cfg", "test_mod.py"]
    assert renamed_from == {"config/limits.cfg": "limits.cfg"}


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("color.ui", "always"),
        ("diff.noprefix", "true"),
        ("apply.whitespace", "error"),
        ("diff.context", "0"),
        ("GIT_DIFF_OPTS", "-u0"),
    ],
)
def test_the_callers_diff_and_apply_settings_do_not_shape_the_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, value: str, mode
) -> None:
    """A colored or prefix-less diff is no patch, apply.whitespace=error refuses one that
    brings back the trailing space the fix removed, and git apply refuses a diff with no
    context lines, which diff.context=0 or ``GIT_DIFF_OPTS`` in the caller's environment
    asks for. The fixed line is not the file's last, as git applies a hunk with no
    context at the end of a file."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    after_the_fix = "\n\nVERSION = 1\n"
    _commit_files(
        repo, {"mod.py": "def last_char(s):\n    return s[len(s) - 2]  \n" + after_the_fix}
    )
    _git(repo, "checkout", "-q", "-B", "feature")
    _commit_files(repo, {"mod.py": _FIXED_MOD + after_the_fix, "test_mod.py": _FIXED_TEST})
    if key.isupper():
        monkeypatch.setenv(key, value)
    else:
        _git(repo, "config", key, value)

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert r.stdout.rstrip().splitlines()[-1].startswith(_FIXED_LINE), r.stdout


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
@pytest.mark.parametrize("driver", ["diff.external", "textconv"])
def test_the_callers_diff_drivers_do_not_shape_the_patch(tmp_path: Path, driver: str, mode) -> None:
    """diff.external replaces the patch with a program's output, and a textconv filter
    replaces each side with its converted text; git apply can reverse neither."""
    repo = _repo(tmp_path)
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_mod.py": _FIXED_TEST})
    if driver == "textconv":
        info = repo / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "attributes").write_text("*.py diff=shout\n", encoding="utf-8")
        _git(repo, "config", "diff.shout.textconv", "echo")
    else:
        _git(repo, "config", "diff.external", "echo")

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert r.stdout.rstrip().splitlines()[-1].startswith(_FIXED_LINE), r.stdout


def test_the_callers_inter_hunk_context_does_not_merge_hunks_per_hunk_judges(
    tmp_path: Path,
) -> None:
    """diff.interHunkContext would join the caught fix with an unrelated change ten lines
    below it into one hunk, and the fix's test would then read as catching both."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    below = "\n" * 10 + "LIMIT = 1\n"
    _commit_files(repo, {"mod.py": "def last_char(s):\n    return s[len(s) - 2]\n" + below})
    _git(repo, "checkout", "-q", "-B", "feature")
    _commit_files(
        repo,
        {
            "mod.py": _FIXED_MOD + below.replace("LIMIT = 1", "LIMIT = 2"),
            "test_mod.py": _FIXED_TEST,
        },
    )
    _git(repo, "config", "diff.interHunkContext", "50")

    r = _run(repo, "--per-hunk")

    assert r.returncode == EXIT_NOT_PROVEN, r.stdout + r.stderr
    assert "uncaught: mod.py:" in r.stdout, r.stdout


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
def test_the_callers_diff_renames_does_not_split_a_rename(tmp_path: Path, mode) -> None:
    """diff.renames=false would list a renamed file as a delete and an add, and reverting
    the add alone leaves the former path missing."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _commit_files(repo, {"limits.cfg": _LIMITS})
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / "limits.cfg").unlink()
    _commit_files(
        repo,
        {
            "config/limits.cfg": _LIMITS,
            "test_mod.py": _a_test_that_the_old_path_is_gone("limits.cfg"),
        },
    )
    _git(repo, "config", "diff.renames", "false")

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert (
        r.stdout.rstrip()
        .splitlines()[-1]
        .startswith("Proof: PROVEN test_mod.py::test_the_old_path_is_gone (head ")
    ), r.stdout


def test_the_callers_diff_renames_does_not_list_a_renamed_test_as_deleted(
    tmp_path: Path,
) -> None:
    """diff.renames=false would list the renamed test as a delete and an add, and the
    deleted path, run as a changed test, would make the baseline read red."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    unchanged = "\n\ndef test_other():\n    assert last_char('aa') == 'a'\n"
    base_test = (repo / "test_mod.py").read_text(encoding="utf-8")
    _commit_files(repo, {"test_mod.py": base_test + unchanged})
    _git(repo, "checkout", "-q", "-B", "feature")
    (repo / "test_mod.py").unlink()
    _commit_files(repo, {"mod.py": _FIXED_MOD, "test_last_char.py": _FIXED_TEST + unchanged})
    _git(repo, "config", "diff.renames", "false")

    r = _run(repo)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert (
        r.stdout.rstrip()
        .splitlines()[-1]
        .startswith("Proof: PROVEN test_last_char.py::test_last (head ")
    ), r.stdout


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
def test_the_callers_copy_detection_does_not_reach_the_revert(tmp_path: Path, mode) -> None:
    """diff.renames=copies would print the new file as a copy of the one the change edits,
    and git apply refuses to reverse a copy onto a path that exists."""
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "main")
    _commit_files(repo, {"settings.cfg": _LIMITS})
    _git(repo, "checkout", "-q", "-B", "feature")
    _commit_files(
        repo,
        {
            "settings.cfg": _LIMITS.replace("max = 9", "max = 10"),
            "defaults.cfg": _LIMITS,
            "test_mod.py": (
                "from pathlib import Path\n\n\n"
                "def test_reads_both_files():\n"
                "    here = Path(__file__).parent\n"
                "    assert 'max = 10' in (here / 'settings.cfg').read_text(encoding='utf-8')\n"
                "    assert (here / 'defaults.cfg').exists()\n"
            ),
        },
    )
    _git(repo, "config", "diff.renames", "copies")

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert (
        r.stdout.rstrip()
        .splitlines()[-1]
        .startswith("Proof: PROVEN test_mod.py::test_reads_both_files (head ")
    ), r.stdout


@pytest.mark.parametrize("mode", [(), ("--per-hunk",)], ids=["whole-diff", "per-hunk"])
def test_a_binary_file_the_callers_attributes_diff_as_text_is_reverted(
    tmp_path: Path, mode
) -> None:
    """A ``* -filter diff`` pin in .git/info/attributes makes git diff a binary file as
    text, and the file's bytes then hold characters splitlines() breaks on."""
    repo = _repo(tmp_path)
    info = repo / ".git" / "info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "attributes").write_text("* -filter diff\n", encoding="utf-8")
    data = b"\x00\x01 weights\r@@ -1 +1 @@\x0c\x02\n"
    _commit_files(
        repo,
        {
            "model/weights.bin": data,
            "test_mod.py": _a_test_that_reads_bytes("model/weights.bin", data),
        },
    )

    r = _run(repo, *mode)

    assert r.returncode == EXIT_PROVEN, r.stdout + r.stderr
    assert r.stdout.rstrip().splitlines()[-1].startswith(_READER_PROVEN_LINE), r.stdout
