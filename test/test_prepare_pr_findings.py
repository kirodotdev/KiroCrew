"""Regression tests for the `pr_findings.py` credential redactor.

`pr_findings.py` prints UNTRUSTED CI-log and review-comment text, so it redacts
credentials first. It carries its OWN stdlib-only copy of the patterns because
the script is documented as portable and cannot import `kiro_crew.security`.
That copy required THREE `.`-separated segments, so the two-segment dashboard
link token (`base64url(payload).base64url(hmac_sig)`) never matched it.

Every case below uses the token in BARE PROSE, not as `token=<value>`. The
labelled form was already covered by `_KV_RE`, so a `?token=` case would pass
before the fix and prove nothing.
"""

from __future__ import annotations

import inspect
import json
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from skill_script_helpers import is_rollup_graphql_read, load_skill_script, rollup_graphql_response

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "pr_findings.py"
)

# Same token shape the backend tests pin (`test_security.py`), so all three
# copies of the pattern are locked to one generator.
_LINK_PAYLOAD = (
    "eyJzdWIiOiJsb2NhbC1hcHAiLCJleHAiOjE3ODU0MTc2MDYsInNlc3Npb25fZXhwIjoxNzg1NDg5MzA2"
    "LCJpYXQiOjE3ODU0MTczMDYsIm5vbmNlIjoiOTM5YzE3MGQ5ZjBiNmEyMiIsImdlbiI6MH0"
)
_SIG = "gVhM4aKLA8dyFH-oZlQx6SpYSNPkXA07kpDhWd6UhZI"  # 43 chars, base64url


def _load_script() -> ModuleType:
    return load_skill_script("prepare_pr_findings", SCRIPT)


class TestCredentialRedaction:
    def test_redacts_bare_two_segment_link_token(self) -> None:
        """A link token in prose must be replaced whole, payload included."""
        module = _load_script()
        token = f"{_LINK_PAYLOAD}.{_SIG}"

        result = module.redact(f"open the dashboard with {token} before it expires")

        assert token not in result
        assert "eyJzdWIi" not in result, "the payload carries sub/exp/nonce claims"
        assert _SIG not in result

    def test_redacts_freshly_minted_link_token(self) -> None:
        """Tie the pattern to the real generator, not to a pasted sample.

        A hard-coded token cannot notice that `generate_token` changed shape.
        This mints one and fails if the copied pattern stops covering it.
        """
        module = _load_script()
        from kiro_crew.dashboard.token_auth import generate_token

        token = generate_token("local-app", 300, register_nonce=False)

        result = module.redact(f"link: {token}")

        assert token not in result
        assert token.split(".")[0] not in result

    def test_redacts_three_segment_jwt_whole(self) -> None:
        """A signed JWT must not be left with a dangling signature."""
        module = _load_script()
        jwt = (
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
            ".eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIn0"
            ".dQw4w9WgXcQdQw4w9WgXcQdQw4w9WgXcQdQw4w9WgXc"
        )

        result = module.redact(f"leaked in the log: {jwt}")

        assert jwt not in result
        for segment in jwt.split("."):
            assert segment not in result

    def test_keeps_signature_of_a_jws_matching_the_link_token_shape(self) -> None:
        """The one case where alternative ORDER is load-bearing.

        A conventional JWS header is 33 chars past `eyJ`, far below the
        link-token alternative's first-segment floor, so it cannot match a real
        JWS at all and the test above passes in either order. Order matters only
        when the header clears that floor AND the payload is exactly 43 chars,
        because the right boundary is satisfied by a `.`, so running the
        link-token alternative first leaves `.signature` in the printed log.
        """
        module = _load_script()
        sig = "C" * 43
        crafted = f"eyJ{'A' * 100}.{'B' * 43}.{sig}"

        result = module.redact(f"log: {crafted}")

        assert sig not in result
        assert crafted not in result

    def test_eyj_identifiers_not_redacted(self) -> None:
        """Ordinary code containing `eyJ` must survive verbatim.

        A left boundary alone cannot help at offset 0, so the corpus includes
        statement-initial identifiers as well as attribute access.
        """
        module = _load_script()
        for text in (
            "eyJsonSerializer.deserializeFromStringValue(x)",
            "eyJsonSerializerConfigurationFactoryBuilder.deserializeFromStringValue(x)",
            "obj.eyJsonReader.readValueFromInputStream(x)",
            "keyJson.get(raw)",
            "surveyJson.title",
            "eyJargonized.intercontinentalization",
        ):
            assert module.redact(text) == text, text


# ---------------------------------------------------------------------------
# Stable span_hash per reviewer finding + marker-regex parity.
# ---------------------------------------------------------------------------

STATUS_SCRIPT = SCRIPT.with_name("pr_status.py")
REVIEW_CONTRACT_SCRIPT = SCRIPT.with_name("_review_contract.py")
# pr_status.py imports this sibling too, so a bundle missing it is a bundle that
# cannot start. The whole kirocrew-prepare-pr/ directory is the supported copy unit.
GREEN_AGE_SCRIPT = SCRIPT.with_name("green_age.py")
# The owner modules pr_status.py loads the same way.
STATUS_OWNERS = tuple(
    SCRIPT.with_name(n)
    for n in (
        "pr_status_issue_links.py",
        "pr_status_verdict.py",
        # The owners _review_contract.py loads.
        "_review_fences.py",
        "_review_pushes.py",
        "_review_rounds.py",
        # The argv guard both entry scripts' runners use.
        "_tool_argv.py",
        # The timed runner of pr_status.py's gate calls and _review_pushes.py's gh calls.
        "_bounded_run.py",
    )
)

_HEAD = "f" * 40
_OLD = "a" * 40


def _load_status() -> ModuleType:
    return load_skill_script("prepare_pr_status_parity", STATUS_SCRIPT)


