"""Tests for the kirocrew-prepare-pr project-profile mechanism.

Covers:
  * resolve_profile.py resolution order (config / kirocrew markers /
    auto-detect / generic) and the bundled KiroCrew profile contents.
  * pr_status.py readiness-context override (flag / env / default) and the
    positional-argument stripping that makes it work.

The scripts live under the packaged builtin skill and are NOT importable as a
package, so we load them by path with importlib. Everything here is stdlib.
"""

import configparser
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = (
    REPO_ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
)
SCRIPTS_DIR = SKILL_DIR / "scripts"
PROFILES_DIR = SKILL_DIR / "profiles"

# The one type-check spelling every caller must agree on. `website/tsconfig.json`
# is `files: []` + references, so the project has to be named; and it is named
# with `-p`, not `-b`, because tsconfig.app.json carries an incremental cache
# that build mode's own-inputs-only staleness check would wrongly trust across a
# dependency change. See test_floor_typechecks_the_way_ci_does.
TSC_APP_PROJECT = "tsc -p tsconfig.app.json"


def _load(module_name, filename):
    return load_skill_script(module_name, SCRIPTS_DIR / filename)


resolve_profile = _load("_pp_resolve_profile", "resolve_profile.py")
pr_status = _load("_pp_pr_status", "pr_status.py")


#: Confines every real git in the resolver tests -- the fixture's and the
#: script's -- to the scratch repository: the operator's global and system
#: config are pointed away (a ``commit.gpgsign``, ``init.templateDir`` or
#: ``core.hooksPath`` there would reach the fixture's own ``git init``/``commit``),
#: and an inherited ``GIT_DIR`` cannot redirect ``-C <repo>`` elsewhere.
_HERMETIC_GIT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")


def _hermetic_git(monkeypatch) -> dict[str, str]:
    """Pin the containment above into this process (read by the script's own git)
    and return a copy for a child the test spawns directly."""
    for name in _GIT_LOCATION_VARS:
        monkeypatch.delenv(name, raising=False)
    for name, value in _HERMETIC_GIT.items():
        monkeypatch.setenv(name, value)
    env = dict(os.environ)
    env.update(git_maintenance_off_entries(env))
    return env


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
    )


def _seed_repo(repo: Path) -> None:
    """A repository at *repo* with an identity, ready for the test's own commit."""
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")


# resolve_profile.py
def test_generic_fallback_on_empty_repo(tmp_path):
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "generic"
    assert prof["setup"] == []
    assert prof["gates"] == []
    assert prof["reviewers"] == []
    assert prof["readiness"] == {"status_context": None, "defer_label": None}
    assert prof["single_commit"] is False


def test_profile_is_loaded_from_base_ref_not_worktree(tmp_path, monkeypatch):
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)
    profile = tmp_path / ".prepare-pr.toml"
    profile.write_text("[project]\nsingle_commit = true\n")
    _git(tmp_path, "add", ".prepare-pr.toml")
    _git(tmp_path, "commit", "-qm", "base")
    profile.write_text("[project]\nsingle_commit = false\n")

    resolved = resolve_profile.resolve(str(tmp_path), base_ref="HEAD")

    assert resolved["source"] == "config"
    assert resolved["single_commit"] is True


def test_branch_only_profile_is_ignored_when_base_has_none(tmp_path, monkeypatch):
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)
    (tmp_path / "README.md").write_text("base\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-qm", "base")
    (tmp_path / ".prepare-pr.toml").write_text("[project]\nsingle_commit = true\n")

    resolved = resolve_profile.resolve(str(tmp_path), base_ref="HEAD")

    assert resolved["source"] == "generic"
    assert resolved["single_commit"] is False


def test_branch_deleting_a_review_workflow_cannot_drop_the_lane(tmp_path, monkeypatch):
    """Auto-detection is pinned to the base ref too: deleting a review workflow
    in the checkout must not remove that reviewer from the resolved profile."""
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "codex-review.yml").write_text("name: review\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    (wf / "codex-review.yml").unlink()

    resolved = resolve_profile.resolve(str(tmp_path), base_ref="HEAD")

    assert resolved["source"] == "auto-detect"
    assert [r["name"] for r in resolved["reviewers"]] == ["codex-review"]
    assert resolved["reviewers"][0]["contract"] == ".github/workflows/codex-review.yml"


def test_unresolvable_base_ref_is_a_hard_error(tmp_path, monkeypatch):
    """A base ref that names nothing must fail loudly, never silently hand
    resolution back to the branch checkout."""
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)
    (tmp_path / "README.md").write_text("base\n")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-qm", "base")

    with pytest.raises(RuntimeError, match="cannot resolve base ref"):
        resolve_profile.resolve(str(tmp_path), base_ref="no-such-ref")


def test_cli_without_base_ref_pins_to_the_remote_default_branch(tmp_path, monkeypatch):
    """The documented no-argument invocation must not read reviewer authority
    from the branch checkout when a remote base exists to pin to."""
    env = _hermetic_git(monkeypatch)
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _seed_repo(upstream)
    (upstream / ".prepare-pr.toml").write_text("[project]\nsingle_commit = true\n")
    _git(upstream, "add", ".prepare-pr.toml")
    _git(upstream, "commit", "-qm", "base")
    clone = tmp_path / "clone"
    # ``--no-local`` forces the ordinary pack-transfer path instead of git's
    # same-filesystem clone optimization, which hardlinks/copies pack files into
    # ``clone/.git/objects/pack/`` via a ``.tmp-*-pack`` staging file. On a
    # shared CI runner's ``/tmp`` that cross-directory copy raced a basetemp
    # reaper and failed ``git clone`` with exit 128 ("failed to copy file to
    # '.../.tmp-*-pack': No such file or directory"), flaking this test. The
    # transfer path builds the object store in place and does not do that copy.
    _git(tmp_path, "clone", "-q", "--no-local", str(upstream), str(clone))
    (clone / ".prepare-pr.toml").write_text("[project]\nsingle_commit = false\n")

    # The script as a process, from the clone it is handed rather than from
    # pytest's CWD: its git must find only the fixture.
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "resolve_profile.py"), str(clone)],
        cwd=clone,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )

    assert json.loads(proc.stdout)["single_commit"] is True


def test_the_default_base_ref_names_the_remote_in_full(tmp_path, monkeypatch):
    """A short ``origin/main`` reads a local branch of that name first, and beside
    one, git's ``--short`` record of ``refs/remotes/origin/HEAD`` turns into
    ``remotes/origin/main``. Both answers are the full remote ref."""
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(tmp_path, "branch", "origin/main", "HEAD")

    assert resolve_profile.default_base_ref(str(tmp_path)) == "refs/remotes/origin/main"

    _git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    assert resolve_profile.default_base_ref(str(tmp_path)) == "refs/remotes/origin/main"


