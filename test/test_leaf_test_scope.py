"""Pin the leaf-test reduction: every escalation fires, and CI calls the script.

The reduction this guards replaces the sharded backend suite with a small set for
a diff that only MODIFIES leaf test modules. That is safe only while each
escalation below holds, so each is asserted directly rather than trusted from the
script's own self-test -- and the self-test is additionally executed here, so
`--test` rotting is a test failure rather than a silent no-op.

Two reach paths need their own tests: `test_workflows_presence` reaches the `test/`
tree via `Path(__file__).resolve().parent` + `.glob(...)`, which a `/ "test"` regex
misses, and five files reach a test module through `importlib.import_module`, which
no import-statement pattern sees.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

# One xdist worker for the whole module: every test here derives from ONE module-cached
# index of test/, scripts/ and src/ (rglob + read + two regexes per file, ~3s). Under
# `--dist loadgroup` an unmarked module is spread across workers and each worker
# re-pays that scan. Grouping keeps the index single-copy per run.
pytestmark = pytest.mark.xdist_group(name="tree_scan_test_leaf_test_scope")
REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT.joinpath("scripts", "leaf_test_scope.py")
TEST_DIR = REPO_ROOT.joinpath("test")

sys.path.insert(0, str(REPO_ROOT.joinpath("scripts")))

import leaf_test_scope as mod  # noqa: E402  (path set immediately above)


def _resolved(paths: list[str], code: str = "M") -> object:
    return mod.classify({p: code for p in paths})[0]


def _reason(paths: list[str], code: str = "M") -> str:
    return mod.classify({p: code for p in paths})[1]


@pytest.fixture(scope="module")
def clean_leaf(all_corpus_gates: list[str]) -> str:
    """A leaf nothing imports, mentions or reads by name, and that is not itself a gate.

    Discovered rather than hardcoded: naming one in a string literal would make
    `mentions_of` find it (that scan covers `scripts/` and `test/`), so the
    fixture would disqualify the very file it selects.
    """
    gates = set(all_corpus_gates)
    for candidate in sorted(TEST_DIR.glob("test_*.py")):
        rel = mod._rel_posix(candidate, REPO_ROOT)
        if rel in gates:
            continue
        if mod.importers_of({candidate.stem}, REPO_ROOT):
            continue
        if mod.mentions_of({candidate.stem}, REPO_ROOT):
            continue
        if mod.readers_of({candidate.stem}, REPO_ROOT):
            continue
        return rel
    pytest.fail("no clean leaf test file found in this repo")


def test_script_exists_and_self_test_passes() -> None:
    assert SCRIPT.is_file(), "scripts/leaf_test_scope.py is missing"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--test"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, (
        f"leaf_test_scope.py --test failed (rc={proc.returncode}):\n"
        f"{proc.stdout}\n{proc.stderr}"
    )


# ── the reduction is only offered for a genuinely test-only diff ───────────────


@pytest.mark.parametrize(
    "path",
    [
        "src/kiro_crew/session.py",
        "src/kiro_crew/dashboard/server.py",
        "docs/architecture/overview.md",
        "README.md",
        "setup.cfg",
        "website/src/App.tsx",
    ],
)
def test_any_non_test_path_escalates(path: str) -> None:
    assert _resolved([path]) is None, f"{path} must not qualify for the leaf reduction"


def test_a_leaf_mixed_with_source_escalates(clean_leaf: str) -> None:
    assert _resolved([clean_leaf, "src/kiro_crew/agent.py"]) is None


@pytest.mark.parametrize(
    ("path", "printed"),
    [
        ("test/test_cr\rname.py", '"test/test_cr\\rname.py"'),
        ("test/test_nl\nname.py", '"test/test_nl\\nname.py"'),
        ("scripts/tab\tname.py", '"scripts/tab\\tname.py"'),
        (".github/workflows/cr\r.yml", '".github/workflows/cr\\r.yml"'),
        ("scripts/plain name.py", "scripts/plain name.py"),
    ],
)
def test_a_name_in_the_verdict_is_one_line_of_output(path: str, printed: str) -> None:
    """A control character in a changed name is printed C-quoted, as git quotes it, so a
    CR cannot send the cursor back over the name; any other name is printed as it is."""
    reason = _reason([path])
    assert printed in reason, reason
    assert not any(ord(c) < 0x20 for c in reason), repr(reason)


def test_plan_prints_a_name_holding_a_cr_quoted() -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--plan", "--files", "test/test_cr\rname.py"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        check=False,
    )
    assert proc.returncode == mod.NOT_ELIGIBLE, proc.stderr
    # Windows text-mode stdout ends each line with CRLF; only a CR inside a name is a defect.
    stdout = proc.stdout.replace(b"\r\n", b"\n")
    assert b'"test/test_cr\\rname.py"' in stdout, stdout
    assert b"\r" not in stdout, stdout


# ── shared test input is never a leaf ─────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "test/conftest.py",
        "test/source_corpus.py",
        "test/spawn_test_helpers.py",
        "test/chat_test_helpers.py",
        "test/tmpdir_helpers.py",
        "test/windows-expected-failures.txt",
        "test/windows-collect-ignore.txt",
        "test/fixtures/npm-audit/report.json",
        "test/workflows/some_helper.py",
    ],
)
def test_shared_test_input_escalates(path: str) -> None:
    assert _resolved([path]) is None, f"{path} is shared input and must escalate"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows forbids a newline in a file name")
def test_a_name_ending_in_a_newline_is_not_a_leaf(tmp_path: Path) -> None:
    """Such a name, taken as a leaf, reaches the one-path-per-line targets list."""
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    gate = "FILES = sorted(Path(__file__).parent.glob('test_*.py'))\n"
    test_dir.joinpath("test_gate.py").write_text(gate, encoding="utf-8")
    test_dir.joinpath("test_x.py\n").write_text("", encoding="utf-8")
    resolved, reason = mod.classify({"test/test_x.py\n": "M"}, tmp_path)
    assert resolved is None, reason
    assert reason.startswith('full suite: "test/test_x.py\\n" is shared test input'), reason


def test_every_named_shared_helper_still_exists() -> None:
    """A rule pinned against a path that is absent protects nothing."""
    for name in ("conftest.py", "source_corpus.py", "spawn_test_helpers.py"):
        assert TEST_DIR.joinpath(name).is_file(), f"test/{name} vanished; update this gate"


# ── only a MODIFICATION qualifies: adds and deletes change the file SET ───────


@pytest.mark.parametrize("code", ["A", "D"])
def test_adding_or_deleting_a_leaf_escalates(clean_leaf: str, code: str) -> None:
    """The rule that closes the tree-scanning-gate class by construction.

    A presence gate, an ignore-list assertion, or "every module has a referencing
    test" all assert on the SET of test files. An in-place edit cannot change that
    set; an add, delete or rename can, so those run the full suite.
    """
    assert _resolved([clean_leaf], code) is None
    assert "not a modification" in _reason([clean_leaf], code)


def test_a_rename_is_seen_as_its_delete_and_add_not_as_an_edit() -> None:
    """`--no-renames` is why: an 'R' status would read as a single edit."""
    assert "--no-renames" in SCRIPT.read_text(encoding="utf-8")


# ── a test module another file reaches is shared input, not a leaf ────────────


def test_statically_imported_test_modules_escalate() -> None:
    """These are real cross-test imports in this repo, not hypotheticals."""
    for stem in ("test_chat_slack", "test_connections_warm", "test_error_code_contract"):
        path = f"test/{stem}.py"
        assert TEST_DIR.joinpath(f"{stem}.py").is_file(), f"{path} vanished; update this gate"
        assert _resolved([path]) is None, f"{path} is imported elsewhere and must escalate"


def test_reverse_import_scan_finds_a_function_body_import() -> None:
    """`test_chat_fork_error_codes` imports its gate INSIDE a test body.

    Anchoring the import pattern to column zero would call that module a leaf.
    """
    assert "test_error_code_contract" in mod.importers_of({"test_error_code_contract"}, REPO_ROOT)


def test_a_dynamically_imported_test_module_escalates() -> None:
    """`importlib.import_module` on a test module must escalate.

    Five files reach `test_slack_golden_transcript` that way. No import-statement
    pattern sees it, so the mention check -- which is spelling-independent -- is
    what keeps the module from being misclassified as a leaf.
    """
    stem = "test_slack_golden_transcript"
    assert TEST_DIR.joinpath(f"{stem}.py").is_file(), "fixture module vanished"
    assert (
        mod.importers_of({stem}, REPO_ROOT) == {}
    ), "if a static import appears, this test no longer covers the dynamic path"
    assert stem in mod.mentions_of({stem}, REPO_ROOT)
    assert _resolved([f"test/{stem}.py"]) is None


def test_the_mention_scan_leaves_a_clean_leaf_alone(clean_leaf: str) -> None:
    stem = Path(clean_leaf).stem
    assert mod.mentions_of({stem}, REPO_ROOT) == {}


# ── corpus gates: tests that read the test/ tree as data ──────────────────────


@pytest.fixture(autouse=True, scope="module")
def _release_the_scripts_corpus_after_module():
    """Drop ``leaf_test_scope``'s tree index once this module is done with it.

    ``_checkout_index`` is an unbounded ``lru_cache`` of the checkout's index.
    It holds only the names the script asks about (which module each file imports,
    which quoted tokens it carries) -- under 20 MiB -- never the files' text: the
    earlier design cached every ``.py`` under ``src/``, ``test/`` and ``scripts/``
    verbatim, which measured at +280 MiB RSS on the first test to touch it and
    stayed resident for the rest of the worker. Exact within one process, which is
    why the script has it, but in an xdist worker even the small index would be
    paid by every later test on that worker, so it goes at module end. The tests
    here still share it with each other.
    """
    yield
    mod._checkout_index.cache_clear()


@pytest.fixture(scope="module")
def all_corpus_gates() -> list[str]:
    """``corpus_gates(REPO_ROOT)`` is a pure function of the immutable repo tree
    for the duration of this run — several tests below call it with the exact
    same arguments, and re-running the ~158-file scan per test buys nothing.
    Computed once here; tests that instead need to observe a PATCHED
    ``mod.corpus_gates`` (the monkeypatch mutation guard) call through ``mod.``
    directly and do not use this fixture.
    """
    return mod.corpus_gates(REPO_ROOT)


def test_corpus_gate_derivation_is_non_empty(all_corpus_gates: list[str]) -> None:
    """An empty derivation and a broken scan look identical; fail on empty."""
    assert all_corpus_gates, "no corpus gates derived, which cannot be true here"


@pytest.mark.parametrize(
    "gate",
    [
        "test/test_coverage_omit_contract.py",
        "test/test_jsondecodeerror_redundancy_ratchet.py",
        "test/test_ci_surface_tests.py",
        # The one the first version MISSED -- it reaches the tree via
        # `Path(__file__).resolve().parent` + `.glob(...)`, never a `/ "test"` join.
        "test/test_workflows_presence.py",
    ],
)
def test_known_corpus_gates_are_derived(gate: str, all_corpus_gates: list[str]) -> None:
    assert REPO_ROOT.joinpath(gate).is_file(), f"{gate} vanished; update this gate"
    assert gate in all_corpus_gates


def test_the_missed_gate_needs_the_file_relative_rule(clean_leaf: str) -> None:
    """Mutation guard: the `/ "test"` join alone must not be enough to find it.

    If someone narrows the derivation to the join spelling,
    `test_workflows_presence` drops out and a diff that orphans a `workflows/` module merges green.
    """
    presence = REPO_ROOT.joinpath("test", "test_workflows_presence.py")
    text = presence.read_text(encoding="utf-8")
    assert not mod._JOINS_TEST_DIR.search(text), (
        'test_workflows_presence now writes a `/ "test"` join, so it no longer '
        "exercises the file-relative rule -- pick another file-relative gate"
    )
    assert mod._SCANS_A_DIR.search(text) and mod._REACHES_TEST_TREE.search(text)


# The fleet-probe suite's two self-scans read every file of the suite through
# `pipeline_conductor_fleet_probe_helpers.SUITE_FILES`, a glob in the helper.
_HELPER_GATES = (
    "test/test_pipeline_conductor_fleet_probe_cycle.py",
    "test/test_pipeline_conductor_fleet_probe_host_lines.py",
)


@pytest.mark.parametrize("gate", _HELPER_GATES)
def test_a_gate_that_reads_the_tree_through_a_helper_is_derived(
    gate: str, all_corpus_gates: list[str]
) -> None:
    """Mutation guard: each of these is a gate ONLY through the helper rule.

    Neither file enumerates a directory or joins `/ "test"`, so the per-file rule
    alone drops them, and a diff to a third file of the suite runs neither scan.
    """
    text = REPO_ROOT.joinpath(gate).read_text(encoding="utf-8")
    assert "SUITE_FILES" in text, f"{gate} no longer reads SUITE_FILES; pick another"
    scans_itself = mod._SCANS_A_DIR.search(text) or mod._JOINS_TEST_DIR.search(text)
    assert not scans_itself, f"{gate} now scans the tree itself; pick another helper gate"
    assert "pipeline_conductor_fleet_probe_helpers" in mod._tree_reading_helpers(TEST_DIR)
    assert gate in all_corpus_gates


def test_a_module_asked_about_alone_gets_the_answer_of_the_full_list(
    clean_leaf: str, all_corpus_gates: list[str]
) -> None:
    for rel in ("test/test_workflows_presence.py", *_HELPER_GATES, clean_leaf):
        assert mod.is_corpus_gate(rel, REPO_ROOT) == (rel in all_corpus_gates), rel


def test_an_edit_to_one_suite_file_runs_the_scans_over_the_suite() -> None:
    """The case that went green: `_argv_row` is read by both self-scans as data.

    A cwd `symlink_to` added there fails `_host_lines`'s scan in the full suite,
    and before the helper rule the leaf run held neither scan.
    """
    part = "test/test_pipeline_conductor_fleet_probe_argv_row.py"
    assert part not in _HELPER_GATES
    resolved = _resolved([part])
    assert isinstance(resolved, tuple), _reason([part])
    _changed, gates = resolved
    assert set(_HELPER_GATES) <= set(gates)


def test_accepted_run_always_includes_the_corpus_gates(
    clean_leaf: str, all_corpus_gates: list[str]
) -> None:
    resolved = _resolved([clean_leaf])
    assert isinstance(resolved, tuple)
    changed, gates = resolved
    assert set(all_corpus_gates) - {clean_leaf} == set(gates)


def test_a_broken_corpus_scan_forfeits_the_reduction(
    clean_leaf: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation guard: if the derivation returns nothing, escalate, never reduce."""
    monkeypatch.setattr(mod, "corpus_gates", lambda root: [])
    assert _resolved([clean_leaf]) is None


