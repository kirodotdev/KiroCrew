"""Contract tests for the SHADOW skip-tier scorer, scripts/ci_test_selection.py.

Pinned: each tier's signal, the `select` fall-backs (every file in A, verdict
`full`), a missing bundle table holding files out of G, and every failure (no
bundle, a corrupt one, the time-out) giving verdict `full` with exit 0.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from scripts import ci_test_map as ctm
from scripts import ci_test_selection as cts

BUNDLE = {
    "schema": 1,
    "commit": "abc",
    # `test_other` and `test_acp_thing` are in the map with no link to the diff: the
    # first has no signal, the second only its package's name.
    "tests": {
        "test/test_acp_thing.py": 1,
        "test/test_narrow.py": 2,
        "test/test_other.py": 1,
        "test/test_w1.py": 1,
        "test/test_w2.py": 1,
    },
    "files": {
        "src/kiro_crew/acp/mod.py": [1],
        "src/kiro_crew/acp/wide.py": [3, 4],
        "test/sub/helpers.py": [1],
    },
    "cochange": {"src/kiro_crew/acp/mod.py": ["test/test_cochanged.py"]},
}
UNIVERSE = [
    "test/test_narrow.py",
    "test/test_w1.py",
    "test/test_w2.py",
    "test/test_named.py",
    "test/sub/test_near.py",
    "test/test_cochanged.py",
    "test/test_acp_thing.py",
    "test/test_other.py",
    "test/test_edited.py",
]
GUARD = ["test/test_gate.py"]
DIFF = (
    "M\tsrc/kiro_crew/acp/mod.py\nM\tsrc/kiro_crew/acp/wide.py\n"
    "M\ttest/sub/helpers.py\nM\ttest/test_edited.py\n"
)


def _score(diff: str = DIFF, bundle: dict = BUNDLE, **kw: object) -> dict:
    def grep(modules: list[str]) -> set[str]:
        changed = ["kiro_crew.acp.mod", "kiro_crew.acp.wide", "sub.helpers", "test_edited"]
        assert modules == changed
        return {"test/test_named.py"}

    args: dict = {
        "skippable": {"G"},
        "narrow_reach_max": 1,
        "grep": grep,
        **kw,
    }
    return cts.score(ctm.parse_name_status(diff), bundle, UNIVERSE, GUARD, **args)


def test_each_tier_takes_the_first_signal_that_matches() -> None:
    verdict = _score()
    assert verdict["tiers"] == {
        "A": ["test/test_edited.py", "test/test_gate.py"],
        "B": ["test/test_narrow.py"],
        "C": ["test/test_w1.py", "test/test_w2.py"],
        "D": ["test/test_named.py"],
        "E": ["test/sub/test_near.py"],
        "F": ["test/test_acp_thing.py", "test/test_cochanged.py"],
        "G": ["test/test_other.py"],
    }
    assert verdict["verdict"] == "select" and verdict["reason"] is None
    assert verdict["would_skip"] == ["test/test_other.py"]
    # Weights: test_narrow counts 2 node ids, the four others in the map 1 each, and
    # each of the five files the map lacks the map's mean, 1.2.
    assert verdict["would_run_share"] == pytest.approx(11 / 12)


def test_no_skippable_tier_skips_nothing() -> None:
    verdict = _score(skippable=set())
    assert verdict["would_skip"] == [] and verdict["would_run_share"] == 1.0
    assert cts._verdict({t: [] for t in cts.TIERS}, [], {}, None)["would_run_share"] == 1.0
    assert cts._package("src/kiro_crew/__init__.py") is None
    assert cts._package("src/kiro_crew/session.py") == "session"


@pytest.mark.parametrize(
    "extra",
    [
        "A\tsrc/kiro_crew/new.py",
        "D\tsrc/kiro_crew/acp/mod.py",
        "R100\tsrc/kiro_crew/acp/mod.py\tsrc/kiro_crew/acp/m2.py",
        "M\ttest/conftest.py",
        "M\tsetup.cfg",
        "M\tsrc/kiro_crew/never_ran.py",
    ],
)
def test_every_select_fallback_puts_every_file_in_tier_a(extra: str) -> None:
    verdict = _score(DIFF + extra + "\n")
    assert verdict["verdict"] == "full" and verdict["reason"].startswith("fallback: ")
    assert verdict["tiers"]["A"] == sorted(UNIVERSE + GUARD)
    assert all(not verdict["tiers"][t] for t in "BCDEFG")
    assert verdict["would_skip"] == [] and verdict["would_run_share"] == 1.0


def test_an_empty_guard_tier_is_a_fallback() -> None:
    verdict = cts.score(
        ctm.parse_name_status(DIFF),
        BUNDLE,
        UNIVERSE,
        [],
        skippable={"G"},
        narrow_reach_max=1,
        grep=lambda modules: set(),
    )
    assert verdict["verdict"] == "full" and "guard tier" in verdict["reason"]


def test_a_missing_table_holds_would_be_g_files_in_f() -> None:
    bundle = {k: v for k, v in BUNDLE.items() if k != "cochange"}
    verdict = _score(bundle=bundle)
    assert verdict["tiers"]["G"] == []
    assert verdict["tiers"]["F"] == [
        "test/test_acp_thing.py",
        "test/test_cochanged.py",
        "test/test_other.py",
    ]
    assert verdict["verdict"] == "select" and verdict["would_skip"] == []


def test_a_held_file_is_never_skipped_even_when_f_is_skippable() -> None:
    bundle = {k: v for k, v in BUNDLE.items() if k != "cochange"}
    verdict = _score(bundle=bundle, skippable={"F", "G"})
    assert verdict["would_skip"] == ["test/test_acp_thing.py"]


def test_a_missing_map_table_falls_back() -> None:
    bundle = {k: v for k, v in BUNDLE.items() if k != "files"}
    assert _score(bundle=bundle)["verdict"] == "full"


@pytest.mark.parametrize("left_out", [(), ("cochange",), ("guard",), ("cochange", "guard")])
def test_the_scorer_reads_what_bundle_writes_and_holds_files_for_a_table_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left_out: tuple[str, ...]
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    tree = {"src/kiro_crew/testing/wait.py": "", "test/metrics/test_schema.py": ""}
    _repo(repo, {**tree, "test/test_gate.py": "", "test/test_other.py": ""})
    scans: list[Path] = []

    def scan(root: Path) -> list[str]:
        scans.append(root)
        return ["test/test_gate.py"]

    def no_history(*args: object) -> dict[str, list[str]]:
        raise ValueError("shallow clone")

    # `bundle` leaves out a table it cannot build: no history, no guard test found.
    ctm_ = cts.ctm
    links = {"src/kiro_crew/elsewhere.py": ["test/test_other.py"]}
    monkeypatch.setattr(
        ctm_, "co_change_window", no_history if "cochange" in left_out else lambda *a: links
    )
    monkeypatch.setattr(ctm_, "guard_tier", (lambda root: []) if "guard" in left_out else scan)
    test_map = ctm_.merge_parts(
        [
            {
                "test/metrics/test_schema.py": {
                    "nodes": 3,
                    "files": ["src/kiro_crew/testing/wait.py"],
                },
                "test/test_other.py": {"nodes": 1, "files": []},
            }
        ],
        commit="c0ffee",
    )
    doc, absent = ctm_.bundle(test_map, repo)
    assert {table for table in absent if table in ("cochange", "guard")} == set(left_out)
    scans.clear()
    monkeypatch.setattr(ctm_, "guard_tier", scan)
    (tmp_path / "bundle.json").write_bytes(gzip.compress(json.dumps(doc).encode("utf-8")))
    code, verdict = _main(tmp_path, None, root=repo)
    assert code == 0 and verdict["verdict"] == "select" and verdict["bundle_commit"] == "c0ffee"
    assert verdict["tiers"]["A"] == ["test/test_gate.py"]
    assert verdict["tiers"]["B"] == ["test/metrics/test_schema.py"]
    # The stored guard tier spares the live scan; without it the scan runs.
    assert scans == ([repo] if "guard" in left_out else [])
    # With no co-change table the file no signal ties to the diff is held, not skipped.
    held = "cochange" in left_out
    assert verdict["tiers"]["F" if held else "G"] == ["test/test_other.py"]
    assert verdict["would_skip"] == ([] if held else ["test/test_other.py"])


def test_bounded_returns_the_value_or_reraises_the_error() -> None:
    assert cts.bounded(lambda: 3, FALLBACK_TIMEOUT_SECS) == 3
    with pytest.raises(ZeroDivisionError):
        cts.bounded(lambda: 1 // 0, FALLBACK_TIMEOUT_SECS)


def test_module_names_and_grep_patterns() -> None:
    assert cts.ctm.module_name("src/kiro_crew/acp/mod.py") == "kiro_crew.acp.mod"
    assert cts.ctm.module_name("src/kiro_crew/acp/__init__.py") == "kiro_crew.acp"
    assert cts.ctm.module_name("test/acp_client_helpers.py") == "acp_client_helpers"
    assert cts.ctm.module_name("README.md") is None
    fixed, confirm, wrapped = cts.name_patterns(["kiro_crew.acp.mod", "helpers"])
    assert fixed == ["helpers", "kiro_crew.acp", "kiro_crew.acp.mod"]
    assert cts.name_patterns([]) == ([], re.compile(r"(?!)"), re.compile(r"(?!)"))
    assert wrapped.search("from kiro_crew.acp import (")
    assert wrapped.search("from  kiro_crew.acp \\")
    assert wrapped.search("from kiro_crew.acp import (  # deps")
    assert wrapped.search("from kiro_crew.acp import (other,  # deps")
    # Closed on its own line: the confirming regex reads it whole.
    assert not wrapped.search("from kiro_crew.acp import (other)  # (")
    # Only the changed module's own package is worth parsing a file for.
    assert not wrapped.search("from kiro_crew.acp.client import (")

    def hit(line: str) -> bool:
        return confirm.search(line) is not None

    assert hit("from kiro_crew.acp.mod import f")
    assert hit("from kiro_crew.acp import other, mod")
    # Any valid keyword spacing.
    assert hit("from kiro_crew.acp    import mod")
    assert hit("from kiro_crew.acp import\tmod")
    assert hit("from\tkiro_crew.acp import mod")
    assert hit("from kiro_crew.acp import(mod)")
    assert not hit("from kiro_crew.acp importer mod")
    assert hit('monkeypatch.setattr("kiro_crew.acp.mod.f", g)')
    assert hit("from helpers import x")
    assert not hit("from kiro_crew.acp.model import f")
    assert not hit("from kiro_crew.acp import modest")
    assert not hit("from test_helpers import x")


def test_git_grep_and_ls_files_read_the_tracked_test_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    plain, tmp_path = tmp_path / "plain", tmp_path / "repo"
    plain.mkdir()
    (tmp_path / "test").mkdir(parents=True)
    (tmp_path / "test" / "test_x.py").write_text(
        "from kiro_crew.acp import mod\n", encoding="utf-8"
    )
    # A prefilter hit the regex then rejects.
    (tmp_path / "test" / "test_y.py").write_text(
        "from kiro_crew.acp import modest\n", encoding="utf-8"
    )
    (tmp_path / "test" / "helpers.py").write_text("", encoding="utf-8")
    # Wrapped imports: the leaf is on a later line than `from ... import`.
    (tmp_path / "test" / "test_wrapped.py").write_text(
        "from kiro_crew.acp import (\n    other,\n    mod,\n)\n", encoding="utf-8"
    )
    (tmp_path / "test" / "test_backslash.py").write_text(
        "from kiro_crew.acp import other, \\\n    mod\n", encoding="utf-8"
    )
    (tmp_path / "test" / "test_spaced.py").write_text(
        "from kiro_crew.acp    import\tmod\n", encoding="utf-8"
    )
    (tmp_path / "test" / "test_wrapped_spaced.py").write_text(
        "from  kiro_crew.acp \\\n    import mod\n", encoding="utf-8"
    )
    # A comment after the open parenthesis, or after a name on the opening line.
    (tmp_path / "test" / "test_commented.py").write_text(
        "from kiro_crew.acp import (  # deps\n    mod,\n)\n", encoding="utf-8"
    )
    (tmp_path / "test" / "test_commented_open.py").write_text(
        "from kiro_crew.acp import (other,  # deps\n    mod)\n", encoding="utf-8"
    )
    (tmp_path / "test" / "test_wrapped_other.py").write_text(
        "from kiro_crew.acp import (\n    modest,\n)\n", encoding="utf-8"
    )
    # Unparseable: the signal is kept rather than lost.
    (tmp_path / "test" / "test_broken.py").write_text(
        "from kiro_crew.acp import (\n", encoding="utf-8"
    )
    for argv in (["git", "init", "-q"], ["git", "add", "."]):
        subprocess.run(
            argv, cwd=tmp_path, check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
        )
    assert cts.git_grep(["kiro_crew.acp.mod"], tmp_path) == {
        "test/test_backslash.py",
        "test/test_broken.py",
        "test/test_commented.py",
        "test/test_commented_open.py",
        "test/test_spaced.py",
        "test/test_wrapped.py",
        "test/test_wrapped_spaced.py",
        "test/test_x.py",
    }
    assert cts.git_grep(["nothing.here"], tmp_path) == set()
    assert cts.git_grep([], tmp_path) == set()
    assert cts.git_test_files(tmp_path) == [
        "test/test_backslash.py",
        "test/test_broken.py",
        "test/test_commented.py",
        "test/test_commented_open.py",
        "test/test_spaced.py",
        "test/test_wrapped.py",
        "test/test_wrapped_other.py",
        "test/test_wrapped_spaced.py",
        "test/test_x.py",
        "test/test_y.py",
    ]
    with pytest.raises(subprocess.CalledProcessError):
        cts.git_grep(["x"], plain)


def test_grep_rows_keep_a_path_that_holds_a_line_break_whole() -> None:
    out = "test/test_a\nb.py\0import x\ntest/test_c\u2028d.py\0from y import (\f\n"
    assert cts.grep_rows(out) == [
        ("test/test_a\nb.py", "import x"),
        ("test/test_c\u2028d.py", "from y import (\f"),
    ]
    assert cts.grep_rows("") == []


def test_git_grep_finds_a_test_whose_name_holds_a_line_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U+2028 is a legal file name character on every platform, and str.splitlines
    breaks at it, which cut the name in two and lost the file."""
    _isolate_git(tmp_path, monkeypatch)
    name = "test/test_a\u2028b.py"
    (tmp_path / "test").mkdir()
    (tmp_path / name).write_text("from kiro_crew.acp import mod\n", encoding="utf-8")
    for argv in (["git", "init", "-q"], ["git", "add", "."]):
        subprocess.run(
            argv, cwd=tmp_path, check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
        )
    assert cts.git_grep(["kiro_crew.acp.mod"], tmp_path) == {name}
    assert cts.git_grep(["kiro_crew.acp.mod"], tmp_path, within=[name]) == {name}


