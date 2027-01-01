"""Unit tests for the fact checks in scripts/docs_lint.py.

Each fact check earns its keep from where it draws the line, so each one is pinned
from both sides: the defect it must report, and the legitimate shape it must stay
silent about. The immunity halves are not padding -- every one of them was a
measured false positive before its exemption existed, and a check whose findings
are mostly false trains a maintainer to skim past the gate.

The baseline gets its own class. It is the only part that can silently disable
everything else: a refresh that ADDED a triple, or a filter that matched too
loosely, would turn the whole family into a formality.

Most tests build their own throwaway tree under ``tmp_path``. Three classes read the
real checkout on purpose, anchored through ``_REPO_ROOT``: ``TestShippedBaseline``
(the committed backlog is the artifact under test), ``TestEntryPointDocs`` (the
router files have to actually be there), and ``TestNoHostSideEffects``'s self-test
case (the gate's own probes build their own temporary trees). One dead-identifier test
loads the real Crew API generator to pin the spec and page directories it pairs.
Nothing writes outside
``tmp_path``.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from conftest import make_dir_link

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "docs_lint.py"


def _load():
    spec = importlib.util.spec_from_file_location("docs_lint", _SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["docs_lint"] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A minimal healthy doc tree: one index that links its one doc."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "README.md").write_text("# Docs\n\n- [Ok](ok.md)\n", encoding="utf-8")
    (docs / "ok.md").write_text("# Ok\n\nBody.\n", encoding="utf-8")
    return tmp_path


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _tokens(root: Path, check: str, *, strict: bool = False) -> set[str]:
    """Tokens reported for ``check``, failing and report-only halves together."""
    findings = gate.run(root, strict_identifiers=strict)
    return {f.token for f in findings.facts + findings.advisories if f.check == check}


class TestInvariantIds:
    def test_harness_source_comment_ids_must_exist_in_the_invariant_table(self, tree: Path) -> None:
        _write(
            tree,
            "docs/system-specs/modules/harness-parity.md",
            "| Id | Rule |\n|---|---|\n| H4 | First |\n| H13 | Second |\n",
        )
        _write(
            tree,
            "src/kiro_crew/harness.py",
            "# H4: valid citation\n"
            "def run():\n"
            '    """Valid citation (H13)."""\n'
            "    return 'H99 service'  # H99 is data, not an invariant citation\n"
            "# H99: missing invariant\n",
        )

        assert gate.run(tree).unknown_harness_invariants == ["src/kiro_crew/harness.py:5 -> H99"]


class TestPathExists:
    """A repo-anchored path resolves, or the doc is wrong."""

    def test_reports_a_path_that_names_no_file(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\nSee `src/kiro_crew/ghost.py`.\n")
        assert "src/kiro_crew/ghost.py" in _tokens(tree, gate.CHECK_PATH_EXISTS)

    @pytest.mark.parametrize(
        "shape",
        [
            "src/kiro_crew/ghost.py",
            "scripts/ghost.py",
            "scripts/ghost.sh",
            "website/src/pages/Ghost.tsx",
            "website/src/utils/ghost.ts",
            ".github/workflows/ghost.yml",
            "docs/ci/ghost.md",
        ],
    )
    def test_covers_every_declared_shape(self, tree: Path, shape: str) -> None:
        _write(tree, "docs/ok.md", f"# Ok\n\nSee `{shape}`.\n")
        assert shape in _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_silent_when_the_path_exists(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `src/kiro_crew/real.py`.\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_silent_for_a_path_that_resolves_one_root_down(self, tree: Path) -> None:
        # A skill's own `scripts/reaper.sh` reads as repo-anchored and is not.
        _write(tree, "src/kiro_crew/builtin_skills/demo/scripts/reaper.sh", "#!/bin/sh\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRun `scripts/reaper.sh`.\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_silent_for_a_path_that_is_only_a_longer_path_s_tail(self, tree: Path) -> None:
        # `src/kiro_crew/docs/tips.md` must not also be read as `docs/tips.md`.
        _write(tree, "src/kiro_crew/docs/tips.md", "# Tips\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `src/kiro_crew/docs/tips.md`.\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    @pytest.mark.parametrize(
        "real,truncated",
        [
            ("scripts/vendor_manifest.sha256", "scripts/vendor_manifest.sh"),
            ("src/kiro_crew/types.pyi", "src/kiro_crew/types.py"),
            ("docs/ci/page.mdx", "docs/ci/page.md"),
            ("website/src/a.tsx.snap", "website/src/a.tsx"),
            ("scripts/docs_lint.python-wrapper", "scripts/docs_lint.py"),
        ],
    )
    def test_a_longer_extension_is_not_truncated_to_a_shorter_one(
        self, tree: Path, real: str, truncated: str
    ) -> None:
        # Without a trailing boundary the pattern reports the PREFIX of a real
        # filename, so a correct citation reads as rot.
        _write(tree, real, "x\n")
        _write(tree, "docs/ok.md", f"# Ok\n\nSee `{real}`.\n")
        assert truncated not in _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_a_local_coordinate_is_still_validated(self, tree: Path) -> None:
        # This repo addresses its OWN code as `path::Symbol`, so skipping on the
        # syntax alone would let a rename leave such a citation stale, gate green.
        _write(tree, "docs/ok.md", "# Ok\n\nSee `src/kiro_crew/gone.py::missing_symbol`.\n")
        assert "src/kiro_crew/gone.py" in _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_a_resolvable_local_coordinate_is_silent(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/mcp_tools/workflows.py", "def workflow_run():\n    pass\n")
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\nSee `src/kiro_crew/mcp_tools/workflows.py::workflow_run`.\n",
        )
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_a_line_citation_is_still_seen_after_the_boundary(self, tree: Path) -> None:
        # The trailing boundary admits `:`, so the line check keeps its input.
        _write(tree, "src/kiro_crew/small.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `small.py:1`.\n")
        assert "small.py:1" in _tokens(tree, gate.CHECK_LINE_REF)

    @pytest.mark.parametrize("genre", sorted(gate._FORWARD_LOOKING_DOC_PREFIXES))
    def test_silent_in_a_forward_looking_genre(self, tree: Path, genre: str) -> None:
        # A proposal names files BECAUSE they do not exist yet.
        rel = f"{genre}proposal.md"
        _write(tree, rel, "# Proposal\n\nThis adds `src/kiro_crew/planned.py`.\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_silent_for_a_bare_path_outside_backticks(self, tree: Path) -> None:
        # Backticks are what make a path a citation; prose about a tree is not one.
        _write(tree, "docs/ok.md", "# Ok\n\nThe handler is in src/kiro_crew/ghost.py.\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_silent_inside_a_fenced_block(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n```\ncat src/kiro_crew/ghost.py\n```\n")
        assert not _tokens(tree, gate.CHECK_PATH_EXISTS)


class TestLineRef:
    """The shape itself is the finding, not just the citation that already rotted."""

    def test_reports_a_line_inside_the_file(self, tree: Path) -> None:
        # In range, so the beyond-EOF check stays silent: this is the citation that
        # rots on the next refactor with nothing going red.
        _write(tree, "src/kiro_crew/small.py", "a = 1\nb = 2\nc = 3\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `small.py:2`.\n")
        assert not gate.run(tree).stale_line_cites
        assert "small.py:2" in _tokens(tree, gate.CHECK_LINE_REF)

    def test_reports_a_range_and_a_list(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/small.py", "\n".join(f"x = {i}" for i in range(50)) + "\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `small.py:1-3` and `small.py:4,9`.\n")
        assert _tokens(tree, gate.CHECK_LINE_REF) == {"small.py:1-3", "small.py:4,9"}

    def test_silent_for_a_citation_without_a_line(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/small.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSee `resolve_it` in `small.py`.\n")
        assert not _tokens(tree, gate.CHECK_LINE_REF)

    def test_silent_inside_a_fenced_block(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/small.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\n```\nsee `small.py:2`\n```\n")
        assert not _tokens(tree, gate.CHECK_LINE_REF)


class TestFencedPath:
    """A fenced block is a sample, except for the tokens a reader pastes."""

    def test_reports_a_dead_task_spec_path(self, tree: Path) -> None:
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n```bash\nkirocrew run docs/task-specs/2026/01/gone/spec.md\n```\n",
        )
        assert "docs/task-specs/2026/01/gone/spec.md" in _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_reports_a_dead_kirocrew_run_argument(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n```bash\nkirocrew run specs/gone.md\n```\n")
        assert "specs/gone.md" in _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_silent_when_the_pasted_path_exists(self, tree: Path) -> None:
        _write(tree, "docs/task-specs/2026/01/live/spec.md", "# Spec\n")
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n```bash\nkirocrew run docs/task-specs/2026/01/live/spec.md\n```\n",
        )
        assert not _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_silent_for_a_bare_filename(self, tree: Path) -> None:
        # `TASK.md` is a file the READER creates; only a path with a directory
        # component is a claim about this tree.
        _write(tree, "docs/ok.md", "# Ok\n\n```bash\nkirocrew run TASK.md\n```\n")
        assert not _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_silent_outside_a_fence(self, tree: Path) -> None:
        # Outside a fence the same token belongs to path-exists, so exactly one
        # check owns it and it is never reported twice.
        _write(tree, "docs/ok.md", "# Ok\n\nRun `kirocrew run specs/gone.md`.\n")
        assert not _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_silent_in_a_forward_looking_genre(self, tree: Path) -> None:
        # An RFC's `kirocrew run docs/task-specs/future/spec.md` names the RFC's own
        # planned output, the same judgement path-exists already runs on.
        _write(
            tree,
            "docs/request-for-change/rfc-x.md",
            "# Rfc\n\n```bash\nkirocrew run docs/task-specs/future/spec.md\n```\n",
        )
        assert not _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_silent_in_the_packaged_user_docs(self, tree: Path) -> None:
        # A packaged doc teaches a reader to write their OWN task spec, so the path
        # is a template for their project; "correct the path" is not a fix for it.
        _write(
            tree,
            "src/kiro_crew/docs/task-runner.md",
            "# Runner\n\n```bash\nkirocrew run docs/task-specs/2026/03/my-task/spec.md\n```\n",
        )
        assert not _tokens(tree, gate.CHECK_FENCED_PATH)

    def test_one_pasted_command_is_one_finding(self, tree: Path) -> None:
        # Both patterns match a `kirocrew run docs/task-specs/...` line.
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n```bash\nkirocrew run docs/task-specs/gone/spec.md\n```\n",
        )
        hits = [f for f in gate.run(tree).facts if f.check == gate.CHECK_FENCED_PATH]
        assert len(hits) == 1


class TestTableRowMerge:
    """Two index rows on one physical line: every link resolves, a row vanishes."""

    def test_reports_a_glued_row(self, tree: Path) -> None:
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n| Doc | What |\n|---|---|\n"
            "| [a.md](a.md) | First. || [b.md](b.md) | Second. |\n",
        )
        assert "b.md" in _tokens(tree, gate.CHECK_TABLE_ROW_MERGE)

    def test_silent_for_a_row_that_legitimately_holds_two_links(self, tree: Path) -> None:
        # A stable and a nightly download: two link cells, declared width.
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n| Kind | Stable | Nightly |\n|---|---|---|\n"
            "| deb | [Stable](https://x/a.deb) | [Nightly](https://x/b.deb) |\n",
        )
        assert not _tokens(tree, gate.CHECK_TABLE_ROW_MERGE)

    def test_silent_for_a_wide_row_without_a_second_link(self, tree: Path) -> None:
        # Both signals are required: a stray pipe alone is not a glued index row.
        _write(tree, "docs/ok.md", "# Ok\n\n| A | B |\n|---|---|\n| one | two | three |\n")
        assert not _tokens(tree, gate.CHECK_TABLE_ROW_MERGE)

    def test_silent_when_a_pipe_is_escaped_or_in_code(self, tree: Path) -> None:
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n| Doc | Shape |\n|---|---|\n" "| [a.md](a.md) | `x \\| y` and a \\| b |\n",
        )
        assert not _tokens(tree, gate.CHECK_TABLE_ROW_MERGE)


class TestCouplingCompleteness:
    """The inverse of CODE_COUPLED_DOCS: a consumer nobody recorded."""

    def test_reports_an_unrecorded_consumer(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/docs/ghost-integration.md", "# Ghost\n")
        _write(
            tree,
            "website/src/pages/settings/GhostPanel.tsx",
            "const SETUP_GUIDE = 'https://example.invalid/"
            "src/kiro_crew/docs/ghost-integration.md'\n",
        )
        assert "ghost-integration.md" in _tokens(tree, gate.CHECK_COUPLING_COMPLETENESS)

    def test_silent_when_the_coupling_is_already_recorded(self, tree: Path) -> None:
        recorded = sorted(
            doc for doc in gate.CODE_COUPLED_DOCS if doc.startswith(f"{gate._PACKAGED_DOCS_DIR}/")
        )[0]
        name = Path(recorded).name
        _write(tree, recorded, "# Recorded\n")
        _write(tree, "website/src/pages/settings/Panel.tsx", f"const G = 'x/{name}'\n")
        assert not _tokens(tree, gate.CHECK_COUPLING_COMPLETENESS)

    def test_silent_when_named_only_in_a_comment(self, tree: Path) -> None:
        # A comment is a citation, which check_code_citations already owns.
        _write(tree, "src/kiro_crew/docs/iframe-hosts.md", "# Hosts\n")
        _write(
            tree,
            "website/src/pages/ChatPage.tsx",
            "// See `src/kiro_crew/docs/iframe-hosts.md`.\nexport const x = 1\n",
        )
        assert not _tokens(tree, gate.CHECK_COUPLING_COMPLETENESS)

    def test_silent_when_named_only_in_a_test(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/docs/fixture-doc.md", "# Fixture\n")
        _write(tree, "website/src/test/Panel.test.tsx", "const f = 'fixture-doc.md'\n")
        assert not _tokens(tree, gate.CHECK_COUPLING_COMPLETENESS)

    def test_silent_for_an_ambiguous_filename(self, tree: Path) -> None:
        # Every directory has a README.md, so a match cannot be attributed to the
        # packaged copy: the real hits are a user's project README.
        _write(tree, "src/kiro_crew/docs/README.md", "# Index\n")
        _write(tree, "website/src/utils/fileTokens.ts", "const f = 'README.md'\n")
        assert not _tokens(tree, gate.CHECK_COUPLING_COMPLETENESS)


class TestDeadIdentifier:
    """Report-only by default, because the class is measurably noisy."""

    def test_reports_a_name_absent_from_every_code_tree(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "def live_handler():\n    return 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRouted through `vanished_handler`.\n")
        assert "vanished_handler" in _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_a_name_repeated_in_one_doc_is_one_finding_per_doc(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        body = "Routed through `vanished_handler`, then `vanished_handler` again.\n"
        _write(tree, "docs/ok.md", f"# Ok\n\n{body}\nAnd `vanished_handler`.\n")
        _write(tree, "docs/other.md", f"# Other\n\n{body}")
        findings = gate.run(tree)
        assert sorted((f.path, f.token) for f in findings.advisories) == [
            ("docs/ok.md", "vanished_handler"),
            ("docs/other.md", "vanished_handler"),
        ]

    def test_is_advisory_unless_strict(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRouted through `vanished_handler`.\n")
        lenient = gate.run(tree)
        assert not lenient.facts_for(gate.CHECK_DEAD_IDENTIFIER)
        assert lenient.advisories and lenient.total() == 0
        strict = gate.run(tree, strict_identifiers=True)
        assert strict.facts_for(gate.CHECK_DEAD_IDENTIFIER)
        assert not strict.advisories and strict.total() == 1

    def test_silent_for_a_live_identifier(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "def live_handler_name():\n    return 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRouted through `live_handler_name`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_for_a_name_that_lives_in_another_tree(self, tree: Path) -> None:
        # Restricting the corpus to src/ marks a test's own name dead; every
        # first-party tree is searched so "dead" means dead repo-wide.
        _write(tree, "test/test_thing.py", "def test_all_exports_exact():\n    pass\n")
        _write(tree, "docs/ok.md", "# Ok\n\nPinned by `test_all_exports_exact`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_for_a_frontend_integration_test_file(self, tree: Path) -> None:
        # website/integration/ is the vitest integration suite; a doc citing one
        # of its files by name names a live test, not a renamed symbol.
        _write(
            tree, "website/integration/WidgetButtons.integration.test.tsx", "it('x', () => {})\n"
        )
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\nCovered by `integration/WidgetButtons.integration.test.tsx`.\n",
        )
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_for_a_desktop_shell_symbol(self, tree: Path) -> None:
        # website/electron/ is the desktop shell; a doc naming one of its symbols
        # cites something real, not a renamed symbol.
        _write(tree, "website/electron/auto-update.js", "function checkForUpdates() {}\n")
        _write(tree, "docs/ok.md", "# Ok\n\nIt drives `checkForUpdates`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    @pytest.mark.parametrize("prefix", sorted(gate._IDENT_PLACEHOLDER_PREFIXES))
    def test_silent_for_a_documentation_placeholder(self, tree: Path, prefix: str) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", f"# Ok\n\nName it `{prefix}OwnWidgetThing`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_for_a_short_token(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSet `a_b_c`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_in_a_forward_looking_genre(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(
            tree,
            "docs/request-for-change/rfc-x.md",
            "# Rfc\n\nThis adds `planned_coordinator`.\n",
        )
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_silent_in_a_doc_whose_head_says_status_planned(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\nStatus: planned. No validator yet.\n\nA row carries `receipt_field_ref`.\n",
        )
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_a_planned_doc_still_has_its_paths_checked(self, tree: Path) -> None:
        # The marker answers only "are these names built yet"; a path the doc
        # cites into today's tree is still a claim about it.
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\nStatus: planned\n\nBuilt on `src/kiro_crew/ghost.py`.\n",
        )
        assert "src/kiro_crew/ghost.py" in _tokens(tree, gate.CHECK_PATH_EXISTS)

    @pytest.mark.parametrize(
        "body",
        [
            # A Status line past the head is prose, not the doc's own status.
            "# Ok\n\n" + "Line.\n" * 20 + "Status: planned\n\nUses `vanished_handler`.\n",
            # Only `planned` exempts; the existing `implemented` convention does not.
            "# Ok\n\nStatus: implemented\n\nUses `vanished_handler`.\n",
            # The word inside a sentence is not the marker.
            "# Ok\n\nThe Status: planned value is gone.\n\nUses `vanished_handler`.\n",
        ],
    )
    def test_reports_when_the_planned_marker_is_not_the_docs_own_head(
        self, tree: Path, body: str
    ) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", body)
        assert "vanished_handler" in _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)

    def test_a_spec_defined_name_is_live_on_the_pages_rendered_from_that_spec_only(
        self, tree: Path
    ) -> None:
        doc_prefix, spec_dir = "docs/reference/crew-api/", "docs/request-for-change/assets/crew-api"
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, f"{spec_dir}/components.yaml", "code:\n  enum: [grant_paused_for_now]\n")
        _write(
            tree,
            f"{doc_prefix}owner-grants.md",
            "# Grants\n\nRefused with `grant_paused_for_now` or `vanished_handler`.\n",
        )
        _write(tree, "docs/ok.md", "# Ok\n\nRefused with `grant_paused_for_now`.\n")
        findings = gate.run(tree)
        assert {(f.path, f.token) for f in findings.advisories} == {
            (f"{doc_prefix}owner-grants.md", "vanished_handler"),
            ("docs/ok.md", "grant_paused_for_now"),
        }

    def test_the_spec_rendered_pair_is_where_the_generator_reads_and_writes(self) -> None:
        # A moved spec or output directory would silently turn every planned
        # endpoint's names back into dead-identifier noise.
        script = _REPO_ROOT / "scripts" / "generate_crew_api_reference.py"
        spec = importlib.util.spec_from_file_location("generate_crew_api_reference", script)
        assert spec and spec.loader
        generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generator)
        rendered = (
            f"{generator.OUT_DIR.relative_to(generator._REPO_ROOT).as_posix()}/",
            generator.SPEC_DIR.relative_to(generator._REPO_ROOT).as_posix(),
        )
        assert rendered in gate._IDENT_SPEC_RENDERED_DOCS

    @pytest.mark.parametrize(
        "rel",
        [
            "docs/decisions/2026-01-01-a-name-was-kept.md",
            "docs/decisions/README.md",
            "CHANGELOG.md",
            "docs/system-specs/common/testing-sweep-findings.md",
        ],
    )
    def test_a_history_record_keeps_its_old_names_but_not_its_paths(
        self, tree: Path, rel: str
    ) -> None:
        # A record describes a past state; a rename since cannot be followed there.
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, rel, "# Record\n\nKept `vanished_handler` in `src/kiro_crew/ghost.py`.\n")
        assert rel not in {f.path for f in gate.run(tree).advisories}
        assert "src/kiro_crew/ghost.py" in _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_only_a_decision_entry_needs_no_index_link(self, tree: Path) -> None:
        _write(tree, "docs/decisions/README.md", "# Decisions\n")
        entry = "docs/decisions/2027-01-01-a-pill-is-round.md"
        _write(tree, entry, "# A pill is round\nLast Updated: today\n")
        misnamed = "docs/decisions/2027-010-1-example.md"
        _write(tree, misnamed, "# Example\n")
        _write(tree, "docs/decisions/notes.md", "# Notes\n")
        _write(tree, "docs/request-for-change/README.md", "# RFCs\n")
        _write(tree, "docs/request-for-change/rfc-a-pill.md", "# RFC: A pill\n")
        _write(tree, "docs/request-for-change/notes.md", "# Notes\n")
        findings = gate.run(tree)
        loose = [misnamed, "docs/decisions/notes.md", "docs/request-for-change/notes.md"]
        assert findings.unreachable == loose
        assert findings.changelog_preamble == [f"{entry}:2  Last Updated: today"]

    def test_a_doc_beside_a_history_record_is_still_checked(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/decisions-guide.md", "# Guide\n\nUses `vanished_handler`.\n")
        _write(tree, "docs/CHANGELOG-notes.md", "# Notes\n\nUses `other_vanished_handler`.\n")
        assert {(f.path, f.token) for f in gate.run(tree).advisories} == {
            ("docs/decisions-guide.md", "vanished_handler"),
            ("docs/CHANGELOG-notes.md", "other_vanished_handler"),
        }

    def test_silent_for_an_angle_bracket_placeholder_and_only_that_spelling(
        self, tree: Path
    ) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nSend `123:<ApplicationName>:prod`.\n")
        _write(tree, "docs/bare.md", "# Bare\n\nCalls `ApplicationName` itself.\n")
        _write(tree, "docs/both.md", "# Both\n\nRun `<VanishedHandler> VanishedHandler`.\n")
        assert {(f.path, f.token) for f in gate.run(tree).advisories} == {
            ("docs/bare.md", "ApplicationName"),
            ("docs/both.md", "VanishedHandler"),
        }

    def test_silent_for_a_curated_external_name_and_only_that_name(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(
            tree,
            gate.EXTERNAL_IDENTIFIERS_FILE,
            "# Vendor API\nvendor_only_call  # trailing comment\n\n# vanished_handler\n",
        )
        _write(tree, "docs/ok.md", "# Ok\n\nCalls `vendor_only_call` and `vanished_handler`.\n")
        assert _tokens(tree, gate.CHECK_DEAD_IDENTIFIER) == {"vanished_handler"}

    def test_a_listed_name_the_code_defines_fails_the_run(self, tree: Path) -> None:
        # Left listed, it would hide that name's next rename.
        _write(tree, "src/kiro_crew/real.py", "def vendor_only_call():\n    return 1\n")
        _write(tree, gate.EXTERNAL_IDENTIFIERS_FILE, "vendor_only_call\nother_vendor_call\n")
        findings = gate.run(tree)
        assert [(f.path, f.token) for f in findings.facts_for(gate.CHECK_DEAD_IDENTIFIER)] == [
            (gate.EXTERNAL_IDENTIFIERS_FILE, "vendor_only_call")
        ]
        assert findings.total() == 1

    def test_the_external_list_file_is_not_itself_a_code_tree(self, tree: Path) -> None:
        # The list lives under .github/, which is scanned for code; a .txt there
        # must not turn a commented-out entry into a live name.
        assert Path(gate.EXTERNAL_IDENTIFIERS_FILE).suffix not in gate._IDENT_CODE_SUFFIXES

    @pytest.mark.parametrize(
        "rel",
        ["website/public/sw.js", "website/playwright/flow.spec.ts", "conftest.py"],
    )
    def test_silent_for_a_name_defined_in_a_first_party_file_outside_src(
        self, tree: Path, rel: str
    ) -> None:
        _write(tree, rel, "function fetchAssetWithRetryLater() {}\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRoutes through `fetchAssetWithRetryLater`.\n")
        assert not _tokens(tree, gate.CHECK_DEAD_IDENTIFIER)


class TestAnchorExists:
    """A section link lands on a section, or it reads as working while landing at the top."""

    def test_flags_a_same_page_link_to_a_heading_that_is_not_there(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n## Real\n\nSee [it](#gone).\n")
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {"#gone"}

    def test_flags_a_cross_file_link_whose_heading_changed(self, tree: Path) -> None:
        _write(tree, "docs/other.md", "# Other\n\n## Takes the slot's machinery\n")
        _write(tree, "docs/ok.md", "# Ok\n\n[x](other.md#takes-the-slots-machinery-discord)\n")
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {
            "other.md#takes-the-slots-machinery-discord"
        }

    def test_a_dead_anchor_fails_the_run_until_it_is_baselined(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n[x](#gone)\n")
        findings = gate.run(tree)
        assert findings.total() == 1
        gate.apply_baseline(findings, {(gate.CHECK_ANCHOR_EXISTS, "docs/ok.md", "#gone")})
        assert findings.total() == 0

    def test_a_clean_page_reports_nothing(self, tree: Path) -> None:
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n"
            "### `reconfigure(cfg)` / `apply_limits(cfg, *, max=None)` — live config\n\n"
            "## Notes\n\n## Notes\n\n"
            "Setext heading\n--------------\n\n"
            "## The `_private` store and _emphasis_\n\n"
            '- <a id="a-bullet"></a>**A bullet**\n\n'
            "[a](#reconfigurecfg--apply_limitscfg--maxnone--live-config) [b](#notes) "
            "[c](#notes-1) [d](#setext-heading) [e](#the-_private-store-and-emphasis) "
            "[f](#a-bullet) [g](#Notes) [h](#a%2Dbullet)\n",
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == set()

    @pytest.mark.parametrize(
        ("heading", "slug"),
        [
            # A code span renders verbatim: its `<...>` and `_` are text.
            (
                "Dashboard Delivery (`prompt:dashboard:<slot>`)",
                "dashboard-delivery-promptdashboardslot",
            ),
            ("`GET /api/items?source_id=<id>`", "get-apiitemssource_idid"),
            # An unpaired underscore is text; a pair is emphasis.
            ("Multiplexed _bg runtime", "multiplexed-_bg-runtime"),
            ("The `_private` store and _emphasis_", "the-_private-store-and-emphasis"),
            ("__a _b_ c__", "a-b-c"),
            # An entity renders to its character, which the rule then drops.
            ("A &amp; B", "a--b"),
            # HTML and a link URL render to nothing but their text.
            ("<code>x</code> and [the doc](other.md)", "x-and-the-doc"),
        ],
    )
    def test_slugs_the_heading_as_github_renders_it(self, heading: str, slug: str) -> None:
        assert gate._github_slug(heading) == slug

    def test_numbers_a_repeat_past_a_literal_suffixed_heading(self, tree: Path) -> None:
        # github-slugger skips any slug already handed out, so the second
        # `Notes` is `notes-2`, not a second `notes-1`.
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n## Notes\n\n## Notes-1\n\n## Notes\n\n[a](#notes-1) [b](#notes-2)\n",
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == set()

    def test_a_tag_shown_inside_a_code_span_is_no_anchor(self, tree: Path) -> None:
        _write(
            tree, "docs/ok.md", '# Ok\n\nWrite `<a id="fake"></a>` to anchor it.\n\n[x](#fake)\n'
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {"#fake"}

    def test_a_heading_inside_a_fence_is_no_anchor(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n```md\n## Sample\n```\n\n[x](#sample)\n")
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {"#sample"}

    def test_a_rule_under_a_list_item_is_no_setext_heading(self, tree: Path) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n- item\n---\n\n[x](#item) [y](#--item)\n")
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {"#item", "#--item"}

    def test_leaves_links_it_cannot_judge_alone(self, tree: Path) -> None:
        # External pages, a non-markdown target, a template, and a missing file
        # (the broken-link check's finding, not this one's).
        _write(tree, "docs/notes.txt", "plain\n")
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n[a](https://example.com/x.md#nope) [b](notes.txt#nope) "
            "[c](${base}.md#nope) [d](gone.md#nope)\n",
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == set()

    def test_judges_links_written_outside_docs(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/docs/README.md", "# Packaged\n\n[x](#gone)\n")
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {"#gone"}

    @pytest.mark.parametrize("entry", ["AGENTS.md", "website/AGENTS.md", "CONTRIBUTING.md"])
    def test_judges_a_section_link_in_an_entry_point(self, tree: Path, entry: str) -> None:
        _write(tree, "docs/ok.md", "# Ok\n\n## Real\n")
        prefix = "../" if "/" in entry else ""
        _write(
            tree, entry, f"# Rules\n\n[a]({prefix}docs/ok.md#real) [b]({prefix}docs/ok.md#gone)\n"
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {f"{prefix}docs/ok.md#gone"}

    def test_a_link_from_docs_into_another_tree_is_judged(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/docs/README.md", "# Packaged\n\n## Setup\n")
        _write(
            tree,
            "docs/ok.md",
            "# Ok\n\n[a](../src/kiro_crew/docs/README.md#setup) "
            "[b](../src/kiro_crew/docs/README.md#install)\n",
        )
        assert _tokens(tree, gate.CHECK_ANCHOR_EXISTS) == {
            "../src/kiro_crew/docs/README.md#install"
        }


class TestBaseline:
    """The one part that could silently disable the whole family."""

    def _one_triple(self, tree: Path) -> tuple[str, str, str]:
        _write(tree, "docs/ok.md", "# Ok\n\nSee `src/kiro_crew/ghost.py`.\n")
        facts = gate.run(tree).facts_for(gate.CHECK_PATH_EXISTS)
        assert facts
        return facts[0].key

    def test_a_recorded_triple_passes(self, tree: Path) -> None:
        triple = self._one_triple(tree)
        findings = gate.run(tree)
        stale = gate.apply_baseline(findings, {triple})
        assert not findings.facts_for(gate.CHECK_PATH_EXISTS)
        assert not stale
        assert findings.total() == 0

    def test_an_unrecorded_triple_fails(self, tree: Path) -> None:
        self._one_triple(tree)
        findings = gate.run(tree)
        gate.apply_baseline(findings, set())
        assert findings.facts_for(gate.CHECK_PATH_EXISTS)
        assert findings.total() == 1

    def test_a_triple_that_no_longer_fires_is_reported_not_fatal(self, tree: Path) -> None:
        gone = (gate.CHECK_PATH_EXISTS, "docs/ok.md", "src/kiro_crew/already-fixed.py")
        findings = gate.run(tree)
        stale = gate.apply_baseline(findings, {gone})
        assert stale == [gone]
        assert findings.total() == 0

    def test_the_baseline_filters_advisories_too(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/real.py", "a = 1\n")
        _write(tree, "docs/ok.md", "# Ok\n\nRouted through `vanished_handler`.\n")
        triple = (gate.CHECK_DEAD_IDENTIFIER, "docs/ok.md", "vanished_handler")
        findings = gate.run(tree)
        assert gate.apply_baseline(findings, {triple}) == []
        assert not findings.advisories

    def test_a_baselined_triple_matches_across_a_reflow(self, tree: Path) -> None:
        # The line number is deliberately outside the identity: a citation that
        # merely moved down the page is the same unfixed finding.
        triple = self._one_triple(tree)
        _write(
            tree, "docs/ok.md", "# Ok\n\nExtra prose.\n\nMore.\n\nSee `src/kiro_crew/ghost.py`.\n"
        )
        findings = gate.run(tree)
        gate.apply_baseline(findings, {triple})
        assert not findings.facts_for(gate.CHECK_PATH_EXISTS)

    def test_round_trips_through_the_file(self, tree: Path) -> None:
        triple = self._one_triple(tree)
        path = tree / gate.DEFAULT_BASELINE
        gate._write_baseline(path, {triple})
        assert gate._read_baseline(path) == {triple}

    def test_an_absent_file_is_an_error_not_an_empty_set(self, tmp_path: Path) -> None:
        # Read as empty, one `rm` plus one refresh would accept every current
        # violation forever, so this is the load-bearing half of "shrink-only".
        with pytest.raises(SystemExit) as excinfo:
            gate._read_baseline(tmp_path / "nope.txt")
        assert "missing" in str(excinfo.value)

    def test_a_deleted_baseline_fails_the_gate_rather_than_passing_it(self, tree: Path) -> None:
        self._one_triple(tree)
        with pytest.raises(SystemExit):
            gate.main(["--root", str(tree), "--baseline", str(tree / "gone.txt")])

    def test_refreshing_a_deleted_baseline_is_refused(self, tree: Path) -> None:
        # The exact sequence a reviewer demonstrated: rm, refresh, gate green.
        self._one_triple(tree)
        baseline = tree / "gone.txt"
        with pytest.raises(SystemExit):
            gate.main(["--root", str(tree), "--baseline", str(baseline), "--update-baseline"])
        assert not baseline.exists()

    def test_a_symlinked_baseline_is_refused_on_read(self, tree: Path) -> None:
        sentinel = tree / "sentinel.txt"
        sentinel.write_text("do not touch\n", encoding="utf-8")
        link = tree / "linked-baseline.txt"
        try:
            link.symlink_to(sentinel)
        except (OSError, NotImplementedError):  # pragma: no cover - unprivileged Windows
            pytest.skip("file symlinks unavailable")
        with pytest.raises(SystemExit):
            gate._read_baseline(link)

    @pytest.mark.parametrize("verb", ["--update-baseline", "--accept-new"])
    def test_a_symlinked_baseline_leaves_its_target_byte_identical(
        self, tree: Path, verb: str
    ) -> None:
        # A fork can COMMIT the baseline path as a symlink; the documented refresh
        # then runs on a maintainer's own machine. Both writing verbs must refuse
        # rather than overwrite whatever the link points at.
        self._one_triple(tree)
        sentinel = tree / "sentinel.txt"
        original = "keep me exactly\n"
        sentinel.write_text(original, encoding="utf-8")
        link = tree / "linked-baseline.txt"
        try:
            link.symlink_to(sentinel)
        except (OSError, NotImplementedError):  # pragma: no cover - unprivileged Windows
            pytest.skip("file symlinks unavailable")
        with pytest.raises(SystemExit):
            gate.main(["--root", str(tree), "--baseline", str(link), verb])
        assert sentinel.read_text(encoding="utf-8") == original

    def test_writing_through_a_symlink_is_refused_directly(self, tree: Path) -> None:
        sentinel = tree / "sentinel.txt"
        sentinel.write_text("keep me\n", encoding="utf-8")
        link = tree / "linked-baseline.txt"
        try:
            link.symlink_to(sentinel)
        except (OSError, NotImplementedError):  # pragma: no cover - unprivileged Windows
            pytest.skip("file symlinks unavailable")
        with pytest.raises(SystemExit):
            gate._write_baseline(link, {("line-ref", "docs/a.md", "x.py:1")})
        assert sentinel.read_text(encoding="utf-8") == "keep me\n"

    def test_a_write_leaves_no_temp_file_behind(self, tree: Path) -> None:
        baseline = tree / "baseline.txt"
        gate._write_baseline(baseline, {("line-ref", "docs/a.md", "x.py:1")})
        assert not [p for p in tree.iterdir() if p.name.endswith(".tmp")]

    def test_comments_and_malformed_lines_are_skipped(self, tmp_path: Path) -> None:
        path = tmp_path / "baseline.txt"
        path.write_text(
            "# a comment\n\nline-ref\tdocs/a.md\tx.py:1\nnot-three-fields\n",
            encoding="utf-8",
        )
        assert gate._read_baseline(path) == {("line-ref", "docs/a.md", "x.py:1")}

    def test_update_never_adds_a_triple(self, tree: Path) -> None:
        # The one rule that keeps the gate from being a formality: a refresh must
        # not be able to clear a new finding.
        self._one_triple(tree)
        baseline = tree / "baseline.txt"
        gate._write_baseline(baseline, {("line-ref", "docs/other.md", "x.py:1")})
        assert (
            gate.main(["--root", str(tree), "--baseline", str(baseline), "--update-baseline"]) == 0
        )
        assert gate._read_baseline(baseline) == set()
        assert gate.main(["--root", str(tree), "--baseline", str(baseline)]) == 1

    def test_accept_new_is_the_only_verb_that_adds(self, tree: Path) -> None:
        triple = self._one_triple(tree)
        baseline = tree / "baseline.txt"
        gate._write_baseline(baseline, set())
        assert gate.main(["--root", str(tree), "--baseline", str(baseline)]) == 1
        assert gate.main(["--root", str(tree), "--baseline", str(baseline), "--accept-new"]) == 0
        assert triple in gate._read_baseline(baseline)
        assert gate.main(["--root", str(tree), "--baseline", str(baseline)]) == 0

    def test_accept_new_prints_every_triple_it_records(
        self, tree: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # An exemption nobody sees is an exemption nobody reviewed.
        triple = self._one_triple(tree)
        baseline = tree / "baseline.txt"
        gate._write_baseline(baseline, set())
        gate.main(["--root", str(tree), "--baseline", str(baseline), "--accept-new"])
        out = capsys.readouterr().out
        assert "\t".join(triple) in out
        assert "NEW triple(s)" in out

    def test_accept_new_also_refuses_a_missing_file(self, tree: Path) -> None:
        self._one_triple(tree)
        with pytest.raises(SystemExit):
            gate.main(["--root", str(tree), "--baseline", str(tree / "gone.txt"), "--accept-new"])

    def test_the_two_verbs_cannot_be_combined(self, tree: Path) -> None:
        baseline = tree / "baseline.txt"
        gate._write_baseline(baseline, set())
        assert (
            gate.main(
                [
                    "--root",
                    str(tree),
                    "--baseline",
                    str(baseline),
                    "--update-baseline",
                    "--accept-new",
                ]
            )
            == 2
        )


class TestNoHostSideEffects:
    """The gate reads a tree it is handed and writes only where it is told."""

    def test_a_clean_tree_reports_clean(self, tree: Path) -> None:
        assert gate.run(tree).total() == 0

    def test_a_symlinked_doc_is_never_opened(self, tree: Path) -> None:
        # A symlink in a tree a fork PR controls is an arbitrary read primitive.
        _write(tree, "docs/real-extra.md", "# Extra\n\nSee `src/kiro_crew/ghost.py`.\n")
        _write(tree, "docs/README.md", "# Docs\n\n- [Ok](ok.md)\n- [Extra](real-extra.md)\n")
        try:
            (tree / "docs" / "linked.md").symlink_to(tree / "docs" / "real-extra.md")
        except (OSError, NotImplementedError):  # pragma: no cover - unprivileged Windows
            pytest.skip("file symlinks unavailable")
        reported = {f.path for f in gate.run(tree).facts}
        assert "docs/linked.md" not in reported

    def test_a_doc_reached_through_a_directory_link_is_never_opened(self, tree: Path) -> None:
        # The link KIND is the subject, so this is the Windows counterpart to the
        # case above: a junction needs no privilege and the walk traverses it the
        # same way, so the guard keeps an assertion on the platform where reparse
        # semantics differ most.
        outside = tree / "outside"
        outside.mkdir()
        (outside / "sneaky.md").write_text(
            "# Sneaky\n\nSee `src/kiro_crew/ghost.py`.\n", encoding="utf-8"
        )
        make_dir_link(tree / "docs" / "linked-dir", outside)
        reported = {f.path for f in gate.run(tree).facts}
        assert not any(p.startswith("docs/linked-dir/") for p in reported)

    def test_the_self_test_passes(self, capsys: pytest.CaptureFixture[str]) -> None:
        # The gate's own planted-defect suite, run against throwaway trees. A gate
        # nobody has proven can fail is a gate that silently passes forever.
        assert gate._self_test() == 0
        assert "Self-test passed" in capsys.readouterr().out


class TestEntryPointDocs:
    """The router files every session loads are link-checked too."""

    @pytest.mark.parametrize("name", ["CLAUDE.md", "CODE_OF_CONDUCT.md"])
    def test_the_repository_router_files_are_entry_points(self, name: str) -> None:
        assert name in gate.ENTRY_POINT_DOCS
        assert (_REPO_ROOT / name).is_file()

    def test_every_entry_point_that_exists_is_a_real_file(self) -> None:
        for name in gate.ENTRY_POINT_DOCS:
            path = _REPO_ROOT / name
            assert not path.is_dir(), name


class TestBuiltinAppDocRoot:
    """A builtin app's own markdown is linted, and is not asked to be indexed.

    An app's README, its agent briefs and its SKILL.md files are loaded verbatim
    at runtime, so a rotted path there misroutes the agent. They are covered by
    the same fact checks as the doc trees, and exempt from reachability because an
    app's markdown is curated by ``app.json`` rather than by a documentation index.
    """

    def test_the_tree_is_a_declared_lint_root(self) -> None:
        assert "src/kiro_crew/apps/builtins" in gate.DOC_ROOTS
        assert "src/kiro_crew/apps/builtins/" in gate.UNCURATED_PREFIXES

    def test_reports_a_dead_path_in_an_app_readme(self, tree: Path) -> None:
        _write(
            tree,
            "src/kiro_crew/apps/builtins/demo/README.md",
            "# Demo\n\nBacked by `src/kiro_crew/apps/builtins/demo/ghost.py`.\n",
        )
        assert "src/kiro_crew/apps/builtins/demo/ghost.py" in _tokens(tree, gate.CHECK_PATH_EXISTS)

    def test_reports_a_line_citation_in_an_app_readme(self, tree: Path) -> None:
        _write(
            tree,
            "src/kiro_crew/apps/builtins/demo/README.md",
            "# Demo\n\nSee `loader.py:4612`.\n",
        )
        assert "loader.py:4612" in _tokens(tree, gate.CHECK_LINE_REF)

    def test_reports_a_broken_link_in_an_app_readme(self, tree: Path) -> None:
        _write(
            tree,
            "src/kiro_crew/apps/builtins/demo/README.md",
            "# Demo\n\nSee [the brief](backend/ghost.md).\n",
        )
        findings = gate.run(tree)
        assert any("backend/ghost.md" in item for item in findings.broken_links)

    def test_a_leaf_skill_needs_no_index_of_its_own(self, tree: Path) -> None:
        _write(tree, "src/kiro_crew/apps/builtins/demo/README.md", "# Demo\n\nBody.\n")
        _write(
            tree,
            "src/kiro_crew/apps/builtins/demo/skills/thing/SKILL.md",
            "# Thing\n\nBody.\n",
        )
        findings = gate.run(tree)
        assert not findings.unreachable
        assert not findings.missing_index


class TestReferenceLinks:
    """A reference-style link is checked through its definition, like an inline one."""

    def _broken(self, tree: Path, body: str) -> list[str]:
        _write(tree, "docs/ok.md", "# Ok\n\n" + body)
        return gate.run(tree).broken_links

    def test_the_issue_example_is_reported(self, tree: Path) -> None:
        assert list(gate._iter_links("See [gone][missing].\n\n[missing]: nope.md\n")) == [
            (1, "nope.md")
        ]
        assert self._broken(tree, "See [gone][missing].\n\n[missing]: nope.md\n") == [
            "docs/ok.md:3 -> nope.md"
        ]

    @pytest.mark.parametrize(
        "body",
        [
            "See [gone][].\n\n[gone]: nope.md\n",
            "See [gone][Missing\tRef].\n\n[missing  ref]: nope.md\n",
            "[missing]: nope.md 'A title'\n\nSee [gone][missing].\n",
            "See ![alt][img].\n\n[img]: <nope.png>\n",
        ],
        ids=["collapsed", "case-and-space", "title-and-def-first", "image"],
    )
    def test_each_reference_form_reaches_its_target(self, tree: Path, body: str) -> None:
        assert len(self._broken(tree, body)) == 1

    def test_a_use_after_a_leading_code_span_is_checked(self, tree: Path) -> None:
        assert len(self._broken(tree, "`kirocrew run` see [a][r].\n\n[r]: nope.md\n")) == 1

    def test_the_first_of_two_matching_definitions_wins(self, tree: Path) -> None:
        assert self._broken(tree, "See [a][r].\n\n[r]: ok.md\n[R]: nope.md\n") == []

    @pytest.mark.parametrize(
        "body",
        [
            "See [ok][r].\n\n[r]: ok.md\n",
            "See [site][r].\n\n[r]: https://example.com/nope.md\n",
            "See [gone][undefined].\n\nPlain [brackets] stay text.\n",
            "See `[gone][missing]`.\n\n[missing]: nope.md\n",
            "```md\nSee [gone][missing].\n\n[missing]: nope.md\n```\n",
            "See [gone][missing].\n\n    [missing]: nope.md\n",
            "A note[^1].\n\n[^1]: nope.md is a word here\n",
            "See [gone][].\n\n<!--\n[gone]: nope.md\n-->\n",
            "Some text\n[gone]: nope.md\n\nSee [gone][].\n",
            "See [gone], [x] and [!NOTE].\n\n[gone]: nope.md\n[x]: nope.md\n[!note]: nope.md\n",
            "Text.\n\n    See [gone][r].\n\n[r]: nope.md\n",
            '[t](ok.md "see [r]")\n\n[r]: nope.md\n',
            '[t](ok.md "a (b) [r]")\n\n[r]: nope.md\n',
            '[t](ok.md "title ) [r][]")\n\n[r]: nope.md\n',
            "Hidden <!-- [gone][r] --> here.\n\n<!--\n[gone][r]\n-->\n\n[r]: nope.md\n",
            "Escaped \\[gone][r].\n\n[r]: nope.md\n",
            "Text <!--\n[hidden][r]\n--> after.\n\n[r]: nope.md\n",
            "[Note]: this command needs root.\n\nRun it; see [the note][Note] above.\n",
        ],
        ids=[
            "good-target",
            "external",
            "undefined",
            "code-span",
            "fenced",
            "indented-def",
            "footnote",
            "commented-def",
            "paragraph-continuation-def",
            "shortcut-stays-unchecked",
            "indented-code-use",
            "inline-link-title",
            "paren-in-title",
            "quoted-close-paren-in-title",
            "html-comment-use",
            "escaped-bracket",
            "comment-opened-mid-line",
            "prose-after-label-colon",
        ],
    )
    def test_shapes_that_resolve_or_are_not_links_stay_clean(self, tree: Path, body: str) -> None:
        assert self._broken(tree, body) == []

    def test_a_long_line_of_inline_links_stays_linear(self) -> None:
        line = "[x](ok.md) " * 20000
        assert len(list(gate._iter_links("[r]: ok.md\n\n" + line + "\n"))) == 20000

    def test_inline_links_are_yielded_as_before(self) -> None:
        text = "[a](x.md) ![b](<y z.png>) [c](https://e.com)\n"
        assert list(gate._iter_links(text)) == [(1, "x.md"), (1, "y z.png"), (1, "https://e.com")]

    def test_an_index_linking_by_reference_confers_reachability(self, tree: Path) -> None:
        _write(tree, "docs/README.md", "# Docs\n\n- [Ok][ok]\n\n[ok]: ok.md\n")
        assert gate.run(tree).unreachable == []


class TestShippedBaseline:
    """The committed baseline is the repository's recorded backlog."""

    def test_it_exists_and_parses(self) -> None:
        # The backlog may be empty -- that is the goal -- but the file must stay:
        # _read_baseline raises on a missing one rather than reading it as empty.
        recorded = gate._read_baseline(_REPO_ROOT / gate.DEFAULT_BASELINE)
        known = {
            gate.CHECK_PATH_EXISTS,
            gate.CHECK_LINE_REF,
            gate.CHECK_FENCED_PATH,
            gate.CHECK_TABLE_ROW_MERGE,
            gate.CHECK_COUPLING_COMPLETENESS,
            gate.CHECK_DEAD_IDENTIFIER,
            gate.CHECK_ANCHOR_EXISTS,
        }
        assert {check for check, _path, _token in recorded} <= known

    def test_it_records_no_path_this_checkout_lacks_a_doc_for(self) -> None:
        # A triple naming a doc that is gone is prunable, not fatal -- but the
        # paths must be repo-relative POSIX, or nothing can match them.
        for _check, path, _token in gate._read_baseline(_REPO_ROOT / gate.DEFAULT_BASELINE):
            assert not path.startswith("/"), path
            assert "\\" not in path, path