def test_autodetect_python_stack(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "auto-detect"
    assert prof["setup"] == []
    assert "python -m pytest -q" in prof["gates"]


def test_autodetect_package_json_only_declared_scripts(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts": {"build": "vite build"}}')
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "auto-detect"
    assert "npm run build" in prof["gates"]
    assert "npm test" not in prof["gates"]  # no test script -> no test gate


def test_autodetect_package_json_no_scripts_emits_no_npm_gate(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "x"}')
    prof = resolve_profile.resolve(str(tmp_path))
    assert all(not g.startswith("npm") for g in prof["gates"])


def test_autodetect_reviewers_from_workflows(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "codex-review.yml").write_text("name: codex\n")
    (tmp_path / "go.mod").write_text("module x\n")
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "auto-detect"
    names = [r["name"] for r in prof["reviewers"]]
    assert "codex-review" in names
    assert prof["reviewers"][0]["contract"].endswith("codex-review.yml")


def test_kirocrew_markers_load_bundled_profile(tmp_path):
    (tmp_path / "AUTOSDE.yaml").write_text("rules: []\n")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "codex-review.yml").write_text("name: codex\n")
    (wf / "claude-review.yml").write_text("name: claude\n")
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "kirocrew"
    assert prof["single_commit"] is True
    assert prof["base_branch"] == "main"
    assert prof["setup"] == [
        "(cd website && node ./node_modules/playwright/cli.js install chromium)",
        "(cd website/electron && { [ -d node_modules ] || ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci --no-audit --no-fund; })",
    ]
    assert all("playwright install" not in gate for gate in prof["gates"])
    assert prof["readiness"]["status_context"] == "PR Readiness"
    models = {r["name"]: r["model"] for r in prof["reviewers"]}
    assert models["gpt"] == "gpt-6.2-astra"
    assert models["opus"] == "claude-opus-5.5"


def test_opus_profile_model_matches_the_ci_workflow():
    """The local reviewer must mirror the model CI actually runs.

    kirocrew-prepare-pr's whole value is that local-green predicts server-green. When the
    profile pinned claude-opus-5 while claude-review.yml had moved to
    opus-4-8, the local gate was reviewing with a different model than the gate
    it claims to mirror. This test fails the next time they diverge.

    The ids differ by namespace on purpose -- CI uses the Bedrock regional
    inference profile (`us.anthropic.claude-opus-4-8`), the local harness uses
    the kiro-cli id (`claude-opus-4.8`) -- so compare the normalized version.
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "claude-review.yml").read_text(
        encoding="utf-8"
    )
    # Match the real claude_args entry -- a line whose content IS the flag --
    # not the prose mention of "--model below" in the comment above the job.
    ci_models = re.findall(r"(?m)^\s*--model\s+(\S+)\s*$", workflow)
    assert ci_models, "could not find the --model argument in claude-review.yml"
    # The lane runs two stages (discovery, then validation), so there is one
    # --model per stage. They must agree with each other -- a lane that
    # discovers with one model and validates with another has no single model
    # for the local gate to mirror -- and that one value must match the profile.
    assert (
        len(set(ci_models)) == 1
    ), f"claude-review.yml's stages disagree on the model: {ci_models}"
    ci_model = ci_models[0]

    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    local_model = next(r["model"] for r in data["reviewers"] if r["name"] == "opus")

    def _normalize(model_id: str) -> str:
        # us.anthropic.claude-opus-4-8 -> claude-opus-4.8
        tail = model_id.rsplit(".", 1)[-1] if "anthropic." in model_id else model_id
        return re.sub(r"-(\d)-(\d)$", r"-\1.\2", tail)

    assert _normalize(ci_model) == _normalize(local_model), (
        f"kirocrew-prepare-pr opus reviewer ({local_model}) no longer mirrors "
        f"claude-review.yml ({ci_model})"
    )


def test_charter_budgets_match_the_ci_workflows():
    """The budget numbers restated in the fallback charters must match the workflows.

    The charter hand-copies CI's budgets, and a hand copy drifts, so pin the
    wording rather than trusting prose to be kept in sync. The Opus lane
    carries a numeric cap; the GPT lane's budget is report-ALL (a numeric cap
    lets a reviewer hold findings back for a later round), so its charter must
    NOT restate a numeric cap.
    """
    skill = (SKILL_DIR / "references" / "fallback-charters.md").read_text(encoding="utf-8")

    # The Opus lane's budgets live with the contract that applies them -- the
    # validation prompt -- not in the workflow that merely invokes it.
    opus_contract = REPO_ROOT / ".github" / "review-prompts" / "opus-validate.md"
    claude = opus_contract.read_text(encoding="utf-8")
    opus_match = re.search(r"At most (\d+) BLOCKING", claude)
    assert opus_match, f"no BLOCKING budget in {opus_contract.name}"
    opus_blocking = opus_match.group(1)

    assert f"≤{opus_blocking} BLOCKING" in skill, (
        "the opus charter's budget no longer matches the validation prompt "
        f"({opus_blocking} BLOCKING)"
    )
    assert "advisory FINDING" not in claude, "the soft tier is gone from the opus prompt"

    # The GPT lane's budget lives with the contract that applies it -- the
    # shared review-core prompt -- not in the workflow that splices it.
    gpt_contract = (REPO_ROOT / ".github" / "review-prompts" / "gpt-review-core.md").read_text(
        encoding="utf-8"
    )
    assert "BUDGET: report ALL defects that genuinely pass the BLOCK BAR" in gpt_contract, (
        "gpt-review-core.md's BUDGET is expected to be report-ALL; if a numeric "
        "cap returned, restore the numeric charter assertions here"
    )
    assert re.search(r"BUDGET: at most \d+ BLOCKING", gpt_contract) is None
    assert "report-ALL" in skill, (
        "the gpt charter's budget no longer matches codex-review.yml "
        "(expected the report-ALL wording)"
    )
    assert re.search(r"≤\d+ BLOCKING\*\* budget", skill) is None, (
        "the gpt charter still restates a numeric BLOCKING cap that "
        "codex-review.yml no longer has"
    )


def _ci_workflow_run_text() -> str:
    """Every blocking CI workflow, with comment-only lines removed.

    Every scan here matches a COMMAND, never a comment. ci.yml explains in
    prose why the Type check step spells out `tsc -p tsconfig.app.json` and not
    `npm run typecheck`, so a naive grep for `npm run <script>` finds a script CI
    deliberately does NOT run -- the same trap as reading a ratchet number out of
    a comment.

    Both blocking workflows are read, not just ci.yml. The cheap lint gates now
    live in fast-gate.yml and ci.yml blocks on it through `await-fast-gate`, so a
    gate in either one is a gate CI enforces and the floor must mirror. Reading
    ci.yml alone silently dropped eleven jobs' worth of gates out of this scan's
    view, which is the exact rot this test exists to catch.
    """
    parts = []
    for name in ("ci.yml", "fast-gate.yml"):
        text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        parts.append(
            "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        )
    return "\n".join(parts)


def test_gate_python_floor_matches_project_metadata():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    config = configparser.ConfigParser()
    config.read(REPO_ROOT / "setup.cfg", encoding="utf-8")
    assert project["project"]["requires-python"] == ">=3.12"
    assert config["options"]["python_requires"] == ">=3.12"


@pytest.mark.parametrize("version", [(3, 9, 0), (3, 10, 20), (3, 11, 15), (3, 12, 0), (3, 13, 0)])
def test_first_floor_gate_checks_and_reports_python(version, tmp_path):
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    argv = shlex.split(data["gates"][0])
    assert argv[:2] == ["python3", "-c"] and len(argv) == 3
    reported_version = ".".join(map(str, version))
    prelude = (
        f"import sys; sys.version_info = {version!r}; "
        f"sys.version = {reported_version!r}; sys.executable = 'fixture-python'; "
    )
    result = subprocess.run(
        [sys.executable, "-c", prelude + argv[2]],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    assert reported_version in result.stdout
    assert "executable: fixture-python" in result.stdout
    if version >= (3, 12):
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1
        assert "require Python >=3.12" in result.stderr


def test_every_floor_command_names_a_real_target():
    """A floor command naming a missing script fails for the wrong reason.

    The floor is data, so nothing type-checks it: a renamed script or npm
    script turns a gate into a command-not-found, which reads as a defect in
    the branch under review rather than as rot in the floor.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    commands = "\n".join(data["setup"] + data["gates"])

    script_path = r"(?<!\w)(?:\.github/)?scripts/[A-Za-z0-9_.-]+\.(?:py|sh)"
    for rel in sorted(set(re.findall(script_path, commands))):
        assert (REPO_ROOT / rel).is_file(), f"floor references missing script {rel}"

    npm_scripts = set(re.findall(r"\bnpm(?: --prefix \S+)? run ([a-z0-9:-]+)", commands))
    declared = json.loads((REPO_ROOT / "website" / "package.json").read_text(encoding="utf-8"))[
        "scripts"
    ]
    for name in sorted(npm_scripts):
        assert name in declared, f"floor references undeclared npm script {name!r}"