def test_checked_in_rates_make_only_g_skippable() -> None:
    assert cts.load_rates(cts.RATES) == ({"G"}, 20)


def _isolate_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No host git config (signing, hooks, templates) reaches a temp repo, and no
    # repository above `tmp_path` is found wherever the host's tmp dir sits.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _repo(root: Path, *commits: dict[str, str]) -> list[str]:
    """A git repository at `root` with one commit per `{path: text}`; their SHAs."""
    shas = []
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for files in commits:
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        for argv in (["init", "-q"], ["add", "."], [*identity, "commit", "-qm", "c"]):
            subprocess.run(
                ["git", *argv],
                cwd=root,
                check=True,
                capture_output=True,
                timeout=FALLBACK_TIMEOUT_SECS,
            )
        shas.append(cts.rev_parse("HEAD", root))
    return shas


def _main(
    tmp_path: Path, bundle_text: str | None, *extra: str, root: Path | None = None
) -> tuple[int, dict]:
    bundle = tmp_path / "bundle.json"
    if bundle_text is not None:
        bundle.write_text(bundle_text, encoding="utf-8")
    diff = tmp_path / "diff.txt"
    diff.write_text("M\tsrc/kiro_crew/testing/wait.py\n", encoding="utf-8")
    out = tmp_path / "verdict.json"
    argv = ["--root", str(root or tmp_path), "--bundle", str(bundle), "--name-status", str(diff)]
    code = cts.main([*argv, "--out", str(out), *extra])
    return code, json.loads(out.read_text(encoding="utf-8"))


