"""`.github/scripts/review_diff.py`: the diff the AI review lanes read.

The builder prints `git diff --no-color <range>` with the body of each whole-file
deletion off the security-relevant paths replaced by a stub. These cases run it
against a real repository (the omission rules), read the real gate lists (the kept
set), and read the lanes' workflows (every lane runs the base commit's copy, and a
raw `git diff` survives only as the bootstrap branch).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / ".github" / "scripts" / "review_diff.py"
WORKFLOWS = ROOT / ".github" / "workflows"
GPT_REPO_CONTEXT = ROOT / ".github" / "review-prompts" / "gpt-repo-context.md"
#: The gate lists the builder reads at the base commit.
GATE_LISTS = (
    ".github/scripts/sensitive_change_review.py",
    ".github/workflows/security-scope-review.yml",
)

_FORK_STEP = "Fetch authentic diff"
#: Each lane on the builder, and the start of the name of the step that writes the
#: diff its reviewer reads.
LANE_STEPS = {
    "claude-review.yml": "Prefetch the reviewable diff (data only)",
    "codex-review.yml": "Prefetch the review diff (data only)",
    "design-review.yml": "Prefetch the diff as a data file",
    "ux-review.yml": "Prefetch the diff as a data file",
    "first-principles-review.yml": "Prefetch the change as data files",
    "fork-opus-review.yml": _FORK_STEP,
    "fork-gpt-review.yml": _FORK_STEP,
    "fork-design-review.yml": _FORK_STEP,
    "fork-ux-review.yml": _FORK_STEP,
    "fork-first-principles-review.yml": _FORK_STEP,
    # Built in the credential-free `diff` job and handed to `generate`.
    "security-scope-review.yml": "Build the review diff",
}
#: Workflows that write a raw `git diff` to a patch file, and why they may.
RAW_DIFF_WORKFLOWS = {
    # Its `generate` job computes the diff, holds the Bedrock credential and runs no
    # Python at all (test_ai_review_workflows_scope_isolation.py), and a
    # credential-free job ahead of it would have to resolve the pull request
    # itself, which takes `pull-requests: read` and a second copy of the resolver.
    "fork-security-scope-review.yml",
    # A deterministic scan, not a model, and it must see every line.
    "fork-internal-content-scan.yml",
}
SCOPE_LANE = "security-scope-review.yml"
SCOPE_ARTIFACT = "security-scope-diff"
#: The lanes that fail closed on a diff over 1,000,000 bytes.
CAPPED_LANES = (
    "design-review.yml",
    "ux-review.yml",
    "fork-opus-review.yml",
    "fork-gpt-review.yml",
    "fork-design-review.yml",
    "fork-ux-review.yml",
    "fork-first-principles-review.yml",
)
_BASE_SHA_EXPR = {
    "same-repo": "${{ github.event.pull_request.base.sha }}",
    "fork": "${{ steps.pr.outputs.base_sha }}",
}
_STUB = "[review-diff] body omitted: {path} was deleted whole (removed lines: {removed})"
_ATTR_PROBE = (
    'if git --attr-source="$BASE_SHA" rev-parse --verify -q "$BASE_SHA^{commit}"'
    " > /dev/null 2>&1; then"
)
_SECTION = re.compile(r"(?m)^(?=diff --git )")

_real_git = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("git") is None,
    reason="builds a real repository; the Linux and macOS runners cover it",
)


@pytest.fixture(scope="module")
def mod():
    return load_skill_script("review_diff", BUILDER)


# ── the omission rules, against a real repository ──────────────────────────────


class _Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_GLOBAL=str(path.parent / "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        env.update(git_maintenance_off_entries(env))
        self.env = env
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=self.path,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout

    def commit(self, files: dict[str, str | bytes | None]) -> str:
        for rel, body in files.items():
            if body is None:
                self.git("rm", "-q", "--", rel)
                continue
            target = self.path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(body, bytes):
                target.write_bytes(body)
            else:
                target.write_text(body, encoding="utf-8", newline="\n")
            self.git("add", "--", rel)
        self.git("commit", "-q", "-m", "c")
        return self.git("rev-parse", "HEAD").strip()


def _lines(stem: str, count: int) -> str:
    return "".join(f"{stem}_line_{i} = {i}\n" for i in range(count))


#: Deleted at the head and omitted: an ordinary text file, a binary one, and a
#: path git has to quote.
BIG = "src/kiro_crew/legacy_copy/big.py"
LOGO = "src/kiro_crew/legacy_copy/logo.png"
QUOTED = "src/kiro_crew/legacy_copy/naïve name.py"
#: Unique to QUOTED's header however git spells the rest of it.
QUOTED_NEEDLE = "ve name.py"
#: Deleted at the head and kept whole, one per source of the kept set.
KEPT_DELETIONS = (
    "src/kiro_crew/security/demo_rules.py",  # SENSITIVE_GLOBS
    "scripts/deny_diff.py",  # the SCOPE-SURFACE array only
    "src/kiro_crew/dashboard/route_access.py",  # KEPT_BEYOND_THE_GATE_LISTS
    ".github/workflows/demo-gate.yml",  # a CI gate, the same supplement
    "test/test_denied_commands_security.py",  # a pin AGENTS.md names, likewise
)
MODIFIED = "src/kiro_crew/notes.py"
RENAMED_FROM = "src/kiro_crew/old_name.py"
RENAMED_TO = "src/kiro_crew/new_name.py"


def _rendered_diff(repo: _Repo, mod, base_commit: str, rng: str) -> str:
    """`git diff` for `rng` rendered as the builder renders it at `base_commit`."""
    render = mod.rendering(base_commit, cwd=str(repo.path), env=repo.env)
    return repo.git(*render.prefix, "diff", "--no-color", *render.patch, rng)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory, mod) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff") / "repo")
    bare = repo.commit({"README.md": "r\n"})
    base_files: dict[str, str | bytes | None] = {
        rel: (ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS
    }
    base_files.update(
        {
            BIG: _lines("big", 7),
            LOGO: b"\x89PNG\r\n\x1a\n\x00\x00\x00binary",
            QUOTED: _lines("quoted", 2),
            MODIFIED: "keep_one = 1\nremoved_line = 2\nkeep_two = 3\n",
            RENAMED_FROM: _lines("renamed", 10),
        }
    )
    base_files.update({rel: _lines(Path(rel).stem, 3) for rel in KEPT_DELETIONS})
    base = repo.commit(base_files)
    repo.git("mv", "--", RENAMED_FROM, RENAMED_TO)
    renamed = _lines("renamed", 10).replace("renamed_line_9 = 9", "renamed_line_9 = 90")
    head_files: dict[str, str | bytes | None] = {
        BIG: None,
        LOGO: None,
        QUOTED: None,
        MODIFIED: "keep_one = 1\nadded_line = 2\nkeep_two = 3\n",
        RENAMED_TO: renamed,
    }
    head_files.update({rel: None for rel in KEPT_DELETIONS})
    head = repo.commit(head_files)
    # One interpreter child for the module: the CLI as the lanes run it.
    built = subprocess.run(
        [sys.executable, str(BUILDER), "--base-commit", base, f"{base}..{head}"],
        cwd=repo.path,
        env=repo.env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout
    return {
        "repo": repo,
        "bare": bare,
        "base": base,
        "head": head,
        "built": built,
        "raw": _rendered_diff(repo, mod, base, f"{base}..{head}"),
    }


#: Edited at the head, which also adds a `.gitattributes` the checkout then holds.
ATTR_TARGET = "src/kiro_crew/attr_target.py"


@pytest.fixture(scope="module")
def attr_world(tmp_path_factory: pytest.TempPathFactory) -> dict:
    repo = _Repo(tmp_path_factory.mktemp("review-diff-attrs") / "repo")
    base = repo.commit({ATTR_TARGET: "old_value = 1\n"})
    head = repo.commit({".gitattributes": "*.py -diff\n", ATTR_TARGET: "new_value = 2\n"})
    return {"repo": repo, "base": base, "rng": f"{base}..{head}"}


def _sections(patch: str) -> list[str]:
    return [s for s in _SECTION.split(patch) if s.startswith("diff --git ")]


def _section(patch: str, needle: str) -> str:
    (hit,) = [s for s in _sections(patch) if needle in s.split("\n", 1)[0]]
    return hit


def _header(section: str) -> list[str]:
    """The section's lines before its first hunk or binary marker."""
    out: list[str] = []
    for line in section.split("\n"):
        if line.startswith(("@@ ", "Binary files ")):
            break
        out.append(line)
    return [line for line in out if line]