@pytest.mark.parametrize("entry_script", (SCRIPT, STATUS_SCRIPT), ids=("pr_findings", "pr_status"))
def test_entrypoint_runs_from_an_arbitrary_cwd_without_pythonpath(
    entry_script: Path, tmp_path: Path
) -> None:
    """The installed skill bundle resolves its sibling without cwd or PYTHONPATH help."""
    scripts_dir = tmp_path / "installed-skill" / "scripts"
    scripts_dir.mkdir(parents=True)
    for source in (SCRIPT, STATUS_SCRIPT, REVIEW_CONTRACT_SCRIPT, GREEN_AGE_SCRIPT, *STATUS_OWNERS):
        shutil.copy2(source, scripts_dir / source.name)

    target_repo = tmp_path / "target-repo"
    target_repo.mkdir()
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    environ = os.environ.copy()
    environ.pop("PYTHONPATH", None)
    environ["PATH"] = str(empty_path)
    environ.pop("PYTHONDONTWRITEBYTECODE", None)
    environ.pop("PYTHONPYCACHEPREFIX", None)

    proc = subprocess.run(
        [sys.executable, str(scripts_dir / entry_script.name), "42"],
        cwd=target_repo,
        env=environ,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "ERROR: gh not found or not authenticated. Run: gh auth login" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert not list(scripts_dir.rglob("*.pyc"))


@pytest.mark.parametrize("entry_script", (SCRIPT, STATUS_SCRIPT), ids=("pr_findings", "pr_status"))
def test_entrypoint_ignores_stale_review_contract_bytecode(
    entry_script: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing bytecode beside the installed skill must not override source."""
    scripts_dir = tmp_path / "installed-skill" / "scripts"
    scripts_dir.mkdir(parents=True)
    for source in (SCRIPT, STATUS_SCRIPT, GREEN_AGE_SCRIPT, *STATUS_OWNERS):
        shutil.copy2(source, scripts_dir / source.name)
    contract_path = scripts_dir / "_review_contract.py"
    contract_path.write_text(
        'raise RuntimeError("stale review-contract bytecode was imported")\n',
        encoding="utf-8",
    )
    # The stale pyc has to sit where the CHILD will look: ``__pycache__`` beside
    # the script, since the child runs with ``PYTHONPYCACHEPREFIX`` removed. The
    # suite's rootdir conftest sets ``sys.pycache_prefix`` in THIS process, and
    # a bare ``py_compile.compile`` honours it -- so without clearing it the plant
    # landed in a per-user cache tree the child never reads (a host write, and a
    # test that could not fail on the defect it guards).
    monkeypatch.setattr(sys, "pycache_prefix", None)
    stale_pyc = Path(
        py_compile.compile(
            str(contract_path),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    )
    assert stale_pyc.parent == scripts_dir / "__pycache__", stale_pyc
    assert stale_pyc.is_file()
    shutil.copy2(REVIEW_CONTRACT_SCRIPT, contract_path)

    target_repo = tmp_path / "target-repo"
    target_repo.mkdir()
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    environ = os.environ.copy()
    environ.pop("PYTHONPATH", None)
    environ["PATH"] = str(empty_path)
    environ.pop("PYTHONDONTWRITEBYTECODE", None)
    environ.pop("PYTHONPYCACHEPREFIX", None)

    proc = subprocess.run(
        [sys.executable, str(scripts_dir / entry_script.name), "42"],
        cwd=target_repo,
        env=environ,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "stale review-contract bytecode was imported" not in proc.stderr
    assert "ERROR: gh not found or not authenticated. Run: gh auth login" in proc.stderr
    assert "Traceback" not in proc.stderr


class TestReviewContractExports:
    """Both entrypoints expose one sibling-owned review contract."""

    def test_shared_constants_and_pure_helpers_are_compatibility_exports(self) -> None:
        findings = _load_script()
        status = _load_status()
        exports = (
            "REVIEWED_STAMP_RE",
            "BLOCK_MERGE_RE",
            "DEFAULT_MARKER_AUTHORS",
            "DEFAULT_MARKER_BINDINGS",
            "_COMMENT_KEY_RE",
            "FINDING_RE",
            "DISPOSITION_PREFIX",
            "DISPOSITION_MARKER_RE",
            "SPAN_CLAIM_RE",
            "DISPOSITION_BULLET_RE",
            "span_hash",
            "sha_matches",
            "comment_key",
            "extract_findings",
            "parse_disposition_record",
            "disposition_violations",
        )
        for entrypoint in (findings, status):
            assert Path(entrypoint._review_contract.__file__).resolve() == (
                REVIEW_CONTRACT_SCRIPT.resolve()
            )
            for name in exports:
                assert getattr(entrypoint, name) is getattr(entrypoint._review_contract, name), name

        for helper in (
            "span_hash",
            "comment_key",
            "extract_findings",
            "parse_disposition_record",
            "disposition_violations",
        ):
            for entrypoint in (findings, status):
                source_file = inspect.getsourcefile(getattr(entrypoint, helper))
                assert source_file is not None
                assert Path(source_file).resolve() == REVIEW_CONTRACT_SCRIPT.resolve(), helper

    def test_io_helpers_keep_the_entrypoint_signatures_and_delegate(self) -> None:
        findings = _load_script()
        status = _load_status()
        signatures = {
            "fetch_disposition_comments": ("repo", "number"),
            "author_write_verdict": ("repo", "login"),
            "author_is_repo_writer": ("repo", "login"),
            "writer_disposition_records": ("repo", "comments"),
        }
        for helper, parameters in signatures.items():
            for entrypoint in (findings, status):
                exported = getattr(entrypoint, helper)
                assert tuple(inspect.signature(exported).parameters) == parameters, helper
                assert "_review_contract.{}(".format(helper) in inspect.getsource(exported), helper

    def test_terminal_control_patterns_remain_in_sync(self) -> None:
        findings = _load_script()
        status = _load_status()
        assert findings._CTRL_RE.pattern == status._CTRL_RE.pattern

    def test_c1_controls_are_stripped(self) -> None:
        """U+009B is the single-byte CSI (equivalent to ESC-[): a bot finding
        carrying C1 controls must not reach the terminal through sanitize()."""
        module = _load_script()
        laced = "safe\x9b31mred\x9d]0;title\x07also\x85line"
        cleaned = module.sanitize(laced)
        assert "\x9b" not in cleaned
        assert "\x9d" not in cleaned
        assert "\x85" not in cleaned
        assert "safe" in cleaned and "also" in cleaned

    def test_emitting_workflows_still_carry_the_marker_grammar(self) -> None:
        """Pin the EMITTERS to the shared consumer: a workflow prompt tweak
        that drops or renames a
        stamp would silently orphan the parsers -- the freshness gate would see
        no stamps and stop gating. This drift is exactly what the marker-
        grammar spec (docs/request-for-change/rfc-prepare-pr-portability.md §5.9) exists to stop."""
        workflows = {
            ".github/workflows/codex-review.yml": (
                "[GPT-REVIEWED]",
                "[BLOCK-MERGE]",
                "<!-- codex-ai-review -->",
            ),
            ".github/workflows/claude-review.yml": (
                "[OPUS-REVIEWED]",
                "[BLOCK-MERGE]",
                "<!-- claude-ai-review -->",
            ),
            ".github/workflows/design-review.yml": (
                "[DESIGN-REVIEWED]",
                "<!-- design-review -->",
            ),
            ".github/workflows/ux-review.yml": (
                "[UX-REVIEWED]",
                "<!-- ux-review -->",
            ),
        }
        for rel, markers in workflows.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            for marker in markers:
                assert marker in text, (
                    f"{rel} no longer emits {marker}; update _review_contract.py "
                    "and §5.9 of "
                    "docs/request-for-change/rfc-prepare-pr-portability.md together"
                )


class TestSpanHash:
    def test_deterministic_and_line_number_independent(self) -> None:
        """The same finding after a rebase must keep its identity, or
        recurrence detection resets on every push. The hash takes no line
        number and reads no file, so it is stable by construction."""
        module = _load_script()
        a = module.span_hash("src/mod.py", "gpt/BLOCKING")
        b = module.span_hash("src/mod.py", "gpt/BLOCKING")
        assert a == b
        assert len(a) == 12

    def test_different_rule_class_separates_findings_in_one_path(self) -> None:
        module = _load_script()
        assert module.span_hash("a.py", "gpt/BLOCKING") != module.span_hash("a.py", "opus/BLOCKING")

    def test_no_file_is_ever_opened_for_untrusted_paths(self) -> None:
        """Finding paths come from UNTRUSTED bot-comment text. Reading any
        file a comment names -- even inside the working tree, which can be a
        dotfiles checkout holding credentials -- is a file read of
        LLM-influenced input that this standalone script cannot route through
        the repo's sensitive-path gate. Ratchet: the module must contain no
        open() call at all outside the redaction-safe stdlib imports."""
        for path in (SCRIPT, REVIEW_CONTRACT_SCRIPT):
            source = path.read_text(encoding="utf-8")
            assert "open(" not in source.replace("subprocess.run", ""), (
                f"{path.name} must never open() a file: finding paths are "
                "untrusted comment text and cannot be routed through hooks.py"
            )


class TestExtractFindings:
    def test_scoped_to_current_head_and_bound_lane_comments(self) -> None:
        module = _load_script()
        bindings = dict(_load_script().DEFAULT_MARKER_BINDINGS)
        comments = [
            # Stale comment: findings for a diff that does not exist.
            {
                "user": {"type": "Bot"},
                "body": (
                    "<!-- codex-ai-review -->\n"
                    f"BLOCKING -- src/old.py:5 -- gone\n[GPT-REVIEWED] {_OLD}"
                ),
            },
            # Fresh comment: one blocking + one advisory.
            {
                "user": {"type": "Bot"},
                "body": (
                    "<!-- codex-ai-review -->\n"
                    "BLOCKING -- src/x.py:10 -- broken guard\n"
                    "BLOCKING -- src/y.py:20 -- could be tighter -> Fix: tighten\n"
                    "FINDING -- src/w.py:30 -- the retired soft tier is not an item\n"
                    f"[GPT-REVIEWED] {_HEAD}\n[BLOCK-MERGE] {_HEAD}"
                ),
            },
            # Un-keyed comment: no bound lane, contributes nothing.
            {
                "user": {"type": "Bot"},
                "body": f"BLOCKING -- src/z.py:1 -- fake\n[GPT-REVIEWED] {_HEAD}",
            },
        ]

        found = list(module.extract_findings(comments, _HEAD, bindings))

        assert [(f["kind"], f["path"], f["line"]) for f in found] == [
            ("BLOCKING", "src/x.py", 10),
            ("BLOCKING", "src/y.py", 20),
        ]
        assert all(f["reviewer"] == "gpt" for f in found)
        assert all(f["block_merge"] for f in found)
        assert all(len(f["span"]) == 12 for f in found)

    def test_elided_current_head_stamp_still_yields_findings(self) -> None:
        """An elided stamp of THIS head stays fresh and blocking here.

        ``sha_matches`` tolerates the emitter transcription artifact
        (a stamp that keeps the head's start and tail but drops its middle).
        ``pr_status.py``'s marker gate reports such a reviewer as fresh, so
        extraction must agree: a strict prefix match here would empty the
        disposition lane maps and fail the exit-20 gate open on that head.
        """
        module = _load_script()
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)
        head = "0123456789abcdef0123456789abcdef01234567"
        elided = head[:12] + head[-8:]
        assert not head.startswith(elided), "fixture must defeat a strict prefix match"
        assert module.sha_matches(elided, head)

        comments = [
            {
                "user": {"type": "Bot"},
                "body": (
                    "<!-- codex-ai-review -->\n"
                    "BLOCKING -- src/x.py:10 -- broken guard\n"
                    f"[GPT-REVIEWED] {elided}\n[BLOCK-MERGE] {elided}"
                ),
            },
        ]

        found = list(module.extract_findings(comments, head, bindings))

        assert [(f["kind"], f["path"], f["line"]) for f in found] == [
            ("BLOCKING", "src/x.py", 10),
        ]
        assert all(f["block_merge"] for f in found)


class TestFindingLineFormats:
    def test_bold_opus_format_is_parsed(self) -> None:
        """Opus emits `**BLOCKING — file:line — title**` with detail on
        following lines; omitting it from the listing hides real blockers."""
        module = _load_script()
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)
        comments = [
            {
                "user": {"type": "Bot"},
                "body": (
                    "<!-- claude-ai-review -->\n"
                    "**BLOCKING \u2014 src/a.py:12 \u2014 guard removed**\n"
                    "detail line\n"
                    f"[OPUS-REVIEWED] {_HEAD}\n[BLOCK-MERGE] {_HEAD}"
                ),
            },
        ]

        found = list(module.extract_findings(comments, _HEAD, bindings))

        assert [(f["kind"], f["path"], f["line"]) for f in found] == [("BLOCKING", "src/a.py", 12)]

    def test_plain_gpt_format_still_parses(self) -> None:
        module = _load_script()
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)
        comments = [
            {
                "user": {"type": "Bot"},
                "body": (
                    "<!-- codex-ai-review -->\n"
                    f"BLOCKING -- src/b.py:3 -- tighten -> Fix: x\n[GPT-REVIEWED] {_HEAD}"
                ),
            },
        ]
        found = list(module.extract_findings(comments, _HEAD, bindings))
        assert [(f["kind"], f["path"], f["line"]) for f in found] == [("BLOCKING", "src/b.py", 3)]


class TestRollupHelperParity:
    """Rollup handling remains entrypoint-local and parity-pinned.

    Drift would make the two reports describe the same degraded token state in
    different words, or degrade under different conditions.
    """

    def test_rollup_fetch_helpers_are_byte_identical(self) -> None:
        findings = _load_script()
        status = _load_status()
        assert findings.ROLLUP_UNAVAILABLE_NOTICE == status.ROLLUP_UNAVAILABLE_NOTICE
        assert findings.ROLLUP_HEAD_MOVED_NOTICE == status.ROLLUP_HEAD_MOVED_NOTICE
        # The whole read path, not only its entry point: the selection decides
        # which fields a row carries, the flattener decides the row shape, and
        # the page cap decides when a board reads UNKNOWN.
        assert findings.ROLLUP_QUERY == status.ROLLUP_QUERY
        assert findings._MAX_ROLLUP_PAGES == status._MAX_ROLLUP_PAGES
        assert inspect.getsource(findings.flatten_rollup_row) == inspect.getsource(
            status.flatten_rollup_row
        )
        assert inspect.getsource(findings.fetch_check_rollup) == inspect.getsource(
            status.fetch_check_rollup
        )

    def test_the_findings_collector_lists_every_failing_row_it_fetched(self, capsys) -> None:
        """Pins the one asymmetry between the two readers. `pr_status.py`
        collapses displaced rows before counting; this collector does not, so a
        round the concurrency group cancelled still lists its CANCELLED rows
        beside the live run's. That direction only ever OVER-reports (a log
        fetch for a dead attempt), never hides a live failure, which is why it
        is pinned rather than changed."""
        module = _load_script()
        displaced = {
            "name": "Backend Tests",
            "status": "COMPLETED",
            "conclusion": "CANCELLED",
            "workflowRunId": 100,
            "workflowRunEvent": "pull_request",
            "workflowDefinitionId": 7,
            "workflowRunConclusion": "CANCELLED",
            "detailsUrl": "https://github.com/example/repo/actions/runs/100/job/1",
        }
        live = dict(
            displaced, conclusion="FAILURE", workflowRunId=200, workflowRunConclusion="FAILURE"
        )
        live["detailsUrl"] = "https://github.com/example/repo/actions/runs/200/job/2"
        _run_findings(module, [], checks=[displaced, live])
        module.failing_jobs = lambda _run_id: []

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert out.count("--- Backend Tests") == 2
        assert "actions/runs/100/job/1" in out and "actions/runs/200/job/2" in out


class TestDegradedRollup:
    """gh resolves a --json field set atomically, so a Checks-blind token (any
    fine-grained PAT) fails EVERY request naming statusCheckRollup. The
    findings collector must keep working on the core fields it was authorised
    to read and say why its CI section is empty."""

    def test_rollup_fetch_failure_completes_with_a_visible_notice(self, capsys) -> None:
        module = _load_script()
        payload = json.dumps(
            {
                "number": 42,
                "url": "https://github.com/example/repo/pull/42",
                "headRefOid": _HEAD,
            }
        )

        def fake_run(args: list[str]) -> tuple[int, str, str]:
            if args[:3] == ["gh", "auth", "status"]:
                return 0, "", ""
            if args[:3] == ["gh", "pr", "view"]:
                fields = args[args.index("--json") + 1] if "--json" in args else ""
                assert "statusCheckRollup" not in fields, "the core read must not name the rollup"
                return 0, payload, ""
            if is_rollup_graphql_read(args):
                return 1, "", "Resource not accessible by personal access token"
            raise AssertionError("unexpected command: {}".format(args))

        module.run = fake_run
        module.iter_unresolved_threads = lambda *_a: iter(())
        module.fetch_bot_comments = lambda *_a: []

        code = module.main(["pr_findings.py", "42"])
        captured = capsys.readouterr()

        assert code == 0
        assert "NOTICE: " + module.ROLLUP_UNAVAILABLE_NOTICE in captured.out
        assert "could not read PR" not in captured.err

    def test_head_moved_between_reads_discards_the_rollup(self, capsys) -> None:
        """A push landing between the core read and the rollup read must not
        pair the old head's identity with the new head's failing checks: the
        rollup is discarded with its own notice and no check is drilled into."""
        module = _load_script()
        payload = json.dumps(
            {
                "number": 42,
                "url": "https://github.com/example/repo/pull/42",
                "headRefOid": _OLD,
            }
        )
        moved_rollup = rollup_graphql_response(
            [
                {
                    "name": "CI",
                    "status": "COMPLETED",
                    "conclusion": "FAILURE",
                    "detailsUrl": "https://github.com/example/repo/actions/runs/1",
                }
            ],
            _HEAD,
        )

        def fake_run(args: list[str]) -> tuple[int, str, str]:
            if args[:3] == ["gh", "auth", "status"]:
                return 0, "", ""
            if args[:3] == ["gh", "pr", "view"]:
                return 0, payload, ""
            if is_rollup_graphql_read(args):
                return 0, moved_rollup, ""
            raise AssertionError("unexpected command: {}".format(args))

        module.run = fake_run
        module.iter_unresolved_threads = lambda *_a: iter(())
        module.fetch_bot_comments = lambda *_a: []

        code = module.main(["pr_findings.py", "42"])
        captured = capsys.readouterr()

        assert code == 0
        assert "NOTICE: " + module.ROLLUP_HEAD_MOVED_NOTICE in captured.out
        # The stale-paired failing check must not be drilled into.
        assert "--- CI" not in captured.out


# ---------------------------------------------------------------------------
# The one-lane / one-rationale-per-finding disposition rule is
# mechanical, not prose. A writer's disposition record claims the finding it
# rules on by span= identity; the shared contract reports it here (non-gating)
# and pr_status.py gates on the same computation.
# ---------------------------------------------------------------------------


def _disposition_comment(author: str, body: str, comment_id: int = 1) -> dict:
    return {"id": comment_id, "user": {"login": author, "type": "User"}, "body": body}


class TestDispositionRecordParsing:
    def test_valid_marker_parses_target_head_and_ordered_unique_spans(self) -> None:
        """target= is case-normalized and span claims keep first-seen order
        with duplicates dropped, so re-quoting a span in the rationale is one
        claim, not a false multi-span violation."""
        module = _load_script()
        span_a = module.span_hash("a.py", "gpt/BLOCKING")
        span_b = module.span_hash("b.py", "gpt/BLOCKING")
        body = (
            f"<!-- ai-review-disposition target=GPT head={_HEAD} -->\n"
            f"- **fixed** span={span_a}\n> reason\nspan={span_b} and again span={span_a}"
        )

        record = module.parse_disposition_record(_disposition_comment("alice", body, 7))

        assert record == {
            "author": "alice",
            "comment_id": 7,
            "target": "gpt",
            "head": _HEAD,
            "spans": [span_a, span_b],
            "bullets": 1,
            "malformed": False,
        }

    def test_quoted_evidence_lines_are_not_claims(self) -> None:
        """Quoting the pr_findings.py listing as a ruling's evidence is
        natural; span ids and title bullets inside ``> `` quoted lines must
        not read as claims, or every well-evidenced record becomes a false
        multi-span or multi-bullet violation."""
        module = _load_script()
        span_a = module.span_hash("a.py", "gpt/BLOCKING")
        span_b = module.span_hash("b.py", "gpt/BLOCKING")
        span_c = module.span_hash("c.py", "gpt/BLOCKING")
        body = (
            f"<!-- ai-review-disposition target=gpt head={_HEAD} -->\n"
            f"- **rebutted** span={span_a}\n"
            f"> the listing said: span={span_b} [BLOCKING] b.py:1\n"
            f"> - **fixed** a prior record's bullet, quoted\n"
            f"  > indented quote: span={span_c}"
        )

        record = module.parse_disposition_record(_disposition_comment("alice", body))

        assert record is not None
        assert record["spans"] == [span_a]
        assert record["bullets"] == 1

    def test_prefix_with_unparseable_marker_is_malformed_not_invisible(self) -> None:
        """codex-review.yml's ledger selects records by the byte prefix alone,
        so a comment whose marker does not parse still has downgrade power and
        must stay visible to the check rather than silently escaping it."""
        module = _load_script()
        body = "<!-- ai-review-disposition targets=gpt,design -->\nblanket ruling"

        record = module.parse_disposition_record(_disposition_comment("alice", body))

        assert record is not None
        assert record["malformed"] is True

    def test_non_disposition_comment_is_not_a_record(self) -> None:
        module = _load_script()
        assert module.parse_disposition_record(_disposition_comment("a", "plain text")) is None

    def test_leading_whitespace_is_not_a_record(self) -> None:
        """Selection is byte-prefix parity with the ledger's jq startswith():
        a comment the ledger would not consume must not be gated either."""
        module = _load_script()
        body = f" <!-- ai-review-disposition target=gpt head={_HEAD} -->"
        assert module.parse_disposition_record(_disposition_comment("a", body)) is None


class TestWriterDispositionRecords:
    def test_non_writers_are_dropped_and_permission_lookups_are_cached(self) -> None:
        module = _load_script()
        body = f"<!-- ai-review-disposition target=gpt head={_HEAD} -->"
        lookups: list[str] = []

        def fake_run(args: list[str]) -> tuple[int, str, str]:
            assert args[:2] == ["gh", "api"] and "/collaborators/" in args[2]
            login = args[2].split("/")[4]
            lookups.append(login)
            perm = {"alice": "write", "mallory": "read"}.get(login, "none")
            return 0, json.dumps({"permission": perm}), ""

        module.run = fake_run
        comments = [
            _disposition_comment("alice", body, 1),
            _disposition_comment("mallory", body, 2),
            _disposition_comment("alice", body, 3),
        ]

        records = module.writer_disposition_records("o/r", comments)

        assert [r["comment_id"] for r in records] == [1, 3]
        assert sorted(lookups) == ["alice", "mallory"], "one lookup per login, cached"

    def test_a_definitive_denial_drops_the_record_not_the_gate(self) -> None:
        """Fail-soft for a DEFINITIVE non-writer: a drive-by commenter can never
        hold the PR hostage with a crafted marker. HTTP 404 means "not a
        collaborator", which is an answer, not an outage."""
        module = _load_script()
        module.run = lambda _args: (1, "", "gh: Not Found (HTTP 404)")
        body = f"<!-- ai-review-disposition target=gpt head={_HEAD} -->"

        records = module.writer_disposition_records("o/r", [_disposition_comment("a", body)])

        assert records == []

    def test_an_indeterminate_permission_unestablishes_the_record_set(self) -> None:
        """But a TRANSIENT failure is not a denial. The record set is reported
        unestablished (None), because the adjudication ledger makes the identical
        lookup at review time and can have admitted this record when its own
        lookup succeeded -- dropping it here would leave the record's downgrade
        power intact while the required status published a clean verdict. Found by
        GPT review on the PR that made this rule a merge gate."""
        module = _load_script()
        module.run = lambda _args: (1, "", "gh: Server Error (HTTP 500)")
        body = f"<!-- ai-review-disposition target=gpt head={_HEAD} -->"

        records = module.writer_disposition_records("o/r", [_disposition_comment("a", body)])

        assert records is None

    def test_every_distinct_author_is_permission_checked(self) -> None:
        """No author cap: the adjudication ledger's own author loop is
        uncapped, so a flood of non-writer comments must not be able to push
        a real writer's record past a cap this check has but the ledger does
        not -- the two consumers must degrade together."""
        module = _load_script()
        body = f"<!-- ai-review-disposition target=gpt head={_HEAD} -->"
        lookups: list[str] = []

        def fake_run(args: list[str]) -> tuple[int, str, str]:
            login = args[2].split("/")[4]
            lookups.append(login)
            perm = "write" if login == "writer26" else "read"
            return 0, json.dumps({"permission": perm}), ""

        module.run = fake_run
        comments = [_disposition_comment("flood{:02d}".format(i), body, i) for i in range(25)] + [
            _disposition_comment("writer26", body, 26)
        ]

        records = module.writer_disposition_records("o/r", comments)

        assert [r["comment_id"] for r in records] == [26]
        assert len(lookups) == 26

    def test_unreadable_comment_list_propagates_none(self) -> None:
        module = _load_script()
        assert module.writer_disposition_records("o/r", None) is None


class TestDispositionViolations:
    """The computation reads the trusted bot comments directly: a record is
    validated against the findings stamped for the head its ``head=`` says it
    judged (in the ordinary fix-then-push round that is the PRIOR head) and
    against the current head's -- a record is immutable and keeps its
    adjudication-ledger downgrade power on every later head, so "an older
    head" is not an exemption."""

    def _bindings(self, module: ModuleType) -> dict:
        return dict(module.DEFAULT_MARKER_BINDINGS)

    def _record(self, target: str, spans: list[str], head: str = _HEAD, **overrides) -> dict:
        record = {
            "author": "alice",
            "comment_id": 1,
            "target": target,
            "head": head,
            "spans": spans,
            "malformed": False,
        }
        record.update(overrides)
        return record

    def _gpt_comment(self, head: str, lines: list[str]) -> dict:
        return {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": "<!-- codex-ai-review -->\n" + "\n".join(lines) + f"\n[GPT-REVIEWED] {head}",
        }

    def _opus_comment(self, head: str, lines: list[str]) -> dict:
        return {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": "<!-- claude-ai-review -->\n" + "\n".join(lines) + f"\n[OPUS-REVIEWED] {head}",
        }

    def _current_head_comments(self, module: ModuleType) -> tuple[list[dict], str, str]:
        span_gpt = module.span_hash("src/x.py", "gpt/BLOCKING")
        span_opus = module.span_hash("src/y.py", "opus/BLOCKING")
        comments = [
            self._gpt_comment(_HEAD, ["BLOCKING -- src/x.py:10 -- broken"]),
            self._opus_comment(_HEAD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"]),
        ]
        return comments, span_gpt, span_opus

    def test_cross_lane_claim_is_a_violation(self) -> None:
        """The observed defect: a rationale answering another lane's finding.
        target= must equal the reviewer of every span the record claims."""
        module = _load_script()
        comments, _span_gpt, span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("gpt", [span_opus])], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "cross-lane" in violations[0]
        assert "target=gpt" in violations[0] and "lane opus" in violations[0]

    def test_one_record_claiming_two_spans_is_a_violation(self) -> None:
        """One rationale covers exactly one finding, and the record is the only
        unit the adjudication ledger can scope a rationale by."""
        module = _load_script()
        span_a = module.span_hash("a.py", "gpt/BLOCKING")
        span_b = module.span_hash("b.py", "gpt/BLOCKING")
        comments = [
            self._gpt_comment(_HEAD, ["BLOCKING -- a.py:1 -- one", "BLOCKING -- b.py:2 -- two"])
        ]

        violations = module.disposition_violations(
            [self._record("gpt", [span_a, span_b])], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "one rationale covers exactly one finding" in violations[0]

    def test_two_title_bullets_sharing_one_span_are_a_violation(self) -> None:
        """span_hash is deliberately coarse: two findings of one kind in one
        file share a span id, so span dedup alone would let one record carry
        both titles under one rationale. The bullet count closes that shape."""
        module = _load_script()
        span = module.span_hash("a.py", "gpt/BLOCKING")
        comments = [
            self._gpt_comment(_HEAD, ["BLOCKING -- a.py:1 -- one", "BLOCKING -- a.py:99 -- two"])
        ]
        record = self._record("gpt", [span], bullets=2)

        violations = module.disposition_violations(
            [record], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "finding-title bullets" in violations[0]

    def test_multi_span_gates_even_for_an_unbound_target_and_an_old_head(self) -> None:
        """Claims are explicit whatever the lane, and a record keeps ledger
        power on every later head -- so neither an unbound target= nor an
        older head= exempts a multi-span record."""
        module = _load_script()
        comments, span_gpt, span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("first-principles", [span_gpt, span_opus], head=_OLD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert any("one rationale covers exactly one finding" in v for v in violations)

    def test_spanless_record_for_a_lane_with_findings_is_a_violation(self) -> None:
        """A blanket comment with no finding identity at all.
        Without this class the rule stays prose -- a record simply omits span=
        tokens and claims everything its rationale fits."""
        module = _load_script()
        comments, _span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("gpt", [])], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "claims no span=" in violations[0]

    def test_prior_head_record_is_validated_against_the_head_it_judged(self) -> None:
        """The ordinary flow: the writer stamps head=<prior-reviewed-sha> and
        pushes, so the live head has already moved when the gate polls. The
        record must be judged against ITS head's findings, not skipped as
        history -- skipping is exactly how the blanket ruling shipped green."""
        module = _load_script()
        span_opus = module.span_hash("src/y.py", "opus/BLOCKING")
        comments = [
            self._gpt_comment(_OLD, ["BLOCKING -- src/x.py:10 -- broken"]),
            self._opus_comment(_OLD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"]),
        ]

        violations = module.disposition_violations(
            [self._record("gpt", [span_opus], head=_OLD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "cross-lane" in violations[0]

    def test_fabricated_span_is_a_violation(self) -> None:
        """A claim resolving to no finding on the judged head is a fabricated
        or stale identity: without this class any 12 hex characters convert a
        blanket record into a compliant one."""
        module = _load_script()
        comments, _span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("gpt", ["0" * 12])], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "resolves to no finding" in violations[0]

    def test_short_prefix_judged_head_is_expanded_to_the_stamped_sha(self) -> None:
        """head= may be a 7-40 hex prefix while stamps carry the full 40; the
        lookup must still find the judged head's findings."""
        module = _load_script()
        comments = [self._gpt_comment(_OLD, ["BLOCKING -- src/x.py:10 -- broken"])]

        violations = module.disposition_violations(
            [self._record("gpt", ["0" * 12], head=_OLD[:12])],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "resolves to no finding" in violations[0]

    def test_superseded_record_with_gone_stamps_is_not_relitigated(self) -> None:
        """Once the reviewer re-adjudicated on a new head (stamps rewritten in
        place), a historical record whose claim cannot be resolved is
        left alone -- flagging it would permanently block legitimate history."""
        module = _load_script()
        span_gone = module.span_hash("gone.py", "gpt/BLOCKING")
        comments = [self._gpt_comment(_HEAD, ["BLOCKING -- src/x.py:10 -- still here"])]

        violations = module.disposition_violations(
            [self._record("gpt", [span_gone], head=_OLD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert violations == []

    def test_fable_target_for_an_opus_span_is_not_cross_lane(self) -> None:
        """`fable` is the override command's spelling of the OPUS lane, so a
        `target=fable` disposition naming an opus span is a same-lane answer,
        exactly as `target=opus` is, and is not reported as cross-lane."""
        module = _load_script()
        span_opus = module.span_hash("src/y.py", "opus/BLOCKING")
        comments = [self._opus_comment(_HEAD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"])]

        violations = module.disposition_violations(
            [self._record("fable", [span_opus], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert violations == []

    @pytest.mark.parametrize("target", ["fable", "opus"])
    def test_spanless_opus_lane_record_is_a_no_span_violation(self, target: str) -> None:
        """Both spellings of the OPUS lane are held to the one-span claim rule:
        a span-less record is a violation while that lane has findings."""
        module = _load_script()
        comments = [self._opus_comment(_HEAD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"])]

        violations = module.disposition_violations(
            [self._record(target, [], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "claims no span=" in violations[0]
        assert "target={}".format(target) in violations[0]

    @pytest.mark.parametrize("target", ["fable", "opus"])
    def test_opus_lane_record_with_an_unknown_span_is_unresolved(self, target: str) -> None:
        """A span that resolves to no finding on the judged head is reported for
        either spelling of the OPUS lane."""
        module = _load_script()
        comments = [self._opus_comment(_HEAD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"])]

        violations = module.disposition_violations(
            [self._record(target, ["0" * 12], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "resolves to no finding" in violations[0]

    def test_spanless_fable_record_is_clean_while_opus_has_no_findings(self) -> None:
        """The no-span rule applies only while the record's own lane has
        findings: a span-less `target=fable` beside GPT-only findings is clean."""
        module = _load_script()
        comments = [self._gpt_comment(_HEAD, ["BLOCKING -- src/x.py:10 -- current"])]

        violations = module.disposition_violations(
            [self._record("fable", [], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert violations == []

    def test_genuine_cross_lane_claim_names_the_bound_lane(self) -> None:
        """A real cross-lane claim is still caught, and the remedy names the
        bound lane: a gpt-targeted record naming an opus span is told to use
        `target=opus`."""
        module = _load_script()
        span_opus = module.span_hash("src/y.py", "opus/BLOCKING")
        comments = [
            self._gpt_comment(_HEAD, ["BLOCKING -- src/x.py:10 -- current"]),
            self._opus_comment(_HEAD, ["**BLOCKING \u2014 src/y.py:5 \u2014 title**"]),
        ]

        violations = module.disposition_violations(
            [self._record("gpt", [span_opus], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "cross-lane" in violations[0]
        assert "from lane opus" in violations[0]
        assert "with target=opus" in violations[0]

    def test_target_all_bearing_a_span_is_still_cross_lane(self) -> None:
        """The override command's `all` wildcard clears every lane for a head,
        but a disposition record covers one finding -- so `target=all` must NOT
        answer for every lane. A span-bearing `target=all` claiming a gpt span
        stays a cross-lane violation; the alias resolver drops the wildcard."""
        module = _load_script()
        comments, span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("all", [span_gpt], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "cross-lane" in violations[0]

    def test_spanless_target_all_stays_clean(self) -> None:
        """A span-less `target=all` resolves to no lane, so the no-span check
        does not fire -- it was clean before this change and stays clean."""
        module = _load_script()
        comments, _span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("all", [], head=_HEAD)],
            comments,
            _HEAD,
            self._bindings(module),
        )

        assert violations == []

    def test_disposition_reviewer_names_resolves_alias_without_the_wildcard(self) -> None:
        """The gate resolver: `fable`->{opus}, the literal name is accepted, and
        `all` resolves to nothing (unlike the override resolver)."""
        module = _load_script()
        bindings = self._bindings(module)

        resolve = module._review_contract.disposition_reviewer_names
        assert resolve("fable", bindings) == {"opus"}
        assert resolve("opus", bindings) == {"opus"}
        assert resolve("gpt", bindings) == {"gpt"}
        assert resolve("all", bindings) == set()
        assert resolve("nope", bindings) == set()

    def test_blanket_old_record_still_gates_while_its_lane_has_live_findings(self) -> None:
        """A span-less record keeps ledger downgrade power exactly as long as
        its lane still has findings for it to cover; superseded stamps do not
        launder it."""
        module = _load_script()
        comments = [self._gpt_comment(_HEAD, ["BLOCKING -- src/x.py:10 -- live"])]

        violations = module.disposition_violations(
            [self._record("gpt", [], head=_OLD)], comments, _HEAD, self._bindings(module)
        )

        assert len(violations) == 1
        assert "claims no span=" in violations[0]

    def test_spanless_record_for_a_lane_without_parseable_findings_is_exempt(self) -> None:
        """A whole-design lane whose items never parse into BLOCKING lines has
        no span identity to demand -- requiring one would block dispositioning
        a Design/UX prose concern at all."""
        module = _load_script()
        comments, _span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("design", [])], comments, _HEAD, self._bindings(module)
        )

        assert violations == []

    def test_unbound_target_is_exempt_from_the_claim_requirement(self) -> None:
        """A lane outside the bindings (e.g. first-principles) has no finding
        identity the parsers can verify a claim against."""
        module = _load_script()
        comments, _span_gpt, _span_opus = self._current_head_comments(module)

        violations = module.disposition_violations(
            [self._record("first-principles", [])], comments, _HEAD, self._bindings(module)
        )

        assert violations == []

    def test_malformed_record_is_flagged_on_any_head(self) -> None:
        """A malformed marker cannot be head-scoped (its head= is unreadable)
        and keeps its ledger downgrade power until the comment is fixed."""
        module = _load_script()

        violations = module.disposition_violations(
            [
                {
                    "author": "alice",
                    "comment_id": 9,
                    "target": "",
                    "head": "",
                    "spans": [],
                    "malformed": True,
                }
            ],
            [],
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "malformed disposition marker" in violations[0]

    def test_one_record_per_finding_in_its_own_lane_is_clean(self) -> None:
        module = _load_script()
        comments, span_gpt, span_opus = self._current_head_comments(module)
        records = [
            self._record("gpt", [span_gpt]),
            self._record("opus", [span_opus], comment_id=2),
        ]

        assert module.disposition_violations(records, comments, _HEAD, self._bindings(module)) == []

    def test_output_is_sorted_and_deduplicated(self) -> None:
        """The gate folds these into ``progress_key.status``, which a polling
        loop compares byte-for-byte -- so the list must be deterministic."""
        module = _load_script()
        comments, _span_gpt, span_opus = self._current_head_comments(module)
        record = self._record("gpt", [span_opus])

        violations = module.disposition_violations(
            [record, dict(record)], comments, _HEAD, self._bindings(module)
        )

        assert violations == sorted(violations)
        assert len(violations) == 1


# ---------------------------------------------------------------------------
# Whole-design lanes reach the drill-in with span ids of their own. FINDING_RE
# reads the `BLOCKING -- path:line` shape only GPT and Opus emit, so a Design
# or First Principles Blocker is invisible to FINDING_RE alone even though
# SKILL.md ranks those lanes ABOVE the line-level ones in triage.
# ---------------------------------------------------------------------------


def _design_body(verdict: str = "BLOCK", head: str = _HEAD) -> str:
    return (
        "<!-- design-review -->\n"
        "Design-Verdict: {}\n\n"
        "**The win32 predicate depends on a macOS-only settings file.**\n\n"
        "### Blockers\n"
        "- Absent-file -> False raises SandboxUnavailableError at boot on a\n"
        "  default Windows install.\n"
        "  Trigger: a default Windows install starts a session.\n"
        "  Outcome: every classified spawn fails at boot.\n"
        "  Clears when: kiro-cli confirms the key is read on win32.\n\n"
        "### Notes\n"
        "1. Split the probe out of the predicate.\n\n"
        "[DESIGN-REVIEWED] {}".format(verdict, head)
    )


def _run_findings(
    module: ModuleType, comments: list[dict], checks: list[dict] | None = None
) -> None:
    payload = json.dumps(
        {
            "number": 42,
            "url": "https://github.com/example/repo/pull/42",
            "headRefOid": _HEAD,
        }
    )

    def fake_run(args: list[str]) -> tuple[int, str, str]:
        if args[:3] == ["gh", "auth", "status"]:
            return 0, "", ""
        if args[:3] == ["gh", "pr", "view"]:
            return 0, payload, ""
        if is_rollup_graphql_read(args):
            return 0, rollup_graphql_response(checks or [], _HEAD), ""
        if args[:3] == ["gh", "run", "view"]:
            return 1, "", ""  # no log archive; the drill-down degrades to annotations
        raise AssertionError("unexpected command: {}".format(args))

    module.run = fake_run
    module.iter_unresolved_threads = lambda *_a: iter(())
    module.fetch_bot_comments = lambda *_a: comments


class TestWholeDesignItems:
    def test_design_items_print_above_the_line_level_findings(self, capsys) -> None:
        module = _load_script()
        gpt = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- codex-ai-review -->\n"
                "BLOCKING -- src/x.py:10 -- tighten -> Fix: x\n"
                "[GPT-REVIEWED] " + _HEAD
            ),
        }
        design = {"user": {"type": "Bot", "login": "github-actions[bot]"}, "body": _design_body()}
        _run_findings(module, [gpt, design])

        assert module.main(["pr_findings.py", "42"]) == 0

        out = capsys.readouterr().out
        items = list(
            module.extract_design_items([design], _HEAD, dict(module.DEFAULT_MARKER_BINDINGS))
        )
        assert len(items) == 1
        design_at = out.index("span=" + items[0]["span"])
        gpt_at = out.index("span=" + module.span_hash("src/x.py", "gpt/BLOCKING"))
        assert design_at < gpt_at, "whole-design items must outrank line-level findings"
        assert "DESIGN: verdict=BLOCK" in out
        assert "[BLOCKERS]" in out and "[NOTES]" not in out
        assert "Trigger: a default Windows install starts a session." in out
        assert "Clears when: kiro-cli confirms the key is read on win32." in out

    def test_an_item_without_a_clears_when_line_prints_no_empty_one(self, capsys) -> None:
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: BLOCK\n\n"
                "### Blockers\n"
                "- the deleted pin was the only regression guard\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "the deleted pin was the only regression guard" in out
        assert "Clears when:" not in out

    def test_every_finding_span_gets_a_class_sweep_line(self, capsys) -> None:
        module = _load_script()
        gpt = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- codex-ai-review -->\n"
                "BLOCKING -- src/x.py:10 -- tighten -> Fix: x\n"
                "[GPT-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [gpt])

        assert module.main(["pr_findings.py", "42"]) == 0

        out = capsys.readouterr().out
        span = module.span_hash("src/x.py", "gpt/BLOCKING")
        assert "CLASS SWEEP span={}:".format(span) in out
        assert out.index("span=" + span) < out.index("CLASS SWEEP span=")

    def test_a_stale_design_stamp_contributes_no_items(self, capsys) -> None:
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": _design_body(head=_OLD),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "no whole-design lane stamped for the current head" in out
        assert "[BLOCKERS]" not in out

    def test_a_pass_lane_prints_its_verdict_with_no_items(self, capsys) -> None:
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: PASS\n\n"
                "**Sound: the change is scoped to the one predicate.**\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "DESIGN: verdict=PASS" in out
        assert "no Blockers items in those bodies" in out

    def test_a_pass_lane_prints_its_reason(self, capsys) -> None:
        """No item section carries a PASS lane's reason, so without this line
        the loop reads the lane as having nothing to say."""
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: PASS\n\n"
                "**Check that a timed-out run still stops its kept servers.**\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        verdict_at = out.index("DESIGN: verdict=PASS")
        punchline_at = out.index(
            "    punchline: Check that a timed-out run still stops its kept servers."
        )
        assert verdict_at < punchline_at
        assert "one ask" not in out

    def test_a_block_reason_prints_under_its_verdict(self, capsys) -> None:
        module = _load_script()
        design = {"user": {"type": "Bot", "login": "github-actions[bot]"}, "body": _design_body()}
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "    punchline: The win32 predicate depends on a macOS-only settings file." in out
        assert "one ask" not in out

    def test_a_token_in_a_punchline_is_redacted(self, capsys) -> None:
        module = _load_script()
        token = "ghp_" + "a" * 30
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: PASS\n\n"
                "**Check the sample that quotes " + token + " before merge.**\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "    punchline: Check the sample that quotes [REDACTED] before merge." in out
        assert token not in out

    def test_nothing_to_check_prints_no_punchline(self, capsys) -> None:
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: PASS\n\n"
                "**Nothing to check.**\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "DESIGN: verdict=PASS" in out
        assert "punchline:" not in out
        assert "one ask" not in out

    @pytest.mark.parametrize(
        ("after_verdict", "expected"),
        [
            ("\n\n**One bold sentence.**\n\n### Blockers\n- an item", "One bold sentence."),
            ("\n\nAn unbolded sentence.\n", "An unbolded sentence."),
            ("\n\n**Wrapped over\ntwo lines.**\n\nNext paragraph.", "Wrapped over two lines."),
            (
                " (advisory)\n\n**The rest of the verdict line is skipped.**",
                "The rest of the verdict line is skipped.",
            ),
            ("\n\n**Bold** then **bold**", "**Bold** then **bold**"),
            ("\n\n### Blockers\n- an item, not a punchline", ""),
            ("\n\n[DESIGN-REVIEWED] " + _HEAD, ""),
            ("", ""),
        ],
    )
    def test_lane_punchline_reads_the_paragraph_under_the_verdict(
        self, after_verdict: str, expected: str
    ) -> None:
        module = _load_script()
        body = "<!-- design-review -->\nDesign-Verdict: PASS" + after_verdict
        assert module._review_contract.lane_punchline(body) == expected

    def test_a_body_without_a_verdict_line_has_no_punchline(self) -> None:
        module = _load_script()
        assert module._review_contract.lane_punchline("**A bold line.**\n") == ""

    def test_only_a_lane_stamped_for_the_head_contributes_a_punchline(self) -> None:
        module = _load_script()
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)
        bot = {"type": "Bot", "login": "github-actions[bot]"}
        fresh = {"user": bot, "body": _design_body()}
        stale = {"user": bot, "body": _design_body(head=_OLD)}

        assert module.design_lane_punchlines([fresh], _HEAD, bindings) == {
            "DESIGN": "The win32 predicate depends on a macOS-only settings file."
        }
        assert module.design_lane_punchlines([stale], _HEAD, bindings) == {}

    def test_control_characters_in_an_item_are_stripped(self, capsys) -> None:
        """Item text is untrusted, model-authored bytes printed to a terminal."""
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: BLOCK\n\n"
                "### Blockers\n"
                "- \x1b[31mred\x1b[0m item\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "\x1b[" not in out
        assert "red item" in out

    def test_a_token_in_an_item_is_redacted(self, capsys) -> None:
        module = _load_script()
        design = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- design-review -->\n"
                "Design-Verdict: BLOCK\n\n"
                "### Blockers\n"
                "- the sample uses ghp_" + "a" * 30 + " inline\n\n"
                "[DESIGN-REVIEWED] " + _HEAD
            ),
        }
        _run_findings(module, [design])

        module.main(["pr_findings.py", "42"])

        out = capsys.readouterr().out
        assert "ghp_" + "a" * 30 not in out
        assert "[REDACTED]" in out

    def test_the_design_helpers_are_the_shared_contract_in_both_entrypoints(self) -> None:
        """Same seam as the existing parity pin: one definition of the design
        extractor, resolved by both CLIs from the shared contract."""
        findings = _load_script()
        status = _load_status()
        for name in (
            "extract_design_items",
            "design_lane_verdicts",
            "design_lane_punchlines",
            "redact",
            "CLEARS_WHEN_RE",
        ):
            assert getattr(findings, name) is getattr(findings._review_contract, name), name
        for name in (
            "extract_design_items",
            "design_lane_verdicts",
            "design_lane_punchlines",
            "redact",
            "WHOLE_DESIGN_LANES",
            "VERDICT_LINE_RE",
        ):
            assert getattr(status, name) is getattr(status._review_contract, name), name

    def test_design_items_stay_out_of_the_extract_findings_universe(self) -> None:
        """The load-bearing separation: disposition_violations (and therefore
        pr-readiness.yml's server-side gate) reads extract_findings, so a
        design body must contribute NO span there. Folding them in would turn a
        valid spanless target=design record into a violation."""
        module = _load_script()
        design = {"user": {"type": "Bot", "login": "github-actions[bot]"}, "body": _design_body()}
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)

        assert list(module.extract_findings([design], _HEAD, bindings)) == []
        assert list(module.extract_design_items([design], _HEAD, bindings))

    def test_a_notes_section_is_not_an_item_section(self) -> None:
        """Notes never gate and need no reply, so they reach the loop with no
        span: only `### Blockers` is an item-bearing section."""
        module = _load_script()
        comment = {
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- first-principles-review -->\n"
                "First-Principles-Verdict: BLOCK\n\n"
                "### Notes\n"
                "- the win32 probe rides along on the macOS twin's symmetry\n\n"
                "### Blockers\n"
                "- the win32 probe has zero consumers\n"
                "  Trigger: the probe is read by nobody.\n"
                "  Outcome: dead surface ships.\n"
                "  Clears when: kiro-cli confirms the key is read on win32.\n\n"
                "[FIRST-PRINCIPLES-REVIEWED] " + _HEAD
            ),
        }

        items = list(
            module.extract_design_items([comment], _HEAD, dict(module.DEFAULT_MARKER_BINDINGS))
        )

        assert [i["kind"] for i in items] == ["BLOCKERS"]
        assert items[0]["reviewer"] == "first-principles"
        assert items[0]["clears_when"] == "kiro-cli confirms the key is read on win32."


class TestTwoVerdictsAndOneKindOfItem:
    """A lane says PASS or BLOCK, and a line reviewer has one kind of item."""

    @pytest.mark.parametrize("word", ["PASS", "BLOCK", "pass", "Block"])
    def test_the_verdict_line_reads_pass_and_block(self, word: str) -> None:
        module = _load_script()._review_contract
        match = module.VERDICT_LINE_RE.search("<!-- x -->\nUX-Verdict: {} - why\n".format(word))
        assert match is not None
        assert match.group(1).upper() == word.upper()

    @pytest.mark.parametrize("word", ["CONCERNS", "MAYBE", ""])
    def test_any_other_word_is_not_a_verdict(self, word: str) -> None:
        module = _load_script()._review_contract
        assert module.VERDICT_LINE_RE.search("UX-Verdict: {}\n".format(word)) is None

    def test_only_blocking_lines_are_items(self) -> None:
        module = _load_script()._review_contract
        body = (
            "BLOCKING -- src/a.py:3 -- the guard is gone\n"
            "FINDING -- src/b.py:4 -- the retired soft tier\n"
            "**BLOCKING** \u2014 src/c.py:5 \u2014 bold and dashed\n"
        )
        assert [(k, p, ln) for k, p, ln, _ in module.FINDING_RE.findall(body)] == [
            ("BLOCKING", "src/a.py", "3"),
            ("BLOCKING", "src/c.py", "5"),
        ]

    def test_the_markers_read_the_verdict_and_count_blocking_lines(self) -> None:
        module = _load_status()
        bindings = dict(module.DEFAULT_MARKER_BINDINGS)
        bot = {"type": "Bot", "login": "github-actions[bot]"}
        gpt = {
            "user": bot,
            "body": (
                "<!-- codex-ai-review -->\n"
                "BLOCKING -- src/a.py:3 -- the guard is gone\n"
                "Trigger: a crafted ref.\nOutcome: the caller is admitted.\n"
                "[BLOCK-MERGE] {0}\n[GPT-REVIEWED] {0}".format(_HEAD)
            ),
        }
        design = {"user": bot, "body": _design_body(verdict="PASS")}
        ux_retired = {
            "user": bot,
            "body": "<!-- ux-review -->\nUX-Verdict: CONCERNS\n\n[UX-REVIEWED] " + _HEAD,
        }

        evaluated = module.evaluate_reviewer_markers([gpt, design, ux_retired], _HEAD, bindings)

        assert evaluated["blocking"] == ["GPT"]
        assert evaluated["findings"]["GPT"] == 1
        assert evaluated["verdicts"] == {"DESIGN": "PASS"}
        assert "UX" not in evaluated["verdicts"]

    def test_notes_are_not_an_item_section(self) -> None:
        module = _load_script()._review_contract
        body = (
            "Design-Verdict: BLOCK\n\n**Reason.**\n\n"
            "### Notes\n- a style point\n\n"
            "### Blockers\n- the real one\n  Trigger: t\n  Outcome: o\n\n"
            "[DESIGN-REVIEWED] " + _HEAD
        )
        assert [section for section, _ in module.design_section_items(body)] == ["Blockers"]


class TestFindingsHeaderStatesTheSeamThreshold:
    def _view(self, module, capsys):
        _run_findings(module, [])
        module.main(["pr_findings.py", "42"])
        return capsys.readouterr().out

    def test_the_header_names_the_default_threshold_and_its_next_ordinal(self, capsys) -> None:
        module = _load_script()
        out = self._view(module, capsys)
        assert "FIXED in 2 earlier rounds makes the next fix its 3rd" in out

    def test_the_header_follows_the_constant_not_a_literal(self, capsys, monkeypatch) -> None:
        module = _load_script()
        monkeypatch.setattr(module, "SEAM_REPEAT_FIXES", 4)
        out = self._view(module, capsys)
        assert "FIXED in 4 earlier rounds makes the next fix its 5th" in out
        assert "FIXED in 2 earlier rounds" not in out