def test_cli_writes_a_select_verdict_for_a_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(
        repo,
        {
            "src/kiro_crew/testing/wait.py": "",
            "test/metrics/test_schema.py": "",
            "test/test_gate.py": "",
            "test/test_commented.py": "from kiro_crew.testing import (  # deps\n    wait,\n)\n",
            "test/test_other.py": "",
        },
    )
    bundle = {
        "schema": 1,
        "commit": "c0ffee",
        "tests": {"test/metrics/test_schema.py": 3, "test/test_other.py": 1},
        "files": {"src/kiro_crew/testing/wait.py": [0]},
        "cochange": {},
        # Precomputed: the live guard scan does not run.
        "guard": ["test/test_gate.py"],
    }
    code, verdict = _main(tmp_path, json.dumps(bundle), root=repo)
    assert code == 0
    assert set(verdict) == {
        "schema",
        "base",
        "head",
        "bundle_commit",
        "verdict",
        "reason",
        "tiers",
        "would_skip",
        "would_run_share",
        "covered",
        "unknown",
        "windows",
        "timings",
    }
    assert verdict["schema"] == 1 and verdict["bundle_commit"] == "c0ffee"
    # Where the time went: the parts are inside the whole, and the diff's one edited module is counted.
    timings = verdict["timings"]
    assert set(timings) == {"load", "readers", "score", "modified_py"}
    assert 0 <= timings["load"] <= timings["score"] and 0 <= timings["readers"] <= timings["score"]
    assert timings["modified_py"] == 1
    assert verdict["covered"] == {}
    assert verdict["base"] is None and verdict["head"] is None
    assert verdict["verdict"] == "select" and verdict["reason"] is None
    assert verdict["tiers"]["A"] == ["test/test_gate.py"]
    assert verdict["tiers"]["B"] == ["test/metrics/test_schema.py"]
    # A commented, wrapped import of the changed module is a signal, not G.
    assert verdict["tiers"]["D"] == ["test/test_commented.py"]
    assert verdict["tiers"]["G"] == verdict["would_skip"] == ["test/test_other.py"]
    # The two files the map lacks weigh its mean, 2 node ids each.
    assert verdict["would_run_share"] == pytest.approx(7 / 8)
    assert verdict["unknown"] == {"new": 2, "never_runs": 0, "held": 0}