def test_ci_blocking_scans_are_covered_by_the_floor():
    """CI adding a blocking scan must fail this test, not a later PR's review.

    The floor mirrors ci.yml by hand, and the profile ships frozen into every
    install -- so a gate CI gains after release is one an installed copy can
    never learn about. Prose asking the loop to keep them in sync is the same
    unenforced copy this suite already replaced for reviewer budgets and the
    opus model id. Anything CI runs that is deliberately NOT a local gate has
    to be named here with its reason, so the exemption is a decision on the
    record rather than an omission.
    """
    run_text = _ci_workflow_run_text()
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    # Only repeatable verdict-producing gates satisfy the CI floor. A command
    # filed under setup runs once per worktree, so counting it here would let a
    # future blocking CI check disappear from later kirocrew-prepare-pr passes.
    floor = "\n".join(data["gates"])

    # CI-only capability gate: "Require real FAISS edit invalidation regressions"
    # installs an optional native accelerator in an isolated Linux venv and
    # requires all four versioned cases to pass. The local scoped-test gate
    # retains those tests with their declared capability skips; kirocrew-prepare-pr does
    # not provision optional native runtimes, just as it does not grant Linux
    # namespaces or supply the Darwin kernel. Its absence is not FAISS evidence.
    exempt_scripts = {
        # Reads the open main-red issue over the GitHub API on a pull request
        # run and lists what PR CI deselects. It judges no code and its input
        # exists only once CI runs on a pushed head.
        "scripts/ci_main_red_skip.py",
        # Shadow only (`continue-on-error`, pull requests only): fetches the
        # nightly selection bundle over the GitHub API and records what test
        # selection WOULD run, as an artifact for the miss ledger. It judges no
        # code and can fail no build, so by this floor's own rule it is not a
        # gate; its inputs (a run's token and the published bundle) exist only
        # in Actions.
        "scripts/ci_test_selection_step.py",
        # Runs only while the repository variable TEST_SELECTION is `enforce`:
        # `decide` turns the run's event, labels and uploaded verdict into the
        # `changes` job's selection outputs and exits 0 whatever it reads, and
        # `list` prints which tests a shard runs. It chooses a scope and judges
        # no code; its inputs (the variable and the verdict artifact) exist only
        # in Actions.
        "scripts/ci_test_selection_enforce.py",
        # Chooses WHICH tests to run for the changed surface; not itself a gate.
        "scripts/ci-surface-tests.py",
        # Prints what a Windows shard's retry did (`summary`) from the record
        # that shard wrote. It judges no code and returns 0 whatever it reads;
        # the record exists only on a runner.
        "scripts/ci_shard_retry.py",
        # Decides whether a pull request is docs-only, and so which lanes run
        # and which tests read the changed docs; not itself a gate.
        "scripts/docs_only.py",
        # Linux-only E2E orchestration, not a static scan: boots isolated
        # gateways and browsers after CI provisions its namespace capability.
        # Keep real E2E proof in CI, not in the repeated local scan floor.
        "scripts/ci_e2e_parallel.py",
        # Generates the manifest. verify_vendor_manifest.py is the checker, and
        # that one is in the floor.
        "scripts/vendor_manifest.sh",
        # Resolves the diff base inside Actions (it lives under .github/scripts).
        # The floor resolves the same base with `git merge-base` inline.
        "scripts/resolve-i18n-base.sh",
        # Polls the GitHub API for the Fast Gate run's verdict on the commit
        # under test (it lives under .github/scripts). It produces no verdict of
        # its own -- it reads another workflow's result over the network -- so it
        # is a CI orchestration barrier, not a pre-push static gate; the floor
        # cannot poll Actions for a run that only exists once CI starts.
        "scripts/await-fast-gate.sh",
        # Runs await-fast-gate.sh as a probe on a push to main and, on its proof
        # that the commit's Fast Gate run was evicted, cancels that CI run (it
        # lives under .github/scripts). Network orchestration with no verdict of
        # its own, for the same reason as the barrier it probes.
        "scripts/cancel-superseded-run.sh",
        # Reads the AI review lanes' check-runs for the pull request head over
        # the GitHub API and holds ci.yml's heavy jobs on a published BLOCK (it
        # lives under .github/scripts). It judges no code and its input exists
        # only once the review workflows have run on a pushed head.
        "scripts/ai-block-hold.sh",
        # Decides whether ci.yml's Backend Lint needs to run, from the event name
        # and the merge commit GitHub checks out for a pull request (it lives
        # under .github/scripts). It judges no code, and its input, that merge
        # commit, exists only once the pull_request event fires.
        "scripts/backend_lint_scope.py",
        # Computes which test_*.py files a non-leaf PR added or modified (via git
        # diff against base.sha from the pull_request event payload). The scope
        # depends on the PR base commit, which only exists once the PR event
        # fires; there is no pre-push analogue.
        "scripts/new_test_stability_scope.py",
        # Installs the built Linux packages in Ubuntu and Amazon Linux containers.
        # It needs docker AND a completed electron-builder run, so it cannot be a
        # pre-push gate: the floor would then demand a ~10-minute desktop build
        # from every contributor whose diff happens to touch packaging.
        "scripts/smoke-linux-packages.sh",
        # Invoked BY packaging/build-desktop.sh to write the beacon provenance
        # module, never standalone. Gating on it would gate on the build script.
        "scripts/stamp-distribution.sh",
        # Optional synthetic Qwen measurement, not a blocking score gate. The
        # bounded CI step records unavailable evidence on failure; local
        # kirocrew-prepare-pr must not download a model or claim a calibration score.
        "scripts/ci-member-memory-benchmark.py",
        # Reports Python advisories against a baseline and cannot fail a build on
        # what it finds, so by this floor's own rule -- only repeatable
        # verdict-producing gates belong here -- it is not a floor gate. It also
        # queries an advisory database over the network, so putting it in the
        # pre-push floor would make every contributor's push depend on that
        # service being up in order to print a number nobody is blocked on.
        "scripts/check_python_audit.py",
        # Reports route coverage from the dumps the Linux-only `integration` job
        # writes while booting real gateways in-process; it has no verdict
        # without that run, and kirocrew-prepare-pr does not boot gateways in its
        # repeated static floor -- the layer's proof stays in CI, like E2E.
        "scripts/check_integration_route_coverage.py",
        # Lives under .github/scripts. It runs the same `gen:ui -- --check` the
        # floor already runs, and only adds a second run on the PR's base
        # (`base.sha` from the Actions event) to tell a PR that caused a stale
        # index from one that inherited it. The floor has no event and no base
        # to compare, so the local verdict is the plain check it already holds.
        "scripts/ui_index_freshness.py",
        # Warn-only report (`continue-on-error` in fast-gate.yml) that runs the
        # test files a pull request adds or changes with KIROCREW_NET_STRICT=1.
        # It produces no verdict that can fail a build, so by this floor's own
        # rule it is not a gate; a contributor runs the same check locally with
        # `KIROCREW_NET_STRICT=1 pytest <the test files>`.
        "scripts/net_strict_changed.py",
    }

    invoked = set(re.findall(r"\bscripts/[A-Za-z0-9_.-]+\.(?:py|sh)", run_text))
    # The scan must actually see the gates that live in fast-gate.yml. If a
    # rename or a further workflow split drops them out of `run_text`, every
    # assertion below passes by measuring nothing -- green because it looked at
    # an empty set, which is indistinguishable from green because the floor is
    # complete. Name a few of the moved gates outright so that silence fails.
    moved_to_fast_gate = {
        "scripts/verify_vendor_manifest.py",
        "scripts/check_brand_name.py",
        "scripts/docs_lint.py",
    }
    assert moved_to_fast_gate <= invoked, (
        "these gates are no longer visible to this scan: "
        f"{sorted(moved_to_fast_gate - invoked)}. They ran in ci.yml, then moved to "
        "fast-gate.yml; if they have moved again, add that workflow to "
        "_ci_workflow_run_text() -- otherwise this test silently stops checking the "
        "floor against them."
    )

    missing = sorted(s for s in invoked - exempt_scripts if s not in floor)
    assert not missing, (
        "ci.yml/fast-gate.yml run these scripts but the kirocrew-prepare-pr floor does not: "
        f"{missing}. Add them to profiles/kirocrew.json gates[] in their "
        "CI-exact form, or exempt them here with a reason."
    )

    npm_invoked = set(re.findall(r"\bnpm run ([a-z0-9:-]+)", run_text))
    npm_missing = sorted(n for n in npm_invoked if f"run {n}" not in floor)
    assert not npm_missing, f"ci.yml runs these npm scripts but the floor does not: {npm_missing}"

    # A blocking step can also be a bare binary -- `cfn-lint`, `mypy`, `flake8`
    # -- which neither scan above can see. Enumerating the TOOL NAMES keeps that
    # class visible: a tool CI starts using is either a gate or an exemption,
    # and this fails until someone decides which.
    exempt_tools = {
        # Environment setup, not gates.
        "pip": "installs the pinned lint tool",
        "uv": "resolves/installs dependencies",
        "sudo": "privileged provisioning -- belongs in manual host setup",
        # Wrappers whose payload is already covered by another assertion.
        "bash": "an interpreter prefix -- the payload is the .sh path, covered by "
        "the script scan above",
        "npm": "covered by the npm-script scan above",
        "npx": "covered by the npm-script scan and the tsc/eslint assertions",
        "python": "covered by the scripts/ scan and the scoped-test gate, which "
        "runs pytest (or falls back to the full suite)",
        "python3": "covered by the scripts/ scan and the scoped-test gate, which "
        "runs pytest (or falls back to the full suite)",
        "unshare": "namespace wrapper around the backend test gate",
        "jj": "checks the jj that test/test_jj_repo.py's real-jj tests need runs; setup, not a gate",
        # node runs two kinds of step: the diagnostic blob-reconcile step in
        # frontend-coverage-merge (always exits 0, never a gate) and the
        # bundle-size gate. The latter IS a gate and is carried in gates[]
        # (analyze-mode build + scripts/check-bundle-size.mjs); this exemption
        # covers only the diagnostic step. A future gating node step must be
        # added to gates[] by hand -- the tool scan cannot see through this
        # exemption, so keep the reason accurate.
        "node": "diagnostic blob-reconcile step; the gating bundle-size step is in gates[]",
        # The Native Redaction Gate job's `cargo test` covers only the optional
        # native/kc_native crate, and a contributor host need not have a Rust
        # toolchain; the job's pytest half runs through the python exemption.
        "cargo": "unit tests of the optional native/kc_native crate; no Rust toolchain is required locally",
    }
    # exec replaces the shell; classify its payload, not the shell builtin.
    tools = set(re.findall(r"(?m)^\s*run: (?:exec\s+)?([a-z][a-z0-9_-]+) ", run_text))
    tool_missing = sorted(
        t for t in tools - set(exempt_tools) if not re.search(rf"\b{re.escape(t)}\b", floor)
    )
    assert not tool_missing, (
        f"ci.yml runs these tools but the floor does not: {tool_missing}. "
        "Add each to profiles/kirocrew.json gates[] in its CI-exact form, or "
        "add it to exempt_tools here with the reason it is not a local gate."
    )