@_real_git
class TestTheBuiltDiff:
    def test_a_whole_file_deletion_keeps_its_header_and_a_stub_counting_its_lines(
        self, world: dict
    ) -> None:
        raw = _section(world["raw"], BIG)
        built = _section(world["built"], BIG)
        header = _header(raw)
        assert header[1].startswith("deleted file mode "), header
        assert header[-2:] == [f"--- a/{BIG}", "+++ /dev/null"], header
        assert built == "\n".join(header + [_STUB.format(path=BIG, removed=7)]) + "\n"
        assert "big_line_" not in world["built"]

    def test_a_binary_deletion_counts_a_dash(self, world: dict) -> None:
        built = _section(world["built"], LOGO)
        assert built.rstrip("\n").endswith(_STUB.format(path=LOGO, removed="-"))
        assert "Binary files " not in built

    def test_a_path_git_quotes_is_matched_as_git_prints_it(self, world: dict, mod) -> None:
        raw = _section(world["raw"], QUOTED_NEEDLE)
        built = _section(world["built"], QUOTED_NEEDLE)
        quoted = mod.quote_path(QUOTED.encode("utf-8")).decode("ascii")
        assert quoted.startswith('"') and "\\303\\257" in quoted, quoted
        assert raw.split("\n", 1)[0] == built.split("\n", 1)[0]
        assert _STUB.format(path=quoted, removed=2) in built
        assert "quoted_line_" not in world["built"]

    def test_the_first_line_counts_the_omitted_bodies(self, world: dict) -> None:
        first, rest = world["built"].split("\n", 1)
        assert first.startswith("[review-diff] 3 whole-file deletions below show only"), first
        assert rest.startswith("diff --git ")
        assert not world["raw"].startswith("[review-diff]")

    def test_a_modified_file_keeps_every_hunk_line(self, world: dict) -> None:
        built = _section(world["built"], MODIFIED)
        assert built == _section(world["raw"], MODIFIED)
        assert "\n-removed_line = 2\n" in built
        assert "\n+added_line = 2\n" in built

    @pytest.mark.parametrize("path", KEPT_DELETIONS)
    def test_a_deletion_on_a_security_relevant_path_keeps_its_body(
        self, world: dict, path: str
    ) -> None:
        built = _section(world["built"], path)
        assert built == _section(world["raw"], path)
        assert "deleted file mode " in built
        assert f"\n-{Path(path).stem}_line_2 = 2\n" in built

    def test_a_rename_is_unchanged(self, world: dict) -> None:
        built = _section(world["built"], RENAMED_TO)
        assert built == _section(world["raw"], RENAMED_TO)
        assert f"rename from {RENAMED_FROM}\n" in built
        assert f"rename to {RENAMED_TO}\n" in built
        assert "\n+renamed_line_9 = 90\n" in built

    def test_every_other_byte_is_gits(self, world: dict) -> None:
        raw, built = _sections(world["raw"]), _sections(world["built"])
        assert len(raw) == len(built)
        omitted = (BIG, LOGO, QUOTED_NEEDLE)
        for want, got in zip(raw, built):
            head = want.split("\n", 1)[0]
            assert head == got.split("\n", 1)[0]
            if any(name in head for name in omitted):
                assert _header(got)[:-1] == _header(want), head
            else:
                assert got == want, head

    def test_a_diff_with_no_deletion_is_gits_own_output(self, world: dict, mod) -> None:
        repo = world["repo"]
        rng = f"{world['bare']}..{world['base']}"
        got = mod.build(rng, world["base"], cwd=str(repo.path), env=repo.env)
        assert got.decode("utf-8") == _rendered_diff(repo, mod, world["base"], rng)

    def test_a_base_commit_without_the_gate_lists_omits_nothing(self, world: dict, mod) -> None:
        repo = world["repo"]
        rng = f"{world['base']}..{world['head']}"
        got = mod.build(rng, world["bare"], cwd=str(repo.path), env=repo.env)
        assert got.decode("utf-8") == world["raw"]

    def test_the_checkout_attributes_hide_the_hunk_from_a_plain_diff(
        self, attr_world: dict
    ) -> None:
        """The control: without the builder the head's attribute does take effect."""
        plain = attr_world["repo"].git("diff", "--no-color", attr_world["rng"])
        assert "Binary files " in plain
        assert "+new_value = 2" not in plain

    def test_attributes_are_read_from_the_base_commit(self, attr_world: dict, mod) -> None:
        repo = attr_world["repo"]
        got = mod.build(attr_world["rng"], attr_world["base"], cwd=str(repo.path), env=repo.env)
        text = got.decode("utf-8")
        assert "\n-old_value = 1\n" in text and "\n+new_value = 2\n" in text
        assert "Binary files " not in text

    def test_a_git_without_attr_source_renders_every_file_as_text(
        self, attr_world: dict, mod, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.setattr(mod, "attr_source_supported", lambda *_a, **_k: False)
        repo = attr_world["repo"]
        got = mod.build(attr_world["rng"], attr_world["base"], cwd=str(repo.path), env=repo.env)
        text = got.decode("utf-8")
        assert "\n-old_value = 1\n" in text and "\n+new_value = 2\n" in text
        assert "Binary files " not in text
        err = capsys.readouterr().err
        assert err.count("cannot read attributes from the base commit") == 1, err


# ── the kept set, from the real gate lists ─────────────────────────────────────


@pytest.fixture(scope="module")
def kept(mod):
    return mod.kept_paths_from_sources(
        *((ROOT / rel).read_text(encoding="utf-8") for rel in GATE_LISTS)
    )


@pytest.mark.parametrize(
    "path",
    (
        "src/kiro_crew/security/denied_rules_tables.py",
        "src/kiro_crew/security/paths_lists.py",
        "src/kiro_crew/sandbox.py",
        "src/kiro_crew/sandbox_launcher_parts/launch.py",
        "src/kiro_crew/hooks.py",
        "src/kiro_crew/hook_runtime/governance_gate.py",
        "src/kiro_crew/agent_sdk/tool_gate.py",
        "src/kiro_crew/acp_tool_gate.py",
        "src/kiro_crew/deny_guidance.py",
        "src/kiro_crew/builtin_skills/security-conductor/golden-paths.json",
        "src/kiro_crew/dashboard/route_access.py",
        "src/kiro_crew/dashboard/token_auth_paths.py",
        "src/kiro_crew/platform/governance.py",
        "src/kiro_crew/platform/governance_parts/catalog.py",
        "src/kiro_crew/platform/admission.py",
        "scripts/deny_diff.py",
        ".github/review-prompts/security-scope.md",
        ".github/review-prompts/gpt-review-core.md",
        ".github/workflows/fast-gate.yml",
        ".github/scripts/review_diff.py",
        ".github/actions/gh-rate-limit/action.yml",
        ".github/CODEOWNERS",
        "scripts/check_file_line_cap.py",
        "semgrep/test-determinism.yaml",
        "AUTOSDE.yaml",
        "website/AUTOSDE.yaml",
        "test/test_sandbox_governance_mask.py",
        "test/test_denied_commands_security.py",
        "test/test_security_gate_liveness.py",
        "test/test_mcp_cron_security_scripts.py",
        "test/test_cloud_config.py",
        "test/test_flake_pattern_ratchet.py",
    ),
)
def test_a_security_relevant_path_is_kept(kept, path: str) -> None:
    assert kept.keeps(path)


@pytest.mark.parametrize(
    "path",
    (
        "src/kiro_crew/apps/builtins/some_app/server.py",
        "src/kiro_crew/securityish/rules.py",
        "website/src/pages/Old.tsx",
        "docs/guides/old.md",
        "scripts/deny_diff_notes.txt",
        "test/test_some_feature.py",
    ),
)
def test_an_ordinary_path_is_omitted(kept, path: str) -> None:
    assert not kept.keeps(path)


def test_the_kept_set_is_read_from_both_gate_lists(mod, kept) -> None:
    sensitive = (ROOT / GATE_LISTS[0]).read_text(encoding="utf-8")
    surface = (ROOT / GATE_LISTS[1]).read_text(encoding="utf-8")
    assert set(mod.sensitive_globs_from_source(sensitive)) <= set(kept.globs)
    assert set(mod.KEPT_BEYOND_THE_GATE_LISTS) <= set(kept.globs)
    assert kept.pathspecs == mod.surface_from_workflow(surface)
    assert "src/kiro_crew/security/" in kept.pathspecs


@pytest.mark.parametrize(
    ("name", "printed"),
    (
        (b"src/a b.py", b"src/a b.py"),
        (b'src/a"b.py', b'"src/a\\"b.py"'),
        (b"src/a\\b.py", b'"src/a\\\\b.py"'),
        (b"src/a\tb.py", b'"src/a\\tb.py"'),
        (b"src/a\x01b.py", b'"src/a\\001b.py"'),
        ("src/é.py".encode("utf-8"), b'"src/\\303\\251.py"'),
    ),
)
def test_quote_path_spells_a_path_as_git_does(mod, name: bytes, printed: bytes) -> None:
    assert mod.quote_path(name) == printed


# ── every lane runs the builder's base-commit copy ─────────────────────────────


def _steps(workflow: str) -> list[dict]:
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    return [step for job in doc["jobs"].values() for step in job.get("steps") or []]


def _code(run: str) -> list[str]:
    return [ln.strip() for ln in run.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def _diff_step(workflow: str, steps: list[dict] | None = None) -> dict:
    (step,) = [
        s
        for s in (_steps(workflow) if steps is None else steps)
        if str(s.get("name") or "").startswith(LANE_STEPS[workflow])
    ]
    return step


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_each_lane_runs_the_base_commit_copy_of_the_builder(workflow: str) -> None:
    step = _diff_step(workflow)
    side = "fork" if workflow.startswith("fork-") else "same-repo"
    assert (step.get("env") or {}).get("BASE_SHA") == _BASE_SHA_EXPR[side], workflow
    code = _code(step["run"])
    for line in (
        "builder=.github/scripts/review_diff.py",
        'if ! listed="$(git ls-tree --name-only "$BASE_SHA" -- "$builder")"; then',
        'staged="$(mktemp -d "$RUNNER_TEMP/review-diff.XXXXXX")/review_diff.py"',
        'git show "$BASE_SHA:.github/scripts/review_diff.py" > "$staged" \\',
    ):
        assert line in code, (workflow, line)
    (call,) = [ln for ln in code if "python3 " in ln]
    assert call.startswith('&& python3 "$staged" --base-commit "$BASE_SHA" '), (workflow, call)
    assert call.endswith('> "$PATCH" \\'), (workflow, call)


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_a_raw_diff_is_only_the_bootstrap_branch(workflow: str) -> None:
    """The one raw `git diff` a lane keeps runs only when the base has no builder."""
    steps = _steps(workflow)
    step = _diff_step(workflow, steps)
    for other in steps:
        code = _code(other.get("run") or "")
        raw = [i for i, ln in enumerate(code) if ln.startswith("git diff --no-color")]
        if other is not step:
            assert raw == [], (workflow, other.get("name"))
            continue
        assert len(raw) == 1, workflow
        branch = code.index("else")
        assert "is absent on the base commit" in code[branch + 1], workflow
        # Attributes from the base commit where git can, every file as text where not.
        probe = code.index(_ATTR_PROBE, branch)
        pinned = probe + 1
        assert code[pinned].startswith('git --attr-source="$BASE_SHA" diff --no-color ')
        inner_else = code.index("else", pinned)
        assert pinned < inner_else < raw[0] < code.index("fi", raw[0]), workflow
        assert code[raw[0]].endswith(' --text --no-textconv --no-ext-diff > "$PATCH" \\')
        # No line runs a checkout copy of the builder.
        for line in code:
            assert not re.search(r"python3?\s+\S*review_diff\.py", line), (workflow, line)


@pytest.mark.parametrize("workflow", sorted(LANE_STEPS))
def test_every_write_of_the_patch_fails_closed(workflow: str) -> None:
    """A git or builder failure must not leave a truncated patch for the reviewer."""
    code = _code(_diff_step(workflow)["run"])
    writes = [i for i, ln in enumerate(code) if '> "$PATCH"' in ln]
    assert len(writes) == 3, (workflow, writes)  # the builder, then both bootstrap forms
    for i in writes:
        assert code[i].endswith("\\"), (workflow, code[i])
        assert code[i + 1].startswith("|| {") and code[i + 1].endswith("exit 1; }"), (
            workflow,
            code[i + 1],
        )


@pytest.mark.parametrize("workflow", CAPPED_LANES)
def test_a_capped_lane_caps_the_builders_output(workflow: str) -> None:
    code = _code(_diff_step(workflow)["run"])
    call = next(i for i, ln in enumerate(code) if ln.startswith('&& python3 "$staged"'))
    cap = next(i for i, ln in enumerate(code) if "-gt 1000000 ]" in ln)
    assert call < cap, workflow


def test_no_other_workflow_hands_a_reviewer_a_raw_diff() -> None:
    writers = {
        path.name
        for path in WORKFLOWS.glob("*.yml")
        for step in _steps(path.name)
        for line in _code(step.get("run") or "")
        if "git diff --no-color" in line and '> "$PATCH"' in line
    }
    assert writers == set(LANE_STEPS) | RAW_DIFF_WORKFLOWS


def test_the_gpt_reviewer_reads_the_prefetched_file() -> None:
    """The GPT reviewer has a shell, so the shared prompt names the file to start from."""
    assert ".review-diff/pr.diff" in GPT_REPO_CONTEXT.read_text(encoding="utf-8")
    code = _code(_diff_step("codex-review.yml")["run"])
    assert code.index("rm -rf .review-diff") < code.index("PATCH=.review-diff/pr.diff")
    names = [str(s.get("name") or s.get("uses") or "") for s in _steps("codex-review.yml")]
    prefetch = names.index(LANE_STEPS["codex-review.yml"])
    assert prefetch < next(i for i, n in enumerate(names) if "configure-aws-credentials" in n)
    assert prefetch < names.index("GPT 6.1 review (discovery pass)")


# ── Security Scope builds the diff in a job that holds no credential ───────────


def _jobs(workflow: str) -> dict:
    return yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]


def _pins(action: str, besides: str) -> set[str]:
    """The `uses:` pins of `action` in every workflow other than `besides`."""
    return {
        str(step.get("uses"))
        for path in WORKFLOWS.glob("*.yml")
        if path.name != besides
        for step in _steps(path.name)
        if str(step.get("uses") or "").startswith(f"{action}@")
    }


def test_the_scope_diff_job_holds_nothing_worth_reaching() -> None:
    jobs = _jobs(SCOPE_LANE)
    diff = jobs["diff"]
    assert diff["permissions"] == {"contents": "read"}
    assert "id-token" not in yaml.safe_dump(diff)
    assert diff["runs-on"] == jobs["validate"]["runs-on"]
    # A failed build must not red a run that never reads the diff.
    assert diff["continue-on-error"] is True
    (checkout,) = [s for s in diff["steps"] if "actions/checkout@" in str(s.get("uses") or "")]
    assert checkout["with"]["ref"] == _BASE_SHA_EXPR["same-repo"]
    assert checkout["with"]["persist-credentials"] is False
    (upload,) = [s for s in diff["steps"] if "actions/upload-artifact@" in str(s.get("uses"))]
    assert upload["with"]["name"] == SCOPE_ARTIFACT
    # Only a finished build uploads; a failed one leaves generate nothing to read.
    assert _diff_step(SCOPE_LANE)["id"] == "build"
    assert upload["if"] == "steps.build.outcome == 'success'"
    assert upload["with"]["path"] == "${{ runner.temp }}/authentic.patch"
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", upload["uses"])
    assert upload["uses"] in _pins("actions/upload-artifact", SCOPE_LANE)
    code = _code(_diff_step(SCOPE_LANE)["run"])
    (call,) = [ln for ln in code if "python3 " in ln]
    assert '"$diff_base...$HEAD_SHA" > "$PATCH"' in call


def test_generate_reads_only_the_diff_the_diff_job_built() -> None:
    generate = _jobs(SCOPE_LANE)["generate"]
    assert generate["needs"] == "diff"
    # Skipped on a fork or Dependabot PR, or failed: generate still resolves the
    # scope and the override, as it does with nothing upstream.
    assert generate["if"] == "${{ !cancelled() }}"
    steps = generate["steps"]
    code = [ln for s in steps for ln in _code(s.get("run") or "")]
    assert [ln for ln in code if "git diff --no-color" in ln or "review_diff" in ln] == []
    (download,) = [
        s
        for s in steps
        if "actions/download-artifact@" in str(s.get("uses") or "")
        and (s.get("with") or {}).get("name") == SCOPE_ARTIFACT
    ]
    assert download["with"]["path"] == "${{ runner.temp }}"
    assert re.fullmatch(r"actions/download-artifact@[0-9a-f]{40}", download["uses"])
    assert download["uses"] in _pins("actions/download-artifact", SCOPE_LANE)
    for gate in (
        "steps.scope.outputs.in_scope == 'true'",
        "github.actor != 'dependabot[bot]'",
        "steps.human_override.outputs.active != 'true'",
    ):
        assert gate in download["if"], gate
    (check,) = [s for s in steps if s.get("name") == "Refuse an oversized or empty diff"]
    assert check["if"] == download["if"]
    assert check["env"]["PATCH"] == "${{ runner.temp }}/authentic.patch"
    check_code = _code(check["run"])
    assert any("-gt 1000000 ]" in ln for ln in check_code)
    assert 'if [ ! -s "$PATCH" ]; then' in check_code
    names = [str(s.get("name") or s.get("uses") or "") for s in steps]
    creds = next(i for i, n in enumerate(names) if "configure-aws-credentials" in n)
    assert names.index(download["name"]) < names.index(check["name"]) < creds


@_real_git
def test_the_scope_lane_reads_a_rebased_branch_from_its_base_branch(tmp_path: Path) -> None:
    """A stale event `base.sha` puts no base-branch commit in the scope or the patch.

    The event's `base.sha` can be older than the commit a rebased branch sits on, and
    a three-dot range from it names every base commit in between as this change.
    Here one of those touched the security surface, which would put a docs-only pull
    request in scope and hand the reviewer a file it never changed.
    """
    origin = _Repo(tmp_path / "origin")
    stale = origin.commit({".github/scripts/review_diff.py": BUILDER.read_text(encoding="utf-8")})
    origin.commit({"src/kiro_crew/security/landed_on_main.py": "landed = 1\n"})
    origin.git("switch", "-q", "-c", "topic")
    head = origin.commit({"docs/rebased.md": "rebased\n"})
    # The lane's base checkout: every branch fetched, the event's base.sha checked out.
    work = tmp_path / "work"
    origin.git("clone", "-q", str(origin.path), str(work))
    origin.git("-C", str(work), "checkout", "-q", "--detach", stale)
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    patch = tmp_path / "authentic.patch"
    env = {
        **origin.env,
        # The step's bare `python3` must reach a real interpreter, not a version-manager shim.
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "BASE_SHA": stale,
        "BASE_REF": "main",
        "HEAD_SHA": head,
        "FORCED": "false",
        "GITHUB_OUTPUT": str(output),
        "PATCH": str(patch),
        "RUNNER_TEMP": str(tmp_path),
    }
    scope = next(s for s in _steps(SCOPE_LANE) if s.get("name") == "Resolve review scope")
    steps = (_diff_step(SCOPE_LANE), scope)
    for step in steps:
        res = subprocess.run(
            ["bash", "-c", str(step["run"])],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        assert res.returncode == 0, (step["name"], res.stdout, res.stderr)
    assert output.read_text(encoding="utf-8").splitlines() == ["in_scope=false"]
    headers = [s.split("\n", 1)[0] for s in _sections(patch.read_text(encoding="utf-8"))]
    assert headers == ["diff --git a/docs/rebased.md b/docs/rebased.md"]
    # One range start for both, so the scope cannot skip what the patch shows.
    starts = [[ln for ln in _code(s["run"]) if ln.startswith("diff_base=")] for s in steps]
    assert len(starts[0]) == 1 and starts[0] == starts[1], starts