# A built-in app's backend, as the map records one: the tests that boot the dashboard
# ran the facade (`routes.py`), and only one test ran the part a diff changes.
_DEMO = "src/kiro_crew/apps/builtins/demo/backend/"
BACKEND_BUNDLE = {
    "schema": 1,
    "commit": "abc",
    "tests": {
        "test/test_boot_a.py": 1,
        "test/test_boot_b.py": 1,
        "test/test_other_app.py": 1,
        "test/test_part.py": 1,
        "test/test_unrelated.py": 1,
    },
    "files": {
        _DEMO + "routes.py": [0, 1],
        _DEMO + "routes_parts/writes.py": [3],
        "src/kiro_crew/apps/builtins/other/backend/routes.py": [2],
        "src/kiro_crew/apps/builtins/demo/manifest_paths.py": [4],
    },
    "cochange": {},
}
BACKEND_UNIVERSE = [*BACKEND_BUNDLE["tests"], "test/test_names_the_backend.py"]


def _score_backend(diff: str, narrow_reach_max: int) -> tuple[dict, list[list[str]]]:
    asked: list[list[str]] = []

    def grep(modules: list[str]) -> set[str]:
        asked.append(modules)
        backend = "kiro_crew.apps.builtins.demo.backend"
        return {"test/test_names_the_backend.py"} if backend in modules else set()

    verdict = cts.score(
        ctm.parse_name_status(diff),
        BACKEND_BUNDLE,
        BACKEND_UNIVERSE,
        GUARD,
        skippable={"G"},
        narrow_reach_max=narrow_reach_max,
        grep=grep,
    )
    return verdict, asked