@pytest.mark.parametrize(
    "command, missing",
    [
        ("exec uncovered-static-check --verify", "uncovered-static-check"),
        ("exec python scripts/check_uncovered_static.py", "scripts/check_uncovered_static.py"),
    ],
)
def test_floor_still_rejects_uncovered_scans_behind_exec(monkeypatch, command, missing):
    run_text = _ci_workflow_run_text() + f"\n    run: {command}\n"
    monkeypatch.setattr(sys.modules[__name__], "_ci_workflow_run_text", lambda: run_text)
    with pytest.raises(AssertionError, match=re.escape(missing)):
        test_ci_blocking_scans_are_covered_by_the_floor()


def test_test_gates_are_diff_scoped_and_carry_a_base_ref():
    """The test gates must be diff-aware, and that means a base ref is mandatory.

    A diff-aware gate whose base ref is missing cannot know which surface the
    change touches, so it would reduce the wrong suite -- a sibling of the
    "no-op that always passes" failure `references/gate-floor.md` calls worse
    than a missing gate. The runner fails closed on an empty base, so the floor's
    job is to always supply one.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    gates = data["gates"]

    for surface in ("backend", "frontend"):
        entries = [g for g in gates if f"run_scoped_tests.py --surface {surface}" in g]
        assert len(entries) == 1, f"expected exactly one {surface} test gate, got {entries}"
        entry = entries[0]
        assert "SCOPED_TESTS_BASE_REF=" in entry, (
            f"the {surface} test gate must pass SCOPED_TESTS_BASE_REF; without it "
            "the runner cannot know which surface the diff touches"
        )
        # Resolve-then-use, so an unresolvable base returns nonzero instead of
        # inlining an empty substitution and reducing on nothing.
        assert entry.startswith(
            'BASE="$(git merge-base HEAD refs/remotes/origin/main)" &&'
        ), f"the {surface} test gate must resolve the base first and short-circuit"

    assert "python3 scripts/run_scoped_tests.py --test" in gates, (
        "the runner's self-test must sit ahead of its scans -- a PR that changes "
        "the reducer has to fail the self-test, not silently reduce"
    )


def test_the_backend_test_gate_runs_the_whole_tree_guards():
    """The floor is the run before a push, so its backend gate runs the whole-tree tier.

    A guard over the whole source tree names no changed file, so the related set never
    reaches it, and without the tier a branch passes every floor gate and then fails
    such a guard in CI (`test_channel_turn_structure.py` pins the names code outside
    the messaging pipeline imports from it).
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    entries = [g for g in data["gates"] if "run_scoped_tests.py --surface backend" in g]
    assert len(entries) == 1, entries
    assert entries[0].endswith("run_scoped_tests.py --surface backend --tree-scans"), entries[0]