def test_the_leaf_lane_runs_the_gate_list_the_local_tier_runs(
    clean_leaf: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run_scoped_tests.tree_scan_tier`` runs ``gates_for`` before a push, so the lane
    answers with that function's list too, and the two cannot drift apart."""
    monkeypatch.setattr(mod, "gates_for", lambda paths, root: ["test/test_stand_in_gate.py"])
    assert _resolved([clean_leaf]) == ([clean_leaf], ["test/test_stand_in_gate.py"])


def test_the_gates_for_a_test_edit_add_only_the_readers_of_its_leaf_modules(
    tmp_path: Path,
) -> None:
    """The local tier passes any ``test/`` path, a helper or a subtree included. Only a
    leaf module's readers join the corpus gates, and an edited file never runs as a gate."""
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    files = {
        "test_gate.py": "FILES = sorted(Path(__file__).parent.glob('test_*.py'))\n",
        "test_target.py": "def test_kept():\n    pass\n",
        "test_reader.py": 'SOURCE = Path(__file__).parent / "test_target.py"\n',
        "test_helper_reader.py": 'SOURCE = Path(__file__).parent / "helper.py"\n',
        "helper.py": "X = 1\n",
    }
    for name, body in files.items():
        test_dir.joinpath(name).write_text(body, encoding="utf-8")

    edit = ["test/test_target.py", "test/helper.py", "test/fixtures/data.json"]
    assert mod.gates_for(edit, tmp_path) == ["test/test_gate.py", "test/test_reader.py"]
    assert mod.gates_for(["test/test_gate.py"], tmp_path) == []
    test_dir.joinpath("test_gate.py").unlink()
    assert mod.gates_for(edit, tmp_path) is None


def test_an_edit_to_a_file_another_test_reads_by_name_runs_that_test(
    all_corpus_gates: list[str],
) -> None:
    """The case that went green: the reader neither scans, joins, nor is a mention.

    `test_history_locking_remediation` parses `test_member_memory_runtime.py` and
    fails when a named test function leaves it. Before the reader lookup, a diff
    renaming that function ran the edited file alone and merged green.
    """
    reader = "test/test_history_locking_remediation.py"
    text = REPO_ROOT.joinpath(reader).read_text(encoding="utf-8")
    assert '"test_member_memory_runtime.py"' in text, f"{reader} stopped reading it; pick another"
    scans_itself = (
        mod._SCANS_A_DIR.search(text) and mod._REACHES_TEST_TREE.search(text)
    ) or mod._JOINS_TEST_DIR.search(text)
    assert not scans_itself, f"{reader} now scans the tree itself; pick another reader"
    assert reader not in all_corpus_gates, "a reader runs for the file it reads, not as a gate"

    resolved = _resolved(["test/test_member_memory_runtime.py"])
    assert isinstance(resolved, tuple), _reason(["test/test_member_memory_runtime.py"])
    _changed, gates = resolved
    assert reader in gates


def test_an_edit_to_a_listed_test_runs_the_audit_of_that_list(
    all_corpus_gates: list[str],
) -> None:
    """`test_windows_gap_list` reads every module its list names, through the list.

    Renaming a listed test leaves an entry that names nothing, which the audit
    fails on. The module picked here is one the audit's own source never names,
    so only the list connects the two.
    """
    audit = "test/test_windows_gap_list.py"
    text = REPO_ROOT.joinpath(audit).read_text(encoding="utf-8")
    assert '"windows-expected-failures.txt"' in text, f"{audit} stopped reading the list"
    assert audit not in all_corpus_gates, f"{audit} became a gate; this no longer tests the list"
    listing = TEST_DIR.joinpath("windows-expected-failures.txt").read_text(encoding="utf-8")
    for line in listing.splitlines():
        module = line.partition("::")[0].strip()
        stem = Path(module).stem
        if not (module.startswith("test/") and mod._LEAF_NAME.match(module[len("test/") :])):
            continue
        if f"{stem}.py" in text:
            continue
        if mod.importers_of({stem}, REPO_ROOT) or mod.mentions_of({stem}, REPO_ROOT):
            continue
        break
    else:
        pytest.fail("no listed leaf left that only the list names; update this test")

    resolved = _resolved([module])
    assert isinstance(resolved, tuple), _reason([module])
    _changed, gates = resolved
    assert audit in gates


def test_a_reader_runs_only_for_a_diff_that_touches_a_file_it_names(tmp_path: Path) -> None:
    """Every spelling of a read finds its reader, and none runs for another file."""
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    files = {
        "test_gate.py": "FILES = sorted(Path(__file__).parent.glob('test_*.py'))\n",
        "test_target.py": "def test_kept():\n    pass\n",
        "test_other.py": "def test_unrelated():\n    pass\n",
        "test_bare.py": 'SOURCE = Path(__file__).parent / "test_target.py"\n',
        "test_rooted.py": 'SOURCE = ROOT / "test/test_target.py"\n',
        "test_node_id.py": 'NODE = "test/test_target.py::test_kept"\n',
        "test_list_audit.py": 'LISTING = Path(__file__).with_name("audit-list.txt")\n',
        "audit-list.txt": "test/test_target.py::test_kept\n",
    }
    for name, body in files.items():
        test_dir.joinpath(name).write_text(body, encoding="utf-8")

    def gates_for(path: str) -> list[str]:
        resolved, reason = mod.classify({path: "M"}, tmp_path)
        assert isinstance(resolved, tuple), reason
        return resolved[1]

    assert gates_for("test/test_target.py") == [
        "test/test_bare.py",
        "test/test_gate.py",
        "test/test_list_audit.py",
        "test/test_node_id.py",
        "test/test_rooted.py",
    ]
    assert gates_for("test/test_other.py") == ["test/test_gate.py"]


@pytest.mark.parametrize(
    "line",
    [
        "import test_target",
        "    import test_target as target",
        "from test_target import X",
        "from test_target.part import X",
        "import  test_target",
        "import\ttest_target",
        "from \t test_target\timport X",
    ],
)
def test_an_import_is_found_however_it_is_spaced(tmp_path: Path, line: str) -> None:
    """The import pattern runs only on a text that holds one of ``_IMPORT_HINTS``, so a
    spelling without a hint would pass an imported module for a leaf."""
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    test_dir.joinpath("test_importer.py").write_text(f"X = 1\n{line}\n", encoding="utf-8")
    found = mod.importers_of({"test_target"}, tmp_path)
    assert found == {"test_target": "test/test_importer.py"}


@pytest.mark.parametrize("call", ["glob", "rglob", "iterdir", "scandir", "listdir", "walk"])
def test_every_directory_call_has_a_hint(call: str) -> None:
    assert mod._scans_a_dir(f"names = os.{call}(folder)")


@pytest.mark.parametrize(
    "under,gate",
    [
        ("", False),
        (", under='scripts'", False),
        (", under='test'", True),
        (", under=('src', 'test')", True),
        (", under='.'", True),
        (", under=source_corpus.TEST_TREES", True),
    ],
)
def test_a_question_about_the_test_files_makes_a_gate(
    tmp_path: Path, under: str, gate: bool
) -> None:
    """A guard that has ``source_corpus`` find the tests with its words joins no path."""
    (tmp_path / "test").mkdir()
    text = f"import source_corpus\nFOUND = source_corpus.texts_with('patch('{under})\n"
    (tmp_path / "test" / "test_asks.py").write_text(text, encoding="utf-8")
    assert mod._find_gates(tmp_path) == (["test/test_asks.py"] if gate else [])


def test_a_second_tree_at_the_same_path_is_indexed_afresh(tmp_path: Path) -> None:
    """pytest hands a passing test's removed ``tmp_path`` to a later test whose name
    shares its first 30 characters, so one path holds two trees in one worker. Every
    reader of the tree index must answer the second tree from its own files."""
    test_dir = tmp_path / "test"
    test_dir.mkdir()
    test_dir.joinpath("test_target.py").write_text("", encoding="utf-8")
    reader_text = 'import test_target\nNAME = "test_target"\nFILE = "test_target.py"\n'
    first = test_dir / "test_reader_one.py"
    first.write_text(reader_text, encoding="utf-8")
    assert mod.readers_of({"test_target"}, tmp_path) == ["test/test_reader_one.py"]

    first.unlink()
    test_dir.joinpath("test_reader_two.py").write_text(reader_text, encoding="utf-8")
    second = "test/test_reader_two.py"
    assert mod.importers_of({"test_target"}, tmp_path) == {"test_target": second}
    assert mod.mentions_of({"test_target"}, tmp_path) == {"test_target": second}
    assert mod.readers_of({"test_target"}, tmp_path) == [second]


# ── the accepted case ─────────────────────────────────────────────────────────


def test_a_modified_leaf_is_accepted_and_is_a_real_reduction(clean_leaf: str) -> None:
    resolved = _resolved([clean_leaf])
    assert isinstance(resolved, tuple)
    changed, gates = resolved
    assert clean_leaf in changed
    assert clean_leaf not in gates, "the changed file must not also run as a gate"
    total = len(list(TEST_DIR.glob("test_*.py")))
    assert len(changed) + len(gates) < total / 5, (
        f"{len(changed) + len(gates)} targets against {total} test files is not a "
        "useful reduction"
    )


def test_empty_diff_escalates() -> None:
    assert _resolved([]) is None
    assert "empty" in _reason([])


def test_accepted_targets_pass_the_shared_admission_check(clean_leaf: str) -> None:
    """Targets become pytest argv, so they go through run_scoped_tests' validator."""
    from run_scoped_tests import validated_targets

    resolved = _resolved([clean_leaf])
    assert isinstance(resolved, tuple)
    changed, gates = resolved
    assert validated_targets(changed + gates, REPO_ROOT) == changed + gates


def test_repeat_is_more_than_one_by_default() -> None:
    """A single isolated pass proves nothing about the flake it gates."""
    assert mod.DEFAULT_REPEAT >= 2


def test_run_repeats_the_changed_files_but_runs_the_gates_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gates are deterministic content assertions; repeating them buys nothing.

    At ~3 minutes a pass over ~158 files, repeating them would also dominate the
    run and undo the reduction.
    """
    calls: list[list[str]] = []

    class _Done:
        returncode = 0

    def fake_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        return _Done()

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "validated_targets", lambda targets, root: list(targets))
    assert mod.run(["test/a.py"], ["test/g1.py", "test/g2.py"], 3) == 0
    assert len(calls) == 4, "expected one gate pass plus three changed-file passes"
    assert "test/g1.py" in calls[0] and "test/a.py" not in calls[0]
    for call in calls[1:]:
        assert "test/a.py" in call and "test/g1.py" not in call


def test_run_argv_disables_coverage_and_ends_option_parsing(clean_leaf: str) -> None:
    argv = mod.pytest_argv([clean_leaf])
    assert "--no-cov" in argv, "a subset's coverage is not comparable to the repo floor"
    assert "--" in argv, "option parsing must end before selector-provided paths"
    assert argv.index("--") < argv.index(clean_leaf)


# ── path form: the Windows shard caught this, so pin it on every platform ─────


def test_rel_posix_normalises_a_windows_style_path() -> None:
    """The only Linux-detectable form of the bug that broke the Windows shard.

    `str(PureWindowsPath(...).relative_to(...))` yields backslashes, which
    `validated_targets` refuses outright. Asserting on real `Path` objects would
    pass on Linux either way, so drive the helper with an explicitly Windows path.
    """
    win_root = PureWindowsPath(r"D:\a\KiroCrew\KiroCrew")
    win_file = win_root / "test" / "test_ai_agent_runner_coverage.py"
    assert str(win_file.relative_to(win_root)) == r"test\test_ai_agent_runner_coverage.py"
    assert mod._rel_posix(win_file, win_root) == "test/test_ai_agent_runner_coverage.py"


def test_no_derived_path_carries_a_backslash(all_corpus_gates: list[str]) -> None:
    """Vacuous on POSIX by construction; it is the Windows shard this guards."""
    for gate in all_corpus_gates:
        assert "\\" not in gate, f"corpus gate is not POSIX-form: {gate!r}"


# ── CI must actually use it, and must not orphan the coverage jobs ────────────


def test_ci_workflow_invokes_the_selector() -> None:
    """A selector nothing calls is a dead path that looks exactly like a live one."""
    ci = REPO_ROOT.joinpath(".github", "workflows", "ci.yml").read_text(encoding="utf-8")
    assert "leaf_test_scope.py" in ci, "ci.yml does not call the leaf-test selector"


def _posix_bash() -> str | None:
    """A real POSIX bash, never Windows' WSL launcher.

    On a GitHub Windows runner `shutil.which("bash")` resolves to
    `C:\\Windows\\System32\\bash.exe`, which is the WSL *launcher*: with no
    distribution installed it prints "Windows Subsystem for Linux has no installed
    distributions" and exits 1. The guard below reads that non-zero exit as the
    workflow step being broken, so it failed on Windows for a reason that has
    nothing to do with the step. Git Bash ships on those runners, so find it and
    skip only when no POSIX shell exists at all.
    """
    if os.name != "nt":
        return shutil.which("bash")
    candidates: list[str] = []
    git = shutil.which("git")
    if git:
        # `<...>/Git/cmd/git.exe` and `<...>/Git/bin/git.exe` both sit one level
        # under the install root, so the sibling `bin/bash.exe` is the same hop.
        candidates.append(str(Path(git).resolve().parent.parent / "bin" / "bash.exe"))
    for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
        if root:
            candidates.append(str(Path(root) / "Git" / "bin" / "bash.exe"))
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        # Any PATH bash is fine EXCEPT the System32 one, which is the WSL stub.
        if entry and "system32" not in entry.lower():
            candidates.append(str(Path(entry) / "bash.exe"))
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _leaf_scope_step_body() -> str:
    """The `run:` body of ci.yml's `Decide leaf-test scope` step, verbatim.

    Extracted rather than duplicated: a copy of the shell in this test would pass
    while the workflow's real body was broken, which is the failure mode the guard
    exists to catch.
    """
    ci = REPO_ROOT.joinpath(".github", "workflows", "ci.yml").read_text(encoding="utf-8")
    marker = "      - name: Decide leaf-test scope"
    assert marker in ci, "the leaf-scope step was renamed; update this guard"
    after = ci.split(marker, 1)[1]
    assert "run: |" in after, "leaf-scope step has no run: block"
    lines = after.split("run: |", 1)[1].splitlines()
    body: list[str] = []
    for line in lines:
        if line.strip() and not line.startswith("          "):
            break
        body.append(line[10:] if line.startswith("          ") else line)
    text = "\n".join(body).strip("\n")
    assert "GITHUB_OUTPUT" in text, "extracted the wrong block"
    return text


@pytest.mark.parametrize(
    ("full_run", "base_sha", "case"),
    [
        ("false", "", "push build to main -- no PR base"),
        ("true", "deadbeef", "PR carrying the ci-full-run label"),
    ],
)
def test_the_leaf_scope_step_survives_set_u_on_the_full_suite_paths(
    tmp_path: Path, full_run: str, base_sha: str, case: str
) -> None:
    """Both full-suite paths skip the assignments, so every var must be pre-set.

    The step runs `set -uo pipefail` and the heredoc expands `$gates`
    unconditionally, so a var assigned only in the `else` branch crashes the
    `changes` job on a push to main and every `ci-full-run` PR, and takes all
    dependent jobs with it. This runs the REAL step body under the
    same shell flags GitHub Actions uses, so any future unbound variable in that
    step fails here instead of in CI.
    """
    bash = _posix_bash()
    if bash is None:
        pytest.skip("no POSIX bash on this host to run the workflow step body under")
    out = tmp_path / "gh_output"
    out.write_text("", encoding="utf-8")
    proc = subprocess.run(
        [bash, "-eo", "pipefail", "-c", _leaf_scope_step_body()],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "FULL_RUN": full_run,
            "BASE_SHA": base_sha,
            # Forward slashes: bash treats a backslash inside the quoted
            # redirection target as an escape, not a separator.
            "GITHUB_OUTPUT": out.as_posix(),
        },
        check=False,
    )
    assert proc.returncode == 0, (
        f"the leaf-scope step failed on the {case} path "
        f"(rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
    )
    assert "unbound variable" not in proc.stderr
    written = out.read_text(encoding="utf-8")
    assert "leaf_tests=false" in written, "a full-suite path must not claim a leaf run"
    assert "leaf_gates<<" in written, "the gates output must still be emitted"


def test_ci_keeps_an_escape_hatch_to_the_full_matrix() -> None:
    ci = REPO_ROOT.joinpath(".github", "workflows", "ci.yml").read_text(encoding="utf-8")
    assert "ci-full-run" in ci, "the full-matrix escape hatch must remain available"


def test_the_coverage_jobs_know_about_leaf_runs() -> None:
    """A leaf run uploads no coverage artifacts.

    `coverage-combine` is gated on `only_frontend != 'true'`, which is FALSE for a
    leaf diff (it is a backend diff), so without naming the leaf flag the job runs
    with nothing to combine and fails -- and `coverage-gate` then demands it be
    exactly 'success'. Both must recognise the leaf case.
    """
    ci = REPO_ROOT.joinpath(".github", "workflows", "ci.yml").read_text(encoding="utf-8")
    combine = ci.index("coverage-combine:")
    gate = ci.index("coverage-gate:")
    assert "leaf_tests" in ci[combine:gate], (
        "coverage-combine does not mention leaf_tests, so a leaf run would combine "
        "artifacts that were never uploaded"
    )
    assert "leaf_tests" in ci[gate:], (
        "coverage-gate does not mention leaf_tests, so it would demand a successful "
        "coverage-combine on a run that deliberately produced none"
    )