@pytest.mark.parametrize("reach, tier", [(5, "B"), (1, "C")])
def test_a_change_to_one_file_of_an_app_backend_links_every_test_of_that_backend(
    reach: int, tier: str
) -> None:
    verdict, asked = _score_backend(f"M\t{_DEMO}routes_parts/writes.py\n", reach)
    tier_of = {test: k for k, tests in verdict["tiers"].items() for test in tests}
    # The facade's tests run, by the same reach rule as a changed file's own links.
    assert tier_of["test/test_boot_a.py"] == tier_of["test/test_boot_b.py"] == tier
    # A test that imports the backend package names it, so it runs as D.
    assert asked == [
        [
            "kiro_crew.apps.builtins.demo.backend",
            "kiro_crew.apps.builtins.demo.backend.routes_parts.writes",
        ]
    ]
    assert tier_of["test/test_names_the_backend.py"] == "D"
    # Another app's backend, and a test with no link, stay skippable.
    assert tier_of["test/test_other_app.py"] == tier_of["test/test_unrelated.py"] == "G"


def test_a_change_outside_an_app_backend_adds_no_backend_link() -> None:
    verdict, asked = _score_backend("M\tsrc/kiro_crew/apps/builtins/demo/manifest_paths.py\n", 5)
    tier_of = {test: k for k, tests in verdict["tiers"].items() for test in tests}
    assert asked == [["kiro_crew.apps.builtins.demo.manifest_paths"]]
    assert tier_of["test/test_unrelated.py"] == "B"
    assert tier_of["test/test_boot_a.py"] == tier_of["test/test_boot_b.py"] == "G"