def test_the_floor_runs_fast_gates_source_only_ratchets_as_ci_lists_them():
    """Fast Gate's Static Ratchet Gate is a minute of source-only tests, so the floor runs it.

    The related-test runner selects these files only when a diff names their
    subject, so a change that adds a redactor call site passed every floor gate
    and then went red on `test_security_posture.py` in CI. The list is read from
    the workflow, so a ratchet CI adds there fails here until the floor runs it too.
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "fast-gate.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Run the source-only ratchets", 1)[1].split("\n\n", 1)[0]
    ci_files = re.findall(r"test/[A-Za-z0-9_]+\.py", step)
    assert ci_files, "fast-gate.yml no longer has the source-only ratchet step"
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    entries = [g for g in data["gates"] if "test/test_security_posture.py" in g]
    assert len(entries) == 1, entries
    assert re.findall(r"test/[A-Za-z0-9_]+\.py", entries[0]) == ci_files
    # Workers go through xdist's knob so the memory budget still clamps them.
    assert "-n auto" in entries[0] and "PYTEST_XDIST_AUTO_NUM_WORKERS" in entries[0]
    # An inherited budget lowers the cap but never raises it past 4.
    assert '[ "$N" -ge 1 ] 2>/dev/null && [ "$N" -le 4 ] || N=4' in entries[0]


def test_the_floor_runs_the_flake_ratchet_and_the_commit_subject_check():
    """Two cheap Fast Gate and PR Hygiene checks run on every pass, not only on some diffs.

    The flake-pattern ratchet finds its own merge-base (`upstream` or `origin`), so
    the gate passes none. The commit-subject check reads the commits since the
    merge-base and the PR title, which is the single commit's subject, and runs the
    base tip's copy of the checker, as PR Hygiene does.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    flake = [g for g in data["gates"] if "test/test_flake_pattern_ratchet.py" in g]
    assert len(flake) == 1 and "FLAKE_RATCHET_BASE" not in flake[0], flake
    # A run that compared nothing is red, as Fast Gate makes it.
    assert "error:flake-pattern ratchet compared nothing:UserWarning" in flake[0], flake
    subject = [g for g in data["gates"] if ".github/scripts/commit_subject_check.py" in g]
    assert len(subject) == 1 and '"$BASE..HEAD"' in subject[0], subject
    assert "PR_TITLE=" in subject[0], subject
    # log.showSignature would add verification lines the checker reads as commits.
    assert subject[0].count("git log ") == subject[0].count("--no-show-signature") == 2
    assert "git show refs/remotes/origin/main:.github/scripts/commit_subject_check.py" in (
        subject[0]
    ), subject


def test_the_frontend_test_gate_runs_the_directory_listing_specs():
    """The floor's frontend gate runs the tree-scan tier, as its backend gate does.

    A spec that lists a directory names no changed file (`settingsConfigKey.test.ts`
    holds every panel under `website/src` to a baseline), so without the tier a panel
    change passes every floor gate and then fails that spec in CI.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    entries = [g for g in data["gates"] if "run_scoped_tests.py --surface frontend" in g]
    assert len(entries) == 1, entries
    assert entries[0].endswith("run_scoped_tests.py --surface frontend --tree-scans"), entries[0]


def test_scoped_frontend_gate_keeps_the_lanes_npm_test_used_to_carry():
    """A reduced frontend run must not silently drop jscpd or the Electron specs.

    `npm --prefix website test` ran three things: `pretest` (jscpd), `test:website`
    (vitest) and `test:electron`. The cross-surface path runs only vitest, so the
    other two have to appear as gates in their own right or they vanish from the
    floor without anyone deciding that they should.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    gates = "\n".join(data["gates"])
    for script in ("jscpd", "test:electron"):
        assert f"run {script}" in gates, (
            f"{script!r} was covered transitively by `npm test`; the reduced "
            "frontend gate does not run it, so it needs its own floor entry"
        )


