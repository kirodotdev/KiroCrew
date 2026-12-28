"""Unit tests for .github/scripts/adopted_wheel_copy_check.py.

The first property pinned is the one the gate is for: two real wheel-copy-only
fixes to a pinned app (one on papyrus's backend, one on file-explorer's server)
are flagged, so each must name its app-repo commit. The second is the pin
drift guard: a PR that adds or changes a pin row fails when the app's wheel
copy moved after the base its app-repo port names, and holds a row whose app
ships no wheel copy at the base tip to nothing. The third is the deleted-copy
guard: a file added under a tree whose row carries ``deletedCopy`` fails, even
with an ``App repo:`` line, while the base tip holds no copy in that tree.
Owning spec: docs/system-specs/modules/app-kit-platform.md § Former built-in
adoption.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "adopted_wheel_copy_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-hygiene.yml"
SHIPPED_PINS = ROOT / "src" / "kiro_crew" / "apps" / "adoption-pins.json"

PAPYRUS = "KiroCrewCaptain/kirocrew-app-papyrus"
FILE_EXPLORER = "KiroCrewCaptain/kirocrew-app-file-explorer"
MEETINGS = "KiroCrewCaptain/kirocrew-app-meetings"
SHA = "54b741668eab5735106e6c594051559946bf1564"


def _load():
    spec = importlib.util.spec_from_file_location("adopted_wheel_copy_check", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load()


def _pins(*names: str) -> str:
    rows = [
        {"name": n, "repository": f"https://github.com/KiroCrewCaptain/kirocrew-app-{n}"}
        for n in names
    ]
    return json.dumps({"schemaVersion": 1, "pins": rows})


def _ns(*rows: tuple[str, str]) -> str:
    return "".join(f"{status}\t{path}\n" for status, path in rows)


PR30438 = _ns(
    ("M", "src/kiro_crew/apps/builtins/papyrus/backend/latex.py"),
    ("M", "test/test_papyrus_latex.py"),
)
PR30505 = _ns(
    ("M", "src/kiro_crew/apps/builtins/file_explorer/server.py"),
    ("M", "src/kiro_crew/apps/builtins/file_explorer/tests/test_server.py"),
)


class TestRealRegressions:
    def test_30438_papyrus_backend_fix_is_flagged(self) -> None:
        errors = mod.check(PR30438, [SHIPPED_PINS.read_text(encoding="utf-8")], "")
        assert len(errors) == 1 and errors[0].startswith("papyrus:"), errors
        assert f"App repo: {PAPYRUS}@<commit>" in errors[0]

    def test_30505_file_explorer_fix_is_flagged(self) -> None:
        errors = mod.check(PR30505, [SHIPPED_PINS.read_text(encoding="utf-8")], "")
        assert len(errors) == 1 and errors[0].startswith("file-explorer:"), errors
        assert "tests/test_server.py" not in errors[0]

    def test_naming_the_app_repo_commit_passes(self) -> None:
        body = f"## Tests\n\nApp repo: {PAPYRUS}@{SHA}\n"
        assert mod.check(PR30438, [SHIPPED_PINS.read_text(encoding="utf-8")], body) == []


class TestDetection:
    def test_frontend_wheel_copy_counts(self) -> None:
        ns = _ns(("M", "website/src/apps/papyrus/CoAuthorPanel.tsx"))
        assert list(mod.changed_apps(ns, mod.load_pins([_pins("papyrus")]))) == ["papyrus"]

    def test_added_file_counts(self) -> None:
        ns = _ns(("A", "src/kiro_crew/apps/builtins/personal_shopper/new.py"))
        assert list(mod.changed_apps(ns, mod.load_pins([_pins("personal-shopper")]))) == [
            "personal-shopper"
        ]

    @pytest.mark.skipif(sys.platform == "win32", reason="a Windows name cannot hold a quote")
    def test_a_name_git_quotes_counts(self, tmp_path: Path) -> None:
        """The workflow's ``git diff --name-status`` quotes such a name; it is read unquoted."""
        names = ["caf\u00e9.py", 'say"hi".py', "tab\there.py"]
        paths = [f"src/kiro_crew/apps/builtins/papyrus/{name}" for name in names]
        run = {"cwd": tmp_path, "check": True, "capture_output": True, "text": True}
        subprocess.run(["git", "init", "-q", "-b", "main"], **run, timeout=FALLBACK_TIMEOUT_SECS)
        subprocess.run(
            ["git", "commit", "-q", "--allow-empty", "-m", "base"],
            **run,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        for path in paths:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], **run, timeout=FALLBACK_TIMEOUT_SECS)
        subprocess.run(["git", "commit", "-q", "-m", "copy"], **run, timeout=FALLBACK_TIMEOUT_SECS)
        ns = subprocess.run(
            ["git", "diff", "--name-status", "--no-renames", "HEAD^1", "HEAD"],
            encoding="utf-8",
            **run,
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout
        assert mod.changed_apps(ns, mod.load_pins([_pins("papyrus")])) == {"papyrus": sorted(paths)}

    def test_a_decoded_newline_stays_on_the_error_line(self) -> None:
        """A git-quoted ``\\n`` in a name cannot start a second ``::error::`` line."""
        ns = 'A\t"src/kiro_crew/apps/builtins/papyrus/x\\n::error::forged.py"\n'
        errors = mod.check(ns, [_pins("papyrus")], "")
        assert len(errors) == 1 and "\n" not in errors[0], errors
        assert "papyrus/x\\n::error::forged.py" in errors[0]

    def test_deleting_the_wheel_copy_is_allowed(self) -> None:
        ns = _ns(
            ("D", "src/kiro_crew/apps/builtins/papyrus/app.json"),
            ("D", "website/src/apps/papyrus/lib.ts"),
        )
        assert mod.check(ns, [_pins("papyrus")], "") == []

    def test_test_files_are_exempt(self) -> None:
        ns = _ns(
            ("M", "website/src/apps/papyrus/FileTree.cov80.test.tsx"),
            ("M", "src/kiro_crew/apps/builtins/papyrus/tests/test_x.py"),
        )
        assert mod.check(ns, [_pins("papyrus")], "") == []

    def test_an_unpinned_builtin_is_not_checked(self) -> None:
        ns = _ns(
            ("M", "src/kiro_crew/apps/builtins/mochi/server.py"),
            ("M", "website/src/apps/mochi/x.tsx"),
        )
        assert mod.check(ns, [_pins("papyrus")], "") == []

    def test_a_sibling_prefix_is_not_the_app(self) -> None:
        ns = _ns(
            ("M", "website/src/apps/papyrus-extra/x.ts"), ("M", "website/src/apps/papyrusApi.ts")
        )
        assert mod.check(ns, [_pins("papyrus")], "") == []

    def test_a_pin_dropped_at_the_head_still_counts(self) -> None:
        ns = _ns(("M", "src/kiro_crew/apps/builtins/papyrus/server.py"))
        assert len(mod.check(ns, [_pins("papyrus"), _pins()], "")) == 1

    def test_a_pin_added_at_the_head_counts(self) -> None:
        ns = _ns(("M", "src/kiro_crew/apps/builtins/papyrus/server.py"))
        assert len(mod.check(ns, ["", _pins("papyrus")], "")) == 1

    def test_a_pin_only_at_the_base_tip_counts(self) -> None:
        ns = _ns(("M", "src/kiro_crew/apps/builtins/papyrus/server.py"))
        assert len(mod.check(ns, ["", _pins("papyrus"), ""], "")) == 1

    def test_no_table_at_any_revision_passes(self) -> None:
        ns = _ns(("M", "src/kiro_crew/apps/builtins/papyrus/server.py"))
        assert mod.check(ns, ["", "", ""], "") == []


class TestMarker:
    def _errors(self, body: str) -> list[str]:
        ns = PR30438 + PR30505
        return mod.check(ns, [_pins("papyrus", "file-explorer")], body)

    def test_every_changed_app_needs_its_own_line(self) -> None:
        errors = self._errors(f"App repo: {PAPYRUS}@{SHA}\n")
        assert len(errors) == 1 and errors[0].startswith("file-explorer:")
        both = f"- App repo: {PAPYRUS}@{SHA[:7]}\n* App repo: {FILE_EXPLORER}#12\n"
        assert self._errors(both) == []

    def test_the_slug_compares_case_insensitively(self) -> None:
        body = f"App repo: {PAPYRUS.lower()}@{SHA}\r\nApp repo: {FILE_EXPLORER.upper()}#3\r\n"
        assert self._errors(body) == []

    def test_a_malformed_line_does_not_count(self) -> None:
        for bad in (
            f"App repo: {PAPYRUS}@<commit>",
            f"App repo: {PAPYRUS}@abc12",
            f"App repo: {PAPYRUS}",
            f"App repo: {PAPYRUS}#0",
            f"see App repo: {PAPYRUS}@{SHA}",
            f"App repo: KiroCrewCaptain/kirocrew-app-papyrus-fork@{SHA}",
            f"App repo: https://github.com/{PAPYRUS}@{SHA}",
        ):
            assert any(e.startswith("papyrus:") for e in self._errors(bad)), bad

    def test_an_unreadable_table_fails_closed(self) -> None:
        ns = _ns(("M", "src/kiro_crew/apps/builtins/papyrus/server.py"))
        for bad in ("{not json", json.dumps({"pins": [{"name": "papyrus"}]})):
            with pytest.raises(ValueError):
                mod.check(ns, [bad], "")


def _row(name: str, commit: str = "a" * 40) -> dict:
    return {
        "name": name,
        "repository": f"https://github.com/KiroCrewCaptain/kirocrew-app-{name}",
        "commit": commit,
    }


def _table(*rows: dict) -> str:
    return json.dumps({"schemaVersion": 1, "pins": list(rows)})


class _Compare:
    """A fake comparer: the drift it reports per (base, name), and every call it saw."""

    def __init__(self, drift: dict[tuple[str, str], list[str]] | None = None) -> None:
        self.drift = drift or {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, base: str, name: str) -> list[str]:
        self.calls.append((base, name))
        return self.drift.get((base, name), [])


class TestPinDriftGuard:
    def test_an_added_row_without_a_base_line_fails(self) -> None:
        errors = mod.check_bases(["", _table(_row("papyrus"))], "", _Compare())
        assert len(errors) == 1 and errors[0].startswith("papyrus:"), errors
        assert "Wheel-copy base: papyrus@<commit>" in errors[0]

    def test_a_changed_row_without_a_base_line_fails(self) -> None:
        texts = [_table(_row("papyrus")), _table(_row("papyrus", "b" * 40))]
        assert len(mod.check_bases(texts, "", _Compare())) == 1

    def test_an_unchanged_or_dropped_row_needs_no_base(self) -> None:
        same = _table(_row("papyrus"))
        compare = _Compare()
        assert mod.check_bases([same, same, same], "", compare) == []
        assert mod.check_bases([same, _table()], "", compare) == []
        assert mod.check_bases([same], "", compare) == []
        assert compare.calls == []

    def test_a_row_changed_only_on_the_base_tip_needs_no_base(self) -> None:
        old, new = _table(_row("papyrus")), _table(_row("papyrus", "b" * 40))
        assert mod.check_bases([old, new, old], "", _Compare()) == []

    def test_a_wheel_copy_change_after_the_base_fails(self) -> None:
        drift = ["src/kiro_crew/apps/builtins/papyrus/server.py"]
        compare = _Compare({(SHA, "papyrus"): drift})
        body = f"Wheel-copy base: papyrus@{SHA}\n"
        errors = mod.check_bases(["", _table(_row("papyrus"))], body, compare)
        assert compare.calls == [(SHA, "papyrus")]
        assert len(errors) == 1 and drift[0] in errors[0] and PAPYRUS in errors[0], errors

    def test_an_unmoved_wheel_copy_passes(self) -> None:
        body = f"- Wheel-copy base: papyrus@{SHA[:7]}.\r\n"
        assert mod.check_bases(["", _table(_row("papyrus"))], body, _Compare()) == []

    def test_every_changed_row_needs_its_own_base(self) -> None:
        texts = ["", _table(_row("papyrus"), _row("file-explorer"))]
        errors = mod.check_bases(texts, f"Wheel-copy base: papyrus@{SHA}", _Compare())
        assert len(errors) == 1 and errors[0].startswith("file-explorer:"), errors

    def test_two_different_bases_for_one_app_fail(self) -> None:
        body = f"Wheel-copy base: papyrus@{SHA}\nWheel-copy base: papyrus@{'c' * 40}\n"
        errors = mod.check_bases(["", _table(_row("papyrus"))], body, _Compare())
        assert len(errors) == 1 and "differ" in errors[0]

    def test_a_malformed_base_line_does_not_count(self) -> None:
        texts = ["", _table(_row("papyrus"))]
        for bad in (
            "Wheel-copy base: papyrus@<commit>",
            "Wheel-copy base: papyrus@abc12",
            f"Wheel-copy base: papyrus@{SHA.upper()}",
            f"Wheel-copy base: papyrus@{SHA}0",
            f"Wheel-copy base: papyrus {SHA}",
            f"Wheel-copy base: file-explorer@{SHA}",
            f"see Wheel-copy base: papyrus@{SHA}",
            f"    Wheel-copy base: papyrus@{SHA}",
        ):
            assert len(mod.check_bases(texts, bad, _Compare())) == 1, bad

    def test_an_unreadable_table_fails_closed(self) -> None:
        with pytest.raises(ValueError):
            mod.check_bases(["", "{not json"], "", _Compare())

    def test_a_row_whose_app_ships_no_wheel_copy_needs_no_base(self) -> None:
        """A copy deleted with its row kept: nothing is left for the pin to fall behind."""
        compare = _Compare({(SHA, "papyrus"): ["src/kiro_crew/apps/builtins/papyrus/server.py"]})
        texts = [_table(_row("papyrus")), _table(_row("papyrus", "b" * 40))]
        for body in ("", f"Wheel-copy base: papyrus@{SHA}"):
            assert mod.check_bases(texts, body, compare, lambda _name: False) == []
        assert compare.calls == []
        texts = ["", _table(_row("papyrus"), _row("file-explorer"))]
        errors = mod.check_bases(texts, "", compare, lambda name: name == "file-explorer")
        assert len(errors) == 1 and errors[0].startswith("file-explorer:"), errors


def _deleted_row(name: str) -> dict:
    return {**_row(name), mod.DELETED_COPY_KEY: {}}


def _absent(_tree: str) -> bool:
    return False


def _unasked(tree: str) -> bool:
    raise AssertionError(f"the base tip was read for {tree}")


class TestDeletedCopy:
    """A copy core already deleted: an added file fails whatever the body says."""

    BACKEND, FRONTEND = mod.wheel_copy_dirs("meetings")
    ADDED = _ns(("A", f"{BACKEND}new.py"))

    def test_an_added_file_fails_even_with_an_app_repo_line(self) -> None:
        texts = [_table(_deleted_row("meetings"))]
        errors = mod.check_resurrections(self.ADDED, texts, _absent)
        assert len(errors) == 1 and errors[0].startswith("meetings:"), errors
        assert (
            f"{self.BACKEND}new.py" in errors[0] and f"send the change to {MEETINGS}" in errors[0]
        )
        for body in ("", f"App repo: {MEETINGS}@{SHA}\n"):
            assert mod.check(self.ADDED, texts, body, _absent) == [], "it gets no App repo advice"

    def test_a_deleted_copy_at_the_base_tip_only_counts(self) -> None:
        """A branch cut before the deletion: its merge base and head rows carry none."""
        texts = [
            _table(_row("meetings")),
            _table(_deleted_row("meetings")),
            _table(_row("meetings")),
        ]
        assert len(mod.check_resurrections(self.ADDED, texts, _absent)) == 1

    def test_a_deletion_passes(self) -> None:
        ns = _ns(("D", f"{self.BACKEND}server.py"), ("D", f"{self.FRONTEND}Page.tsx"))
        texts = [_table(_deleted_row("meetings"))]
        assert mod.check_resurrections(ns, texts, _unasked) == []
        assert mod.check(ns, texts, "", _unasked) == []

    def test_a_modification_keeps_the_app_repo_rule(self) -> None:
        """A modify hunk conflicts with the deletion; a resolve that keeps the file is an add."""
        ns = _ns(("M", f"{self.BACKEND}server.py"))
        texts = [_table(_deleted_row("meetings"))]
        assert mod.check_resurrections(ns, texts, _unasked) == []
        assert len(mod.check(ns, texts, "", _unasked)) == 1
        assert mod.check(ns, texts, f"App repo: {MEETINGS}#7", _unasked) == []

    def test_a_live_copy_keeps_the_app_repo_rule(self) -> None:
        backend, _frontend = mod.wheel_copy_dirs("aws-control")
        ns = _ns(("M", f"{backend}server.py"), ("A", f"{backend}new.py"))
        texts = [_table(_row("aws-control"))]
        assert mod.check_resurrections(ns, texts, _unasked) == []
        errors = mod.check(ns, texts, "", _unasked)
        assert len(errors) == 1 and errors[0].startswith("aws-control:") and "new.py" in errors[0]
        body = f"App repo: KiroCrewCaptain/kirocrew-app-aws-control@{SHA}"
        assert mod.check(ns, texts, body, _unasked) == []

    def test_a_row_without_deleted_copy_is_unaffected(self) -> None:
        texts = [_table(_row("meetings"))]
        assert mod.check_resurrections(self.ADDED, texts, _unasked) == []
        errors = mod.check(self.ADDED, texts, "", _unasked)
        assert len(errors) == 1 and f"App repo: {MEETINGS}@<commit>" in errors[0], errors

    def test_test_files_pass(self) -> None:
        ns = _ns(
            ("A", f"{self.BACKEND}tests/test_new.py"),
            ("A", f"{self.FRONTEND}Page.test.tsx"),
        )
        texts = [_table(_deleted_row("meetings"))]
        assert mod.check_resurrections(ns, texts, _unasked) == []
        assert mod.check(ns, texts, "", _unasked) == []

    def test_each_tree_is_read_on_its_own(self) -> None:
        """A row can carry deletedCopy while its page still ships; that page keeps the old rule."""
        backend, frontend = mod.wheel_copy_dirs("mochi")
        ns = _ns(("A", f"{backend}server.py"), ("A", f"{frontend}Widget.tsx"))
        texts = [_table(_deleted_row("mochi"))]
        asked: list[str] = []

        def ships(tree: str) -> bool:
            asked.append(tree)
            return tree == frontend

        errors = mod.check_resurrections(ns, texts, ships)
        assert len(errors) == 1 and "server.py" in errors[0] and "Widget" not in errors[0], errors
        assert asked == [backend, frontend]
        errors = mod.check(ns, texts, "", ships)
        assert len(errors) == 1 and "Widget.tsx" in errors[0] and "server.py" not in errors[0]

    def test_an_unreadable_table_fails_closed(self) -> None:
        no_repository = json.dumps({"pins": [{"name": "meetings", mod.DELETED_COPY_KEY: {}}]})
        for bad in ("{not json", no_repository):
            with pytest.raises(ValueError):
                mod.check_resurrections(self.ADDED, [bad], _absent)

    def test_the_key_is_the_pin_tables_own(self) -> None:
        from kiro_crew.apps.builtin_adoption_pins import DELETED_COPY_KEY

        assert mod.DELETED_COPY_KEY == DELETED_COPY_KEY


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


@pytest.fixture
def wheel_repo(tmp_path: Path) -> Path:
    """A repository whose first commit holds papyrus's wheel copy on both sides."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "commit.gpgsign", "false")
    backend, frontend = mod.wheel_copy_dirs("papyrus")
    for path in (f"{backend}server.py", f"{frontend}Page.tsx", "README.md"):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _commit(repo: Path, path: str, text: str | None) -> str:
    target = repo / path
    if text is None:
        target.unlink()
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", path)
    return _git(repo, "rev-parse", "HEAD")


class TestGitCompare:
    @pytest.fixture
    def repo(self, wheel_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """The comparer runs git in the working directory; enter the repo, revert on teardown."""
        monkeypatch.chdir(wheel_repo)
        return wheel_repo

    def _drift(self, base: str, revision: str) -> list[str]:
        return mod.git_wheel_copy_drift(revision)(base, "papyrus")

    def test_a_wheel_copy_change_after_the_base_is_reported(self, repo: Path) -> None:
        base = _git(repo, "rev-parse", "HEAD")
        backend, frontend = mod.wheel_copy_dirs("papyrus")
        _commit(repo, f"{frontend}Page.tsx", "v2\n")
        merge = _commit(repo, f"{backend}server.py", None)
        assert self._drift(base, merge) == [
            f"{backend}server.py",
            f"{frontend}Page.tsx",
        ]
        assert self._drift(merge, merge) == []

    def test_test_files_and_other_paths_are_not_drift(self, repo: Path) -> None:
        base = _git(repo, "rev-parse", "HEAD")
        backend, frontend = mod.wheel_copy_dirs("papyrus")
        _commit(repo, f"{backend}tests/test_server.py", "t\n")
        _commit(repo, f"{frontend}Page.test.tsx", "t\n")
        _commit(repo, "website/src/apps/papyrus-extra/x.ts", "x\n")
        head = _commit(repo, "README.md", "v2\n")
        assert self._drift(base, head) == []

    def test_a_base_missing_from_the_checkout_fails_closed(self, repo: Path) -> None:
        head = _git(repo, "rev-parse", "HEAD")
        with pytest.raises(mod.CannotCompare):
            self._drift("d" * 40, head)

    def test_no_revision_to_compare_fails_closed(self, repo: Path) -> None:
        with pytest.raises(mod.CannotCompare):
            self._drift(_git(repo, "rev-parse", "HEAD"), "")

    def test_the_probe_sees_a_deleted_wheel_copy(self, repo: Path) -> None:
        def ships(revision: str) -> bool:
            return mod.git_wheel_copy_ships(revision)("papyrus")

        backend, frontend = mod.wheel_copy_dirs("papyrus")
        assert ships(_git(repo, "rev-parse", "HEAD"))
        assert ships(_commit(repo, f"{backend}server.py", None)), "the page still ships"
        _commit(repo, f"{backend}tests/test_server.py", "t\n")
        assert not ships(_commit(repo, f"{frontend}Page.tsx", None)), "a test file is no copy"
        assert ships(""), "with no base tip the row is still held"

    def test_an_unreadable_base_tip_fails_closed(self, repo: Path) -> None:
        with pytest.raises(mod.CannotCompare):
            mod.git_wheel_copy_ships("d" * 40)("papyrus")

    def test_the_tree_probe_reads_one_tree(self, repo: Path) -> None:
        backend, frontend = mod.wheel_copy_dirs("papyrus")
        ships = mod.git_tree_ships(_commit(repo, f"{backend}server.py", None))
        assert not ships(backend) and ships(frontend)
        tip = _commit(repo, f"{backend}tests/test_server.py", "t\n")
        assert not mod.git_tree_ships(tip)(backend), "a test file is no copy"
        for revision in ("", "d" * 40):
            with pytest.raises(mod.CannotCompare):
                mod.git_tree_ships(revision)(backend)


class TestShippedTable:
    def test_every_pinned_wheel_package_sits_where_the_check_looks(self) -> None:
        """A pinned app's backend package must be ``builtins/<name with _>``, or the gate misses it."""
        pins = mod.load_pins([SHIPPED_PINS.read_text(encoding="utf-8")])
        assert pins, "the shipped table pins nothing"
        builtins = ROOT / mod.BUILTINS_DIR
        for manifest in builtins.glob("*/app.json"):
            name = json.loads(manifest.read_text(encoding="utf-8")).get("name")
            if name in pins:
                assert f"{mod.BUILTINS_DIR}{manifest.parent.name}/" == mod.wheel_copy_dirs(name)[0]


class TestCli:
    @staticmethod
    def _argv(tmp_path: Path, ns: str, pins: list[str]) -> list[str]:
        ns_file = tmp_path / "ns.txt"
        ns_file.write_text(ns, encoding="utf-8")
        pin_files = []
        for i, text in enumerate(pins):
            path = tmp_path / f"pins{i}.json"
            path.write_text(text, encoding="utf-8")
            pin_files.append(str(path))
        return [str(SCRIPT), str(ns_file), *pin_files]

    @classmethod
    def _main(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
        pins: list[str],
        cwd: Path,
        base_tip: str,
        ns: str = "",
        body: str = "",
    ) -> tuple[int, str]:
        """Run the script's ``main`` in this interpreter; env and cwd revert on teardown."""
        argv = cls._argv(tmp_path, ns, pins)
        monkeypatch.setenv("PR_BODY", body)
        monkeypatch.setenv("BASE_TIP", base_tip)
        monkeypatch.chdir(cwd)
        code = mod.main(argv)
        return code, capsys.readouterr().out

    def _run(
        self,
        tmp_path: Path,
        ns: str,
        pins: list[str],
        body: str,
        cwd: Path | None = None,
        revs: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PR_BODY": body}
        env.pop("BASE_TIP", None)
        env.update(revs or {})
        return subprocess.run(
            [sys.executable, *self._argv(tmp_path, ns, pins)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=cwd or tmp_path,
            check=False,
        )

    def test_fail_prints_the_line_to_add(self, tmp_path: Path) -> None:
        r = self._run(tmp_path, PR30438, [_pins("papyrus"), _pins("papyrus")], "")
        assert r.returncode == 1
        assert "::error::" in r.stdout and f"App repo: {PAPYRUS}@<commit>" in r.stdout

    def test_pass_with_the_marker(self, tmp_path: Path) -> None:
        r = self._run(tmp_path, PR30438, [_pins("papyrus")], f"App repo: {PAPYRUS}@{SHA}")
        assert r.returncode == 0, r.stdout

    def test_unreadable_table_fails(self, tmp_path: Path) -> None:
        r = self._run(tmp_path, PR30438, ["{not json"], "")
        assert r.returncode == 1 and "unreadable" in r.stdout

    def test_a_pin_pr_with_a_moved_wheel_copy_fails(self, tmp_path: Path, wheel_repo: Path) -> None:
        base = _git(wheel_repo, "rev-parse", "HEAD")
        head = _commit(wheel_repo, f"{mod.wheel_copy_dirs('papyrus')[0]}server.py", "v2\n")
        pins = ["", "", _table(_row("papyrus"))]
        revs = {"BASE_TIP": head}
        body = f"Wheel-copy base: papyrus@{base}"
        r = self._run(tmp_path, "", pins, body, cwd=wheel_repo, revs=revs)
        assert r.returncode == 1 and "::error::" in r.stdout and "server.py" in r.stdout, r.stdout
        body = f"Wheel-copy base: papyrus@{head[:12]}"
        r = self._run(tmp_path, "", pins, body, cwd=wheel_repo, revs=revs)
        assert r.returncode == 0, r.stdout

    def test_the_pin_prs_own_wheel_copy_change_is_not_drift(
        self, tmp_path: Path, wheel_repo: Path
    ) -> None:
        """A first pin bumps the wheel ``app.json`` itself; its ``App repo:`` line covers that."""
        base = _git(wheel_repo, "rev-parse", "HEAD")
        manifest = f"{mod.wheel_copy_dirs('papyrus')[0]}app.json"
        head = _commit(wheel_repo, manifest, '{"version": "0.2.3"}\n')
        ns = _git(wheel_repo, "diff", "--name-status", "--no-renames", base, head) + "\n"
        body = f"App repo: {PAPYRUS}@{SHA}\nWheel-copy base: papyrus@{base}\n"
        pins = ["", "", _table(_row("papyrus"))]
        r = self._run(tmp_path, ns, pins, body, cwd=wheel_repo, revs={"BASE_TIP": base})
        assert r.returncode == 0, r.stdout

    def test_a_pin_pr_for_an_app_with_no_wheel_copy_needs_no_base(
        self,
        tmp_path: Path,
        wheel_repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        backend, frontend = mod.wheel_copy_dirs("papyrus")
        pins = [_table(_row("papyrus"))] * 2 + [_table(_row("papyrus", "b" * 40))]
        tip = _git(wheel_repo, "rev-parse", "HEAD")
        code, out = self._main(monkeypatch, capsys, tmp_path, pins, wheel_repo, tip)
        assert code == 1 and "Wheel-copy base: papyrus@" in out, out
        _commit(wheel_repo, f"{backend}server.py", None)
        tip = _commit(wheel_repo, f"{frontend}Page.tsx", None)
        code, out = self._main(monkeypatch, capsys, tmp_path, pins, wheel_repo, tip)
        assert code == 0, out

    def test_a_pin_pr_without_a_base_tip_fails(self, tmp_path: Path) -> None:
        r = self._run(
            tmp_path, "", ["", _table(_row("papyrus"))], f"Wheel-copy base: papyrus@{SHA}"
        )
        assert r.returncode == 1 and "cannot be compared" in r.stdout, r.stdout

    def test_a_branch_cut_before_the_deletion_cannot_add_to_the_copy(
        self,
        tmp_path: Path,
        wheel_repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A brand-new file merges cleanly after the deletion; the merge base still holds the copy."""
        backend, frontend = mod.wheel_copy_dirs("papyrus")
        merge_base = _git(wheel_repo, "rev-parse", "HEAD")
        _commit(wheel_repo, f"{backend}server.py", None)
        tip = _commit(wheel_repo, f"{frontend}Page.tsx", None)
        _git(wheel_repo, "checkout", "-q", "-b", "old-branch", merge_base)
        head = _commit(wheel_repo, f"{backend}new.py", "x = 1\n")
        ns = _git(wheel_repo, "diff", "--name-status", "--no-renames", merge_base, head)
        pins = [_table(_row("papyrus")), _table(_deleted_row("papyrus")), _table(_row("papyrus"))]
        body = f"App repo: {PAPYRUS}@{SHA}\n"
        code, out = self._main(monkeypatch, capsys, tmp_path, pins, wheel_repo, tip, ns, body)
        assert code == 1 and "already deleted" in out, out
        assert f"{backend}new.py" in out and f"send the change to {PAPYRUS}" in out
        code, out = self._main(
            monkeypatch, capsys, tmp_path, pins, wheel_repo, merge_base, ns, body
        )
        assert code == 0, out

    def test_an_added_file_with_no_base_tip_fails_closed(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        ns = _ns(("A", f"{mod.wheel_copy_dirs('meetings')[0]}new.py"))
        body = f"App repo: {MEETINGS}@{SHA}"
        pins = [_table(_deleted_row("meetings"))]
        code, out = self._main(monkeypatch, capsys, tmp_path, pins, tmp_path, "", ns, body)
        assert code == 1 and "cannot be compared" in out, out

    def test_body_is_data_not_code(self, tmp_path: Path) -> None:
        body = '$(touch pwned) `touch pwned` "; import os; os.system("touch pwned")'
        r = self._run(tmp_path, PR30438, [_pins("papyrus")], body)
        assert r.returncode == 1
        assert not (tmp_path / "pwned").exists()


class TestWiring:
    def _step(self) -> dict:
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = wf["jobs"]["pr-hygiene"]["steps"]
        names = [s.get("name", "") for s in steps]
        (index,) = [
            i for i, s in enumerate(steps) if "adopted_wheel_copy_check.py" in s.get("run", "")
        ]
        assert names.index("Resolve diff base (merge-base)") < index
        return steps[index]

    def test_pr_hygiene_runs_the_script_with_the_body_in_env(self) -> None:
        step = self._step()
        assert step["env"]["PR_BODY"] == "${{ github.event.pull_request.body }}"
        assert "pull_request.body" not in step["run"]

    def test_every_revisions_table_and_the_merge_base_diff_are_passed(self) -> None:
        step = self._step()
        assert step["env"]["MERGE_BASE"] == "${{ steps.diffbase.outputs.sha }}"
        run = step["run"]
        assert 'git diff --name-status --no-renames "$MERGE_BASE" "$HEAD_SHA"' in run
        assert 'for rev in "$MERGE_BASE" "$BASE_TIP" "$HEAD_SHA"' in run
        assert "src/kiro_crew/apps/adoption-pins.json" in run

    def test_the_base_tip_reaches_the_script(self) -> None:
        """The drift guard compares the named base with the base tip it reads from env."""
        assert self._step()["env"]["BASE_TIP"] == "${{ github.event.pull_request.base.sha }}"

    def test_the_script_is_read_from_the_base_ref(self) -> None:
        run = self._step()["run"]
        assert 'git show "$BASE_TIP:.github/scripts/adopted_wheel_copy_check.py"' in run