@pytest.mark.parametrize(
    "path, backend",
    [
        (_DEMO + "routes.py", _DEMO),
        (_DEMO + "routes_parts/writes.py", _DEMO),
        ("src/kiro_crew/apps/builtins/demo/frontend/index.py", None),
        ("src/kiro_crew/apps/builtins/backend/routes.py", None),
        ("src/kiro_crew/apps/routes.py", None),
        ("test/apps/builtins/demo/backend/test_x.py", None),
    ],
)
def test_app_backend_names_the_backend_a_path_is_part_of(path: str, backend: str | None) -> None:
    assert cts.app_backend(path) == backend
    if backend:
        assert cts.backend_package(backend) == "kiro_crew.apps.builtins.demo.backend"


def test_a_function_table_links_only_the_tests_that_ran_the_changed_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    path = "src/kiro_crew/testing/wait.py"
    two = "def f():\n    return 1\n\n\ndef g():\n    return {}\n"
    tree = {
        path: two.format(2),
        "test/test_f.py": "",
        "test/test_g.py": "",
        "test/test_gate.py": "",
    }
    base, head = _repo(repo, tree, {path: two.format(3)})
    bundle = {
        "schema": 1,
        "commit": "c0ffee",
        "tests": {"test/test_f.py": 1, "test/test_g.py": 1},
        "files": {path: [0, 1]},
        "functions": {path: {"f": [1, 2, [0]], "g": [5, 6, [1]]}},
        "cochange": {},
        "guard": ["test/test_gate.py"],
    }
    (tmp_path / "bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
    out = tmp_path / "verdict.json"
    argv = ["--root", str(repo), "--bundle", str(tmp_path / "bundle.json"), "--out", str(out)]
    assert cts.main([*argv, "--base", base, "--head", head]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))
    # Only g changed: test_f, which never ran g, has no signal left.
    assert verdict["tiers"]["B"] == ["test/test_g.py"]
    assert verdict["tiers"]["G"] == verdict["would_skip"] == ["test/test_f.py"]


def test_without_a_guard_table_the_live_guard_scan_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(repo, {"src/kiro_crew/testing/wait.py": "", "test/test_x.py": ""})
    bundle = {**BUNDLE, "files": {"src/kiro_crew/testing/wait.py": [0]}}
    code, verdict = _main(tmp_path, json.dumps(bundle), root=repo)
    # The scan of this tree finds no test reading the test tree.
    assert code == 0 and verdict["verdict"] == "full"
    assert verdict["reason"] == "fallback: guard tier is empty: refusing to reduce"