def test_setup_installs_the_electron_shell_packages_its_gate_requires():
    """The Electron gate needs `website/electron/node_modules`, which nothing else installs.

    `npm --prefix website run test:electron` runs `npm test` in `website/electron`,
    a package with its own lockfile, and its specs `require("electron")`. `npm ci`
    in `website/` does not install that folder, and CI's Electron jobs run `npm ci`
    in it before `npm test`. Without a setup entry, every fresh worktree fails the
    gate with "Cannot find module 'electron'". The entry installs only when the
    folder has no `node_modules`, so a developer's own install is left alone.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    assert any("run test:electron" in gate for gate in data["gates"])
    installs = [
        command
        for command in data["setup"]
        if "cd website/electron" in command and "npm ci" in command
    ]
    assert (
        len(installs) == 1
    ), "exactly one setup entry must install website/electron for the Electron gate"
    assert (
        "[ -d node_modules ] ||" in installs[0]
    ), "the install must leave an existing node_modules alone"


def test_the_website_install_is_checked_before_the_first_website_gate():
    """A worktree installed before main added a package fails every website gate on
    that import, which reads as a defect in the branch. The install check names the
    real cause, so it has to come first."""
    gates = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))["gates"]
    check = gates.index("python3 scripts/check_website_install.py")
    website_gates = [
        i for i, gate in enumerate(gates) if re.search(r"\bwebsite\b|--surface frontend", gate)
    ]
    assert website_gates and check < min(website_gates)


# A whole-tree scan: CI's surface selector and the related-set checks read every
# test file, about 37 s of CPU alone and 86-90 s on a loaded shard, so the
# suite-wide 120 s is no margin. The tree_scan group gives it that group's 300 s.
@pytest.mark.xdist_group(name="tree_scan_scoped_runner_self_test")
def test_scoped_runner_self_test_passes():
    """The runner's escalations are its whole contract, so CI runs its self-test.

    Its `--test` mode asserts that an unresolvable base fails closed, that every
    hardcoded broad-impact path resolves on disk, that surface ownership treats
    documentation as backend-owned rather than inert, that the cross-surface list
    arrives in each runner's own path space, and that a hostile target cannot
    reach argv as an option. A green suite that never exercises those is not
    evidence.
    """
    script = REPO_ROOT / "scripts" / "run_scoped_tests.py"
    assert script.is_file(), "scripts/run_scoped_tests.py is missing"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), "--test"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, (
        f"run_scoped_tests.py --test failed (rc={proc.returncode}):\n"
        f"{proc.stdout}\n{proc.stderr}"
    )


def test_floor_typechecks_the_way_ci_does():
    """The floor names the app project directly rather than going through an npm
    script, and it names it with `-p`, not `-b`.

    Naming the project is what makes the check real: the root tsconfig is
    `files: []` plus project references, so a bare `tsc --noEmit` there compiles
    an EMPTY program and passes unconditionally. Spelling the command out means
    the floor cannot be changed out from under itself by an edit to
    `package.json` -- the same reason ci.yml's Type check step spells it out too.

    `-p` rather than `-b` because `tsconfig.app.json` carries an incremental
    cache: build mode judges "up to date" from the project's own inputs only, so
    a changed dependency `.d.ts` with an untouched `src/` is reported up to date
    with 0 errors (measured: `-b` 0 errors in 0.3 s where `-p` and a cold run both
    reported 1822). `-p` re-hashes every program file, node_modules included.
    """
    gates = "\n".join(
        json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))["gates"]
    )
    assert (
        TSC_APP_PROJECT in gates
    ), f"the gate floor no longer type-checks with `{TSC_APP_PROJECT}`"
    assert "tsc -b" not in gates, (
        "the floor type-checks in build mode; with the incremental cache in "
        "tsconfig.app.json, `-b` reports a changed dependency `.d.ts` as up to date "
        "without re-checking anything"
    )
    assert "run typecheck" not in gates, (
        "the floor reaches type-checking through an npm script, so a package.json "
        "edit can silently change what this gate runs"
    )


def _shell_words(command: str) -> list[str]:
    """*command* split the way the shell would, so a quoted `npx` stays one word."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def test_profile_runs_website_tools_from_the_locked_install():
    """Each website tool runs from the package `website/package-lock.json` installed.

    In a worktree without `npm ci`, a bare `npx <name>` downloads the newest
    registry package of that name. For `tsc` that is an unrelated package called
    `tsc`, not TypeScript. `npx --no-install` still runs a globally installed
    binary of that name first. Naming the package's own entry point under
    `./node_modules/` is the one form that fails when the locked install is
    missing.
    """
    assert "npx" in _shell_words("(cd website && npx eslint src/)")
    assert "npx" not in _shell_words("grep -oE 'npx eslint' ci.yml")

    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    commands = data["setup"] + data["gates"]
    for command in commands:
        assert "npx" not in _shell_words(command), f"{command!r} lets npx pick the binary"

    locked = json.loads((REPO_ROOT / "website" / "package-lock.json").read_text(encoding="utf-8"))
    referenced = {
        match.group(1)
        for command in commands
        for word in _shell_words(command)
        if (match := re.match(r"\./node_modules/((?:@[^/]+/)?[^/.][^/]*)/", word))
    }
    assert referenced, "found no ./node_modules/ entry point in the profile"
    for package in sorted(referenced):
        assert (
            f"node_modules/{package}" in locked["packages"]
        ), f"the profile runs {package!r}, which website/package-lock.json does not lock"


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="the gate is a POSIX shell command, run with bash",
)
def test_bundle_size_gate_ignores_the_stamp_manifest_an_earlier_build_left(tmp_path):
    """The bundle-size gate never builds from the stamp manifest an earlier build left.

    In the floor, `npm --prefix website run build` runs first and leaves its auto
    stamp manifest in `node_modules/.cache/kc-ui-auto/`. An analyze build that reads
    that copy stamps a bundle CI's Bundle Size Gate never builds, and fails outright
    once a stamped file changes after the earlier build. So the gate has to keep the
    manifest away from its own build, or write a fresh one first.

    The gate must also leave what the earlier build made in working order: a
    source-tree gateway serves `website/dist` live. An analyze build published there
    replaces the whole tree: an unstamped one refuses every auto guide, and a stamped
    one still drops the files only `npm run build` writes, such as
    `vendor/kirocrew-app-sdk.d.ts`. So after the gate, passing or failing, the
    manifest is still there and `website/dist` is unchanged.

    The fake `node` fails the analyze build on the manifest planted here, writes its
    build (a stamp marker and a report) into the `--outDir` it is given, and writes a
    fresh manifest where the generator is asked to (`gen-ui-index.mjs --sites-out`).
    Its checks fail unless they read the report this analyze build wrote. The fake
    `npm` runs the `website/package.json` script it is asked for, because a real
    `npm` would itself run under the fake `node`.
    """
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    gates = [gate for gate in data["gates"] if "vite.js build --mode analyze" in gate]
    assert gates, "the profile has no analyze-build gate"

    def exercise_gate(gate, gate_number):
        gate_name = f"analyze gate {gate_number}: {gate}"
        gate_root = tmp_path / f"gate-{gate_number}"
        gate_root.mkdir()
        npm_scripts = gate_root / "npm-scripts"
        npm_scripts.mkdir()
        package = json.loads((REPO_ROOT / "website" / "package.json").read_text(encoding="utf-8"))
        for name, command in package["scripts"].items():
            (npm_scripts / name).write_text(command, encoding="utf-8")
        calls = gate_root / "node-calls.txt"
        bin_dir = gate_root / "bin"
        bin_dir.mkdir()
        manifest_rel = "node_modules/.cache/kc-ui-auto/sites.json"
        fakes = {
            "node": (
                f'printf "%s\\n" "$*" >> "{calls}"\n'
                'case "$*" in\n'
                '  *"vite.js build"*)\n'
                f"    if grep -qs left-by-an-earlier-build {manifest_rel}; then\n"
                '      echo "the build read the stamp manifest an earlier build left" >&2\n'
                "      exit 1\n"
                "    fi\n"
                '    [ -z "$FAKE_BUILD_FAILS" ] || { echo "the analyze build failed" >&2; exit 1; }\n'
                "    out=dist\n"
                '    while [ "$#" -gt 0 ]; do\n'
                '      [ "$1" = --outDir ] && out="$2"\n'
                "      shift\n"
                "    done\n"
                '    mkdir -p "$out"\n'
                f'    if [ -f {manifest_rel} ]; then echo stamped > "$out/stamp"; else echo unstamped > "$out/stamp"; fi\n'
                '    echo this-analyze-build > "$out/bundle-report.json" ;;\n'
                "  *gen-ui-index.mjs*)\n"
                '    while [ "$#" -gt 0 ]; do\n'
                '      [ "$1" = --sites-out ] && mkdir -p "$(dirname "$2")" && echo "{}" > "$2"\n'
                "      shift\n"
                "    done ;;\n"
                "  *check-bundle-size.mjs*|*check-chunk-cycles.mjs*)\n"
                '    report="${2:-dist/bundle-report.json}"\n'
                '    grep -qs this-analyze-build "$report" || { echo "read $report, not this build\'s report" >&2; exit 1; } ;;\n'
                "esac\n"
            ),
            "npm": (
                f'[ "$1" = run ] && [ -f "{npm_scripts}/$2" ] || {{ echo "unexpected npm $*" >&2; exit 2; }}\n'
                f'exec sh -c "$(cat "{npm_scripts}/$2")"\n'
            ),
        }
        for name, body in fakes.items():
            (bin_dir / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
            (bin_dir / name).chmod(0o755)

        def plant(root):
            website = root / "website"
            manifest = website / manifest_rel
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{"build_digest": "left-by-an-earlier-build"}', encoding="utf-8")
            served = website / "dist"
            served.mkdir()
            (served / "stamp").write_text("stamped\n", encoding="utf-8")
            (served / "bundle-report.json").write_text("an-earlier-build\n", encoding="utf-8")
            return website, manifest, served

        def run(args, cwd, **env):
            return subprocess.run(
                args,
                cwd=cwd,
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    **env,
                },
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=FALLBACK_TIMEOUT_SECS,
            )

        def served_files(served):
            return {
                path.name: path.read_text(encoding="utf-8") for path in sorted(served.iterdir())
            }

        passing = gate_root / "passing"
        website, manifest, served = plant(passing)
        analyze = ["./node_modules/vite/bin/vite.js", "build", "--mode", "analyze"]
        control = run([str(bin_dir / "node"), *analyze], website)
        assert (
            control.returncode == 1
        ), f"{gate_name}: the fake build must fail on the planted manifest"
        calls.unlink()
        before = served_files(served)

        result = run(["bash", "-c", gate], passing)

        assert result.returncode == 0, f"{gate_name}: {result.stderr}"
        called = calls.read_text(encoding="utf-8").splitlines()
        assert "vite.js build --mode analyze" in called[-3], f"{gate_name}: calls were {called!r}"
        assert [call.split()[0] for call in called[-2:]] == [
            "scripts/check-bundle-size.mjs",
            "scripts/check-chunk-cycles.mjs",
        ], f"{gate_name}: calls were {called!r}"
        assert (
            manifest.is_file()
        ), f"{gate_name}: the gate lost the stamp manifest the earlier build left"
        assert (
            served_files(served) == before
        ), f"{gate_name}: the gate wrote its analyze build into the served dist"

        failing = gate_root / "failing"
        website, manifest, served = plant(failing)
        before = served_files(served)

        result = run(["bash", "-c", gate], failing, FAKE_BUILD_FAILS="1")

        assert result.returncode != 0, f"{gate_name}: a failed analyze build must fail the gate"
        assert manifest.is_file(), f"{gate_name}: a failed analyze build lost the stamp manifest"
        assert (
            served_files(served) == before
        ), f"{gate_name}: a failed analyze build changed the served dist"

    for gate_number, gate in enumerate(gates, start=1):
        exercise_gate(gate, gate_number)