@pytest.mark.parametrize(
    "bundle_text",
    [
        None,
        "{not json",
        json.dumps({"schema": 99}),
        json.dumps([1]),
        # A present table of the wrong shape is corrupt, not missing.
        json.dumps({**BUNDLE, "cochange": {"src/kiro_crew/acp/mod.py": "test/test_x.py"}}),
        json.dumps({**BUNDLE, "cochange": {"src/kiro_crew/acp/mod.py": [1]}}),
        json.dumps({**BUNDLE, "cochange": []}),
        json.dumps({**BUNDLE, "files": {"src/kiro_crew/acp/mod.py": [3]}}),
        json.dumps({**BUNDLE, "files": {"src/kiro_crew/acp/mod.py": 0}}),
        json.dumps({**BUNDLE, "files": {"src/kiro_crew/acp/mod.py": [True]}}),
        json.dumps({**BUNDLE, "functions": {"src/kiro_crew/acp/mod.py": {"f": [1, 2, [3]]}}}),
        json.dumps({**BUNDLE, "functions": {"src/kiro_crew/acp/mod.py": [[1, 2, [0]]]}}),
        json.dumps({**BUNDLE, "tests": {"test/test_narrow.py": "2"}}),
        json.dumps({**BUNDLE, "tests": {"test/test_narrow.py": -1}}),
        json.dumps({**BUNDLE, "tests": ["test/test_narrow.py"]}),
        json.dumps({**BUNDLE, "guard": "test/test_gate.py"}),
        json.dumps({**BUNDLE, "guard": [1]}),
    ],
)
def test_no_or_a_corrupt_bundle_is_a_full_verdict_and_exit_0(
    tmp_path: Path, bundle_text: str | None
) -> None:
    code, verdict = _main(tmp_path, bundle_text)
    assert code == 0 and verdict["verdict"] == "full" and verdict["reason"]
    assert verdict["would_skip"] == [] and verdict["would_run_share"] == 1.0
    assert set(verdict["tiers"]) == set(cts.TIERS)


def test_the_time_out_abandons_unfinished_work_with_a_full_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, finished = threading.Event(), threading.Event()

    def stuck(args: argparse.Namespace, grep: cts.Grep) -> tuple[None, dict]:
        try:
            release.wait(FALLBACK_TIMEOUT_SECS)
        finally:
            finished.set()
        return None, cts.full_verdict("never reached")

    monkeypatch.setattr(cts, "_score_args", stuck)
    try:
        code, verdict = _main(tmp_path, json.dumps(BUNDLE), "--timeout", "0.05")
    finally:
        release.set()
        assert finished.wait(FALLBACK_TIMEOUT_SECS)
    assert code == 0 and verdict["verdict"] == "full"
    assert verdict["reason"] == "TimeoutError: scoring did not finish within 0.05s"


def test_cli_usage_and_an_unwritable_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(repo, {"test/test_x.py": ""})
    bundle = tmp_path / "b.json"
    assert cts.main(["--bundle", str(bundle), "--out", str(tmp_path / "v.json")]) == 2
    bundle.write_text(json.dumps({**BUNDLE, "guard": ["test/test_gate.py"]}), encoding="utf-8")
    out = tmp_path / "missing-dir" / "v.json"
    argv = ["--root", str(repo), "--bundle", str(bundle), "--out", str(out)]
    assert cts.main([*argv, "--base", "HEAD", "--head", "HEAD"]) == 0 and not out.exists()


def test_a_head_other_than_the_checkout_is_a_full_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    first, second = _repo(
        repo, {"test/test_x.py": "from kiro_crew.acp import mod\n"}, {"test/test_x.py": "\n"}
    )
    bundle = tmp_path / "b.json"
    bundle.write_text(json.dumps({**BUNDLE, "guard": ["test/test_gate.py"]}), encoding="utf-8")
    out = tmp_path / "v.json"
    # HEAD~1 still imports the module; its test tree is not the checkout's.
    argv = ["--root", str(repo), "--bundle", str(bundle), "--out", str(out)]
    assert cts.main([*argv, "--base", "HEAD~1", "--head", "HEAD~1"]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["verdict"] == "full" and f"not --head {first}" in verdict["reason"]
    assert verdict["would_skip"] == []
    assert cts.main([*argv, "--base", "HEAD~1", "--head", "HEAD"]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))
    # The revisions are written as the commit SHAs they name.
    assert (verdict["base"], verdict["head"]) == (first, second)
    assert verdict["reason"] is None and verdict["tiers"]["A"] == [
        "test/test_gate.py",
        "test/test_x.py",
    ]