def test_typecheck_script_actually_type_checks():
    """`npm run typecheck` must name the app project, or it checks nothing at all.

    `website/tsconfig.json` is a solution-style config -- `{"files": [], "references":
    [...]}`. A bare `tsc --noEmit` there compiles an empty program: measured 0 files
    listed, exit 0 with a genuine type error present in `src/App.tsx`. `npm run
    check` chains this script, so the one command that looks like a pre-push gate
    would pass over the whole tree.

    Nothing else pins the spelling, so without this a revert to `tsc --noEmit`
    restores a gate that is enforced in appearance only, and a revert to `tsc -b`
    restores one that skips a changed dependency (see
    test_floor_typechecks_the_way_ci_does).
    """
    scripts = json.loads((REPO_ROOT / "website" / "package.json").read_text(encoding="utf-8"))[
        "scripts"
    ]
    typecheck = scripts["typecheck"]

    assert TSC_APP_PROJECT in typecheck, (
        f"website `typecheck` script is {typecheck!r}; it must name the app project "
        f"(`{TSC_APP_PROJECT}`) because the root tsconfig has `files: []` and a "
        "bare invocation there type-checks zero files"
    )
    assert "tsc -b" not in typecheck, (
        f"website `typecheck` script is {typecheck!r}; build mode's up-to-date check "
        "ignores dependency changes once tsconfig.app.json has an incremental cache"
    )
    assert "--noEmit" not in typecheck, (
        f"website `typecheck` script is {typecheck!r}; `--noEmit` selects "
        "single-project mode, which compiles an empty program against the "
        "solution-style root tsconfig"
    )


def test_ci_type_check_step_spells_the_type_check_like_the_floor():
    """ci.yml's Type check step and the floor must run the same command.

    The CI-coverage scan above mirrors `scripts/` and `npm run` invocations, but
    the type check is a bare `npx tsc` line, so nothing else notices when one
    side changes spelling. Both sides must name the app project with `-p`; a
    return to `tsc -b` on either side reintroduces the false green that build
    mode's up-to-date check gives a changed dependency once the incremental
    cache exists.
    """
    run_text = _ci_workflow_run_text()
    tsc_lines = [ln.strip() for ln in run_text.splitlines() if "tsc " in ln]
    assert tsc_lines, "no `tsc` command visible in the blocking CI workflows"
    assert any(
        TSC_APP_PROJECT in ln for ln in tsc_lines
    ), f"CI type-checks with {tsc_lines!r}, not `{TSC_APP_PROJECT}`"
    assert not any("tsc -b" in ln for ln in tsc_lines), (
        f"CI type-checks in build mode ({tsc_lines!r}); `-b` trusts the incremental "
        "cache across a dependency change"
    )


def test_named_project_is_the_root_tsconfigs_only_reference():
    """`-p tsconfig.app.json` checks exactly one project; the root must list only it.

    `tsc -b` on the solution root followed every reference. `-p` does not, so if
    a second project is ever added to `website/tsconfig.json` every caller here
    (package.json build/typecheck, ci.yml, the kirocrew-prepare-pr floor) would skip it
    without any of them failing. This test turns that silent skip into a
    decision: extend the callers, or go back to a spelling that follows
    references and re-examine the cache.
    """
    root = json.loads((REPO_ROOT / "website" / "tsconfig.json").read_text(encoding="utf-8"))
    assert root.get("files") == [], "root tsconfig is expected to be solution-style"
    refs = [r["path"].lstrip("./") for r in root.get("references", [])]
    assert refs == ["tsconfig.app.json"], (
        f"website/tsconfig.json references {refs!r}; every `{TSC_APP_PROJECT}` caller "
        "checks only tsconfig.app.json, so a new reference is a project no gate sees"
    )


def _decide(**kw):
    base = dict(
        state="OPEN",
        mergeable="MERGEABLE",
        merge_state="CLEAN",
        decision="APPROVED",
        draft=False,
        readiness_kind="pass",
        n_running=0,
        n_fail=0,
        n_checks=50,
        readiness_context="PR Readiness",
    )
    base.update(kw)
    return pr_status.decide(**base)


def test_conflict_outranks_in_flight_checks():
    """A conflicted PR must report 20 even with checks still running.

    This is the indefinite-stall bug: a conflicted PR dispatches no
    pull_request workflows, so ranking "still running" first answers "wait" on
    every poll while nothing can ever complete. Distrusting the exit code in
    prose is not a fix -- the precedence belongs here.
    """
    for state_field in ({"mergeable": "CONFLICTING"}, {"merge_state": "DIRTY"}):
        code, status = _decide(readiness_kind="running", n_running=20, **state_field)
        assert code == 20, f"{state_field} with checks running returned {code}"
        assert "conflict" in status


def test_behind_draft_and_changes_requested_also_outrank_running():
    """Each survives any wait, so each must surface on the first poll."""
    code, status = _decide(merge_state="BEHIND", readiness_kind="running", n_running=9)
    assert (code, "BEHIND" in status) == (20, True)
    code, status = _decide(draft=True, readiness_kind="running", n_running=9)
    assert (code, "draft" in status) == (20, True)
    code, status = _decide(decision="CHANGES_REQUESTED", readiness_kind="running", n_running=9)
    assert (code, "CHANGES_REQUESTED" in status) == (20, True)


def test_running_is_still_a_wait_when_nothing_structural_blocks():
    assert _decide(readiness_kind="running", n_running=16)[0] == 10
    assert _decide(readiness_kind=None, n_running=3)[0] == 10


def test_non_open_is_terminal_before_any_wait():
    # mergeable stays UNKNOWN forever on a closed PR, so this must not wait.
    code, status = _decide(state="MERGED", mergeable="UNKNOWN", readiness_kind="running")
    assert code == 20 and "not OPEN" in status


def test_uncomputed_mergeability_waits_and_empty_rollup_fails_closed():
    assert _decide(mergeable="UNKNOWN")[0] == 10
    code, status = _decide(n_checks=0)
    assert code == 20 and "fail-closed" in status


def test_clean_only_when_everything_holds():
    assert _decide() == (
        0,
        "STATUS: CLEAN (readiness passed, mergeable, no blocking review decision)",
    )
    assert _decide(merge_state="BLOCKED")[0] == 0  # pending required review
    assert _decide(readiness_kind="fail")[0] == 20


def test_gate_rationale_reference_exists_and_is_pointed_at():
    """The rationale lives beside the profile, and SKILL.md must point at it.

    Phase 2 carries only the rules the loop executes; the reasons each gate is
    shaped the way it is moved to a reference file so they do not dilute the
    operational instructions on every skill load. A pointer to a file that does
    not ship is worse than no pointer, so pin both directions.
    """
    ref = SKILL_DIR / "references" / "gate-floor.md"
    assert ref.is_file(), "references/gate-floor.md is missing from the skill"
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert (
        "references/gate-floor.md" in skill
    ), "SKILL.md no longer points at the gate-floor rationale"
    body = ref.read_text(encoding="utf-8")
    # The constraints a gate must satisfy are the load-bearing part; if they are
    # gone the reference has stopped carrying what SKILL.md delegates to it.
    for needle in ("privilege", "provisions", "base ref"):
        assert needle in body, f"gate-floor.md no longer covers {needle!r}"