def test_a_revision_that_names_no_commit_is_a_full_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(repo, {"test/test_x.py": ""})
    out = tmp_path / "v.json"
    argv = ["--root", str(repo), "--bundle", str(tmp_path / "b.json"), "--out", str(out)]
    assert cts.main([*argv, "--base", "nope", "--head", "HEAD"]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["verdict"] == "full" and verdict["reason"].startswith("CalledProcessError")
    assert (verdict["base"], verdict["head"]) == ("nope", "HEAD")


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux keeps a non-UTF-8 file name")
def test_a_test_file_name_that_is_not_utf8_is_a_full_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No selected list can name it as the checkout spells it, so the run is never narrowed.
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(repo, {"test/test_x.py": "", "test/test_\udcff.py": ""})
    bundle = tmp_path / "b.json"
    bundle.write_text(json.dumps({**BUNDLE, "guard": ["test/test_gate.py"]}), encoding="utf-8")
    out = tmp_path / "v.json"
    argv = ["--root", str(repo), "--bundle", str(bundle), "--out", str(out)]
    assert cts.main([*argv, "--base", "HEAD", "--head", "HEAD"]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["verdict"] == "full" and verdict["reason"].startswith("UnicodeDecodeError")
    assert verdict["would_skip"] == []


def test_a_diff_that_was_not_scored_has_no_timings(tmp_path: Path) -> None:
    # No bundle: nothing was loaded, read or scored, so there is nothing to time.
    code, verdict = _main(tmp_path, None)
    assert code == 0 and verdict["verdict"] == "full"
    assert "timings" not in verdict


def test_the_timings_say_what_each_part_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _isolate_git(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _repo(
        repo, {"src/kiro_crew/testing/wait.py": "", "test/test_gate.py": "", "test/test_o.py": ""}
    )
    bundle = {
        "schema": 1,
        "commit": "c0ffee",
        "tests": {"test/test_o.py": 1},
        "files": {"src/kiro_crew/testing/wait.py": [0]},
        "cochange": {},
        "guard": ["test/test_gate.py"],
    }
    # A clock that moves one second each time it is read: a part's time is the reads inside it.
    clock = ManualClock(monotonic_start=0.0, tick=1.0)
    clock.install(monkeypatch, cts)
    clock.install(monkeypatch, cts.data_readers)
    code, verdict = _main(tmp_path, json.dumps(bundle), root=repo)
    assert code == 0 and verdict["verdict"] == "select"
    timings = verdict["timings"]
    # The bundle is read between two readings of the clock, and nothing else is.
    assert timings["load"] == 1.0
    # No doc and no frontend path: no scan ran, whatever the clock did meanwhile.
    assert timings["readers"] == 0.0
    # The whole spans the load and the readings after it.
    assert timings["score"] >= 2.0
    # A diff with a prose doc runs the readers scan, and its time is counted apart.
    argv = ["--root", str(repo), "--bundle", str(tmp_path / "bundle.json")]

    def timed(rows: str) -> dict:
        diff, out = tmp_path / "diff-2.txt", tmp_path / "verdict-2.json"
        diff.write_text(rows, encoding="utf-8")
        assert cts.main([*argv, "--name-status", str(diff), "--out", str(out)]) == 0
        return json.loads(out.read_text(encoding="utf-8"))["timings"]

    timings = timed("M\tsrc/kiro_crew/testing/wait.py\nM\tdocs/guide.md\nM\ttest/test_o.py\n")
    assert 1.0 <= timings["readers"] < timings["score"]
    assert timings["modified_py"] == 2
    # Modified `.py` files only: not the doc, an added file or a deleted one.
    rows = "M\tsrc/kiro_crew/testing/wait.py\nA\ttest/test_new.py\nD\tsrc/kiro_crew/gone.py\n"
    assert timed(rows)["modified_py"] == 1