def test_bundled_kirocrew_profile_is_valid_json():
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text())
    assert data["name"] == "kirocrew"
    assert isinstance(data["setup"], list)
    # Every reviewer must carry a served model id (no bare gpt-5.6).
    for r in data["reviewers"]:
        assert r["model"] and r["model"] != "gpt-5.6"


def test_toml_config_path(tmp_path):
    toml = tmp_path / ".prepare-pr.toml"
    toml.write_text(
        "[project]\n"
        'base_branch = "trunk"\n'
        "single_commit = true\n\n"
        "[setup]\n"
        'commands = ["make bootstrap"]\n\n'
        "[gates]\n"
        'commands = ["make check"]\n\n'
        "[review]\n"
        'rule_files = ["AGENTS.md"]\n\n'
        "[[review.reviewers]]\n"
        'name = "gpt"\n'
        'model = "gpt-5.6-sol"\n'
        "[readiness]\n"
        'status_context = "My Readiness"\n'
    )
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "config"
    assert prof["base_branch"] == "trunk"
    assert prof["setup"] == ["make bootstrap"]
    assert prof["gates"] == ["make check"]
    assert prof["rule_files"] == ["AGENTS.md"]
    assert prof["reviewers"][0]["model"] == "gpt-5.6-sol"
    assert prof["readiness"]["status_context"] == "My Readiness"


def test_partial_toml_config_fills_gates_from_autodetect(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / ".prepare-pr.toml").write_text('[project]\nbase_branch = "trunk"\n')
    prof = resolve_profile.resolve(str(tmp_path))
    assert prof["source"] == "config"
    assert prof["base_branch"] == "trunk"
    assert prof["setup"] == []
    assert "python -m pytest -q" in prof["gates"]  # filled from auto-detect


def test_normalize_defaults_fill_missing_keys():
    prof = resolve_profile.normalize({}, "generic")
    for key in (
        "source",
        "base_branch",
        "single_commit",
        "setup",
        "gates",
        "rule_files",
        "reviewers",
        "readiness",
    ):
        assert key in prof


def test_legacy_profile_without_setup_stays_compatible():
    prof = resolve_profile.normalize({"gates": ["make check"]}, "config")
    assert prof["setup"] == []
    assert prof["gates"] == ["make check"]


def test_single_commit_string_false_is_not_truthy():
    n = resolve_profile.normalize
    assert n({"single_commit": "false"}, "config")["single_commit"] is False
    assert n({"single_commit": True}, "config")["single_commit"] is True
    assert n({"single_commit": "true"}, "config")["single_commit"] is True


def test_symlinked_config_is_refused(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("token=abc\n")
    os.symlink(secret, tmp_path / ".prepare-pr.toml")
    prof = resolve_profile.resolve(str(tmp_path))
    # A symlinked config is refused -> resolution does not take the "config" path.
    assert prof["source"] != "config"


# TreeReader interface parity
def test_tree_reader_worktree_and_pinned_parity(tmp_path, monkeypatch):
    """WorktreeReader and PinnedTreeReader share the TreeReader contract."""
    _hermetic_git(monkeypatch)
    _seed_repo(tmp_path)

    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'parity'\n")
    (tmp_path / "package.json").write_text('{"scripts": {"build": "npm run build"}}')
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "test-review.yml").write_text("name: test\n")
    (wf / "other.yaml").write_text("name: other\n")

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "initial")

    wt_reader = resolve_profile.WorktreeReader(str(tmp_path))
    pinned_reader = resolve_profile.PinnedTreeReader(str(tmp_path), "HEAD")

    assert wt_reader.has("pyproject.toml") is True
    assert pinned_reader.has("pyproject.toml") is True
    assert wt_reader.has("missing.txt") is False
    assert pinned_reader.has("missing.txt") is False

    assert wt_reader.read("package.json") == '{"scripts": {"build": "npm run build"}}'
    assert pinned_reader.read("package.json") == '{"scripts": {"build": "npm run build"}}'
    assert wt_reader.read("missing.txt") is None
    assert pinned_reader.read("missing.txt") is None

    assert wt_reader.ls(".github/workflows") == [
        ".github/workflows/other.yaml",
        ".github/workflows/test-review.yml",
    ]
    assert pinned_reader.ls(".github/workflows") == [
        ".github/workflows/other.yaml",
        ".github/workflows/test-review.yml",
    ]
    assert wt_reader.ls(".nonexistent") == []
    assert pinned_reader.ls(".nonexistent") == []

    # Detection functions take reader directly
    assert resolve_profile.detect_gates(wt_reader) == ["python -m pytest -q", "npm run build"]
    assert resolve_profile.detect_gates(pinned_reader) == ["python -m pytest -q", "npm run build"]
    assert resolve_profile.detect_kirocrew(wt_reader) is False
    assert resolve_profile.detect_kirocrew(pinned_reader) is False

    reviewers = resolve_profile.detect_reviewers(wt_reader)
    assert len(reviewers) == 1
    assert reviewers[0]["name"] == "test-review"


def test_unreadable_prepare_pr_toml_raises(tmp_path):
    """A present but unreadable/malformed .prepare-pr.toml raises, never silently ignored."""
    (tmp_path / ".prepare-pr.toml").write_bytes(b"\xff\xfe\x00\x00malformed")
    with pytest.raises(Exception):
        resolve_profile.resolve(str(tmp_path))


# pr_status.py readiness-context override
def test_readiness_context_default():
    ctx = pr_status.resolve_readiness_context(["pr_status.py", "662"], {})
    assert ctx == "PR Readiness"


def test_readiness_context_env_override():
    ctx = pr_status.resolve_readiness_context(
        ["pr_status.py"], {"PREPARE_PR_READINESS_CONTEXT": "Custom Gate"}
    )
    assert ctx == "Custom Gate"


def test_readiness_context_flag_beats_env():
    argv = ["pr_status.py", "662", "--readiness-context", "Flag Gate"]
    ctx = pr_status.resolve_readiness_context(argv, {"PREPARE_PR_READINESS_CONTEXT": "Env Gate"})
    assert ctx == "Flag Gate"


def test_readiness_context_flag_equals_form():
    argv = ["pr_status.py", "--readiness-context=Eq Gate", "662"]
    assert pr_status.resolve_readiness_context(argv, {}) == "Eq Gate"


def test_positional_args_strip_flag():
    argv = ["662", "--readiness-context", "X"]
    assert pr_status.positional_args(argv) == ["662"]
    argv2 = ["--readiness-context=X", "700"]
    assert pr_status.positional_args(argv2) == ["700"]


if __name__ == "__main__":  # pragma: no cover - manual convenience
    sys.exit(os.system("pytest -q " + __file__))


def test_gpt_profile_mirrors_the_ci_lanes_model_and_fallback():
    """Local GPT review runs CI's primary and falls back to CI's fallback model.

    CI's GPT lanes run `openai.gpt-6.2-astra` and fall back to
    `openai.gpt-6.2-sol` on a capacity or throttling error;
    the profile's `model` / `model_tier` must name the same pair.
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "codex-review.yml").read_text(
        encoding="utf-8"
    )
    primary = re.search(r'(?m)^\s*GPT_PRIMARY_MODEL="([^"]+)"$', workflow)
    fallback = re.search(r'(?m)^\s*GPT_FALLBACK_MODEL="([^"]+)"$', workflow)
    assert primary and fallback, "codex-review.yml names no GPT primary/fallback pair"
    data = json.loads((PROFILES_DIR / "kirocrew.json").read_text(encoding="utf-8"))
    gpt = next(r for r in data["reviewers"] if r["name"] == "gpt")
    assert primary.group(1).endswith(gpt["model"])
    assert fallback.group(1).endswith(gpt["model_tier"])
