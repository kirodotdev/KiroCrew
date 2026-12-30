"""Backend Lint starts with the run: its runner and its scope, without `changes`.

``ci.yml``'s ``backend-lint`` needs no job, so two answers it took from ``changes``
are its own:

* **The runner.** Its ``runs-on`` is the inline fleet route. These tests evaluate it
  and ``changes``' own route (the "Pick the Linux runner label" step, run as the
  bash it is, then ``backend-test``'s consumer formula over its output) on the same
  events, and both must name the same runner. The fleet is for a same-repository
  pull request (opened or synchronized), a push or a merge group in this
  repository, by a listed actor; every other case is a GitHub-hosted runner.
* **The scope.** Its first step, ``.github/scripts/backend_lint_scope.py``, says
  ``lint=false`` on a frontend-only or docs-only pull request, and every later
  step is guarded on that output, so such a diff runs no lint step and the job
  still ends green for ``lint-gate``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from skill_script_helpers import load_skill_script
from yaml_helpers import load_yaml_file

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_ROOT = Path(__file__).resolve().parents[1]
_CI = _ROOT / ".github" / "workflows" / "ci.yml"
_SCRIPT = _ROOT / ".github" / "scripts" / "backend_lint_scope.py"
_REPO = "kirodotdev/KiroCrew"
_GUARD = "steps.scope.outputs.lint == 'true'"

#: One worker runs this module, so its one bash child (the resolver cases) and its
#: git repositories never fan out across workers at once.
pytestmark = pytest.mark.xdist_group(name="backend_lint_scope")

#: The scope script is a step of a job that runs on Linux runners only, so the
#: tests that run it on a real repository run where it runs.
needs_linux = pytest.mark.skipif(
    sys.platform != "linux", reason="runs a workflow step that only ever runs on Linux"
)
needs_bash = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="runs the resolver step's script under a POSIX bash",
)


@pytest.fixture(scope="module")
def ci() -> dict:
    return load_yaml_file(_CI)


@pytest.fixture(scope="module")
def scope() -> Any:
    return load_skill_script("_backend_lint_scope_under_test", _SCRIPT)


# ── A value-returning evaluator for GitHub expressions ────────────────────────
#
# `runs-on` needs the VALUE of `a && b || c`, not its truth, so this walks the
# grammar GitHub documents: `||` and `&&` return an operand, `==` compares strings
# case-insensitively, and an absent context reads as ''.

_TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<num>\d+(?:\.\d+)?)|(?P<op>&&|\|\||==|!=|[!(),])"
    r"|(?P<name>[A-Za-z_][\w-]*(?:\.(?:[A-Za-z_][\w-]*|\*))*))"
)


def _tokens(expr: str) -> list[tuple[str, str]]:
    out, at = [], 0
    while at < len(expr):
        if expr[at:].strip() == "":
            break
        match = _TOKEN.match(expr, at)
        assert match, f"cannot read {expr[at:]!r}"
        kind = match.lastgroup or ""
        out.append((kind, match.group(kind)))
        at = match.end()
    return out


def _loose_eq(left: Any, right: Any) -> bool:
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if isinstance(left, (int, float)) != isinstance(right, (int, float)):
        try:
            return float(left) == float(right)
        except (TypeError, ValueError):
            return False
    return bool(left == right)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _call(name: str, args: list[Any]) -> Any:
    if name == "fromJSON":
        return json.loads(args[0])
    if name == "contains":
        haystack, needle = args
        if isinstance(haystack, list):
            return any(_loose_eq(item, needle) for item in haystack)
        return _text(needle).casefold() in _text(haystack).casefold()
    if name == "startsWith":
        return _text(args[0]).casefold().startswith(_text(args[1]).casefold())
    if name == "format":
        fmt = args[0].replace("{{", "\0").replace("}}", "\1")
        for index, value in enumerate(args[1:]):
            fmt = fmt.replace("{" + str(index) + "}", _text(value))
        return fmt.replace("\0", "{").replace("\1", "}")
    raise AssertionError(f"unsupported function {name}")


def evaluate(expr: str, values: dict[str, Any]) -> Any:
    """The value of one GitHub expression, with ``${{ }}`` optional."""
    body = expr.strip()
    if body.startswith("${{") and body.endswith("}}"):
        body = body[3:-2]
    toks, pos = _tokens(body), 0

    def peek() -> str:
        return toks[pos][1] if pos < len(toks) else ""

    def take(want: str = "") -> tuple[str, str]:
        nonlocal pos
        tok = toks[pos]
        assert not want or tok[1] == want, f"expected {want!r} at {tok!r} in {expr!r}"
        pos += 1
        return tok

    def primary() -> Any:
        kind, text = take()
        if text == "!":
            return not _truthy(primary())
        if text == "(":
            value = either()
            take(")")
            return value
        if kind == "str":
            return text[1:-1].replace("''", "'")
        if kind == "num":
            return float(text)
        if text in ("true", "false"):
            return text == "true"
        if text == "null":
            return None
        if peek() == "(":
            take("(")
            args = []
            while peek() != ")":
                args.append(either())
                if peek() == ",":
                    take(",")
            take(")")
            return _call(text, args)
        return values.get(text, "")

    def comparison() -> Any:
        left = primary()
        while peek() in ("==", "!="):
            op = take()[1]
            right = primary()
            left = _loose_eq(left, right) if op == "==" else not _loose_eq(left, right)
        return left

    def both() -> Any:
        left = comparison()
        while peek() == "&&":
            take()
            right = comparison()
            left = right if _truthy(left) else left
        return left

    def either() -> Any:
        left = both()
        while peek() == "||":
            take()
            right = both()
            left = left if _truthy(left) else right
        return left

    value = either()
    assert pos == len(toks), f"unread tail in {expr!r}"
    return value


def _truthy(value: Any) -> bool:
    return value not in (False, 0, "", None)


def _interpolate(template: str, values: dict[str, Any]) -> str:
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: _text(evaluate(m.group(1), values)), str(template))


def test_the_evaluator_reads_value_semantics() -> None:
    assert evaluate("${{ 'a' == 'A' && 'x' || 'y' }}", {}) == "x"
    assert evaluate("false && 'x' || 'y'", {}) == "y"
    assert evaluate("contains(fromJSON(vars.IDS || '[]'), github.actor_id)", {}) is False
    assert evaluate(
        "contains(fromJSON(vars.IDS || '[]'), github.actor_id)",
        {"vars.IDS": "[7]", "github.actor_id": "7"},
    )
    assert evaluate("format('a-{0}-{1}', 1, 'b')", {}) == "a-1-b"
    assert evaluate("!(github.x == 'y')", {"github.x": "y"}) is False


# ── The runner: one rule, two places ──────────────────────────────────────────

_FLEET = "codebuild-kirocrew-gha-linux-9-2 instance-size:large"
_GROUP = "kirocrew-linux-4-core"
_HOSTED = "ubuntu-latest"
_BASE = {
    "github.repository": _REPO,
    "github.actor_id": "111",
    "vars.CODEBUILD_ACTOR_IDS": '["111"]',
    "github.run_id": "9",
    "github.run_attempt": "2",
}
_PR = {
    **_BASE,
    "github.event_name": "pull_request",
    "github.event.action": "synchronize",
    "github.event.pull_request.head.repo.full_name": _REPO,
}
_CASES = {
    "same-repo-pr-synchronize": (_PR, _FLEET),
    "same-repo-pr-opened": ({**_PR, "github.event.action": "opened"}, _FLEET),
    "push": ({**_BASE, "github.event_name": "push"}, _FLEET),
    "merge-group": ({**_BASE, "github.event_name": "merge_group"}, _FLEET),
    "fork-pr": (
        {**_PR, "github.event.pull_request.head.repo.full_name": "someone/KiroCrew"},
        _GROUP,
    ),
    "labeled-action": ({**_PR, "github.event.action": "labeled"}, _GROUP),
    "reopened-action": ({**_PR, "github.event.action": "reopened"}, _GROUP),
    "workflow-dispatch": ({**_BASE, "github.event_name": "workflow_dispatch"}, _GROUP),
    "unknown-event": ({**_BASE, "github.event_name": "schedule"}, _GROUP),
    "unlisted-actor": ({**_PR, "github.actor_id": "222"}, _GROUP),
    "actor-list-unset": ({**_PR, "vars.CODEBUILD_ACTOR_IDS": ""}, _GROUP),
    "another-repository": (
        {**_BASE, "github.event_name": "push", "github.repository": "someone/KiroCrew"},
        _HOSTED,
    ),
    "fork-pr-in-another-repository": (
        {
            **_PR,
            "github.repository": "someone/KiroCrew",
            "github.event.pull_request.head.repo.full_name": "someone/KiroCrew",
        },
        _HOSTED,
    ),
}


@pytest.fixture(scope="module")
def resolved(ci: dict, tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, str]]:
    """`changes`' "Pick the Linux runner label" step, run as its own bash, per case.

    One bash child runs every case, each in its own subshell with that case's
    environment and output file.
    """
    (step,) = [s for s in ci["jobs"]["changes"]["steps"] if s.get("id") == "runner"]
    root = tmp_path_factory.mktemp("resolver")
    lines = []
    for case, (values, _expected) in sorted(_CASES.items()):
        env = {key: _interpolate(value, values) for key, value in step["env"].items()}
        env["GITHUB_OUTPUT"] = str(root / case)
        exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
        lines.append(f"(\nexport {exports}\n{step['run']}\n)")
    subprocess.run(
        ["bash", "-ec", "\n".join(lines)],
        env={"PATH": os.environ.get("PATH", "")},
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        capture_output=True,
    )
    out = {}
    for case in _CASES:
        text = (root / case).read_text(encoding="utf-8")
        out[case] = dict(line.split("=", 1) for line in text.splitlines() if line)
    return out


@needs_bash
@pytest.mark.parametrize("case", sorted(_CASES))
def test_backend_lint_runs_where_the_changes_route_would_send_it(
    ci: dict, resolved: dict[str, dict[str, str]], case: str
) -> None:
    values, expected = _CASES[case]
    label = resolved[case]["linux_runner_large"]
    consumer = ci["jobs"]["backend-test"]["runs-on"]
    assert "needs.changes.outputs.linux_runner_large" in consumer
    through_changes = evaluate(
        consumer, {**values, "needs.changes.outputs.linux_runner_large": label}
    )
    own = evaluate(ci["jobs"]["backend-lint"]["runs-on"], values)
    assert own == through_changes == expected


@pytest.mark.parametrize("case", sorted(_CASES))
def test_the_fleet_is_only_for_this_repositorys_own_admitted_runs(ci: dict, case: str) -> None:
    values, expected = _CASES[case]
    own = evaluate(ci["jobs"]["backend-lint"]["runs-on"], values)
    assert own == expected
    if own.startswith("codebuild-"):
        assert values["github.repository"] == _REPO
        assert values["github.event_name"] in ("push", "merge_group", "pull_request")
        if values["github.event_name"] == "pull_request":
            assert values["github.event.pull_request.head.repo.full_name"] == _REPO


# ── The scope: no lint step on a diff that cannot change the verdict ──────────


def test_backend_lint_needs_nothing_and_decides_in_its_first_step(ci: dict) -> None:
    job = ci["jobs"]["backend-lint"]
    assert "needs" not in job
    # Its only job-level condition is the queue-landed push skip `changes` has.
    assert job["if"] == ci["jobs"]["changes"]["if"]
    assert _truthy(evaluate(job["if"], _PR))
    assert _truthy(evaluate(job["if"], {**_BASE, "github.event_name": "push"}))
    checkout, decide = job["steps"][:2]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 2
    assert checkout["with"]["persist-credentials"] is False
    assert decide["id"] == "scope"
    assert decide["run"].strip() == "python3 .github/scripts/backend_lint_scope.py"
    assert set(decide["env"]) == {"EVENT_NAME", "FULL_RUN"}
    assert "if" not in decide


def test_every_step_after_the_decision_is_guarded_on_it(ci: dict) -> None:
    later = ci["jobs"]["backend-lint"]["steps"][2:]
    assert len(later) >= 8
    for step in later:
        guard = str(step.get("if", ""))
        assert guard == _GUARD or guard.startswith(f"{_GUARD} && ("), step


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return proc.stdout.strip()


def _write(repo: Path, paths: list[str]) -> None:
    for rel in paths:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{rel}\n", encoding="utf-8")


def _merge_repo(tmp_path: Path, pr_paths: list[str], base_moves: tuple[str, ...] = ()) -> Path:
    """A pull request's merge commit at HEAD: first parent the base, second the head."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, ["src/kiro_crew/a.py", "website/src/a.ts", "docs/a.md"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "head")
    _write(repo, pr_paths)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "head")
    _git(repo, "checkout", "-q", "main")
    if base_moves:
        _write(repo, list(base_moves))
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base moves")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge", "head")
    return repo


def _run_logged(
    scope: Any,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    tmp_path: Path,
    event: str = "pull_request",
    full_run: str = "false",
    **env_extra: str,
) -> tuple[str, str]:
    """Run the scope step in ``repo``, in this process: what it wrote, and its stderr.

    In process rather than as a child interpreter per case; its git calls take
    the environment given here, as they take the job's in CI.
    """
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    environ = {
        **os.environ,
        "EVENT_NAME": event,
        "FULL_RUN": full_run,
        "GITHUB_OUTPUT": str(out),
        # Never let git find a repository above the test's own directory.
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        **env_extra,
    }
    capsys.readouterr()
    assert scope.run(environ, cwd=str(repo)) == 0
    logged = capsys.readouterr()
    # Shown with a failing test: the step's reason and any git error.
    print(logged.out, logged.err)
    return out.read_text(encoding="utf-8"), logged.err


def _run(
    scope: Any, capsys: pytest.CaptureFixture[str], repo: Path, tmp_path: Path, **kw: str
) -> str:
    return _run_logged(scope, capsys, repo, tmp_path, **kw)[0]


@needs_linux
@pytest.mark.parametrize(
    ("pr_paths", "lint"),
    [
        pytest.param(["website/src/b.tsx"], "false", id="frontend-only"),
        pytest.param(
            ["website/src/b.tsx", "temp-screenshots/x.png"], "false", id="frontend-and-evidence"
        ),
        pytest.param(["docs/guides/b.md", "README.md"], "false", id="docs-only"),
        pytest.param(["website/docs/b.md"], "false", id="website-docs"),
        pytest.param(["temp-screenshots/x.png"], "true", id="evidence-only"),
        pytest.param(
            ["website/src/b.tsx", "src/kiro_crew/b.py"], "true", id="frontend-and-backend"
        ),
        pytest.param(["docs/b.md", "test/test_b.py"], "true", id="docs-and-a-test"),
        pytest.param([".github/workflows/x.yml"], "true", id="meta"),
        pytest.param(["scripts/x.py"], "true", id="scripts"),
        pytest.param(["pyproject.toml"], "true", id="a-root-file"),
    ],
)
def test_the_scope_step_on_a_pull_request(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path, pr_paths: list[str], lint: str
) -> None:
    assert _run(scope, capsys, _merge_repo(tmp_path, pr_paths), tmp_path) == f"lint={lint}\n"


@needs_linux
def test_any_other_event_or_a_full_run_always_lints(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    repo = _merge_repo(tmp_path, ["website/src/b.tsx"])
    for event in ("push", "merge_group", "workflow_dispatch", ""):
        assert _run(scope, capsys, repo, tmp_path, event=event) == "lint=true\n"
    assert _run(scope, capsys, repo, tmp_path, full_run="true") == "lint=true\n"


@needs_linux
def test_a_checkout_that_is_not_a_merge_commit_lints(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, ["website/src/a.ts"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    _write(repo, ["website/src/b.ts"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "two")
    assert _run(scope, capsys, repo, tmp_path) == "lint=true\n"
    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    assert _run(scope, capsys, empty, tmp_path) == "lint=true\n"


@needs_linux
def test_a_diff_git_cannot_read_lints_and_says_why(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Every way the merge's diff can go unread ends as lint=true, never as a
    # skip, and the job log carries git's own reason.
    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    output, err = _run_logged(scope, capsys, empty, tmp_path)
    assert output == "lint=true\n"
    assert "HEAD^1 is not in this checkout" in err
    repo = _merge_repo(tmp_path, ["website/src/b.tsx"])
    output, err = _run_logged(scope, capsys, repo, tmp_path, PATH="")
    assert output == "lint=true\n"
    assert "git could not be run" in err


@needs_linux
def test_a_push_whose_last_commit_is_docs_only_lints(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # A push or a merge group is never diffed: its last commit can be
    # docs-only while an earlier one in the same push changed the backend.
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, ["src/kiro_crew/a.py"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _write(repo, ["src/kiro_crew/b.py"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "backend change")
    _write(repo, ["docs/b.md"])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "docs-only commit")
    for event in ("push", "merge_group"):
        assert _run(scope, capsys, repo, tmp_path, event=event) == "lint=true\n", event


@needs_linux
def test_the_diff_is_against_the_base_the_merge_was_computed_on(
    scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # The base gained a backend commit after the branch point: the merge's own
    # change against HEAD^1 is still frontend-only, and HEAD^1's push run linted
    # that backend commit.
    repo = _merge_repo(tmp_path, ["website/src/b.tsx"], base_moves=("src/kiro_crew/c.py",))
    assert _run(scope, capsys, repo, tmp_path) == "lint=false\n"


def test_decide_reads_every_doubt_as_lint(scope: Any) -> None:
    assert scope.decide("pull_request", False, None) == (
        True,
        "the diff is empty or could not be read",
    )
    assert scope.decide("pull_request", False, [])[0] is True
    assert scope.decide("pull_request", True, ["website/a.ts"])[0] is True
    for event in ("push", "merge_group", "workflow_dispatch", "schedule", ""):
        assert scope.decide(event, False, ["website/a.ts"])[0] is True, event
        assert scope.decide(event, False, ["docs/a.md"])[0] is True, event
    assert scope.decide("pull_request", False, ["website/a.ts"]) == (False, "frontend-only diff")
    assert scope.decide("pull_request", False, ["docs/a.md"]) == (False, "docs-only diff")


@needs_linux
def test_a_docs_only_diff_runs_no_lint_step(
    ci: dict, scope: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    output = _run(scope, capsys, _merge_repo(tmp_path, ["docs/guides/b.md"]), tmp_path)
    assert output == "lint=false\n"
    lint = output.strip().split("=", 1)[1]
    for event in ("pull_request", "push"):
        values = {
            "steps.scope.outputs.lint": lint,
            "github.event_name": event,
            "github.ref": "refs/heads/main",
        }
        ran = [
            step.get("name") or step.get("uses")
            for step in ci["jobs"]["backend-lint"]["steps"][2:]
            if _truthy(evaluate(step["if"], values))
        ]
        assert not ran, f"ran on a docs-only diff: {ran}"


def test_the_scope_prefixes_are_the_changes_filters(ci: dict, scope: Any) -> None:
    (step,) = [s for s in ci["jobs"]["changes"]["steps"] if s.get("id") == "filter"]
    filters = yaml.safe_load(step["with"]["filters"])
    assert filters["frontend"] == [f"{scope.FRONTEND_PREFIX}**"]
    assert f"!{scope.IGNORED_PREFIX}**" in filters["backend"]
    assert f"!{scope.FRONTEND_PREFIX}**" in filters["backend"]
    # A meta path is never frontend, so it never counts toward frontend-only.
    for pattern in filters["meta"]:
        assert not pattern.startswith((scope.FRONTEND_PREFIX, scope.IGNORED_PREFIX))
    excluded = {p[1:] for p in filters["backend"] if p.startswith("!")}
    bucketed = {*filters["frontend"], *filters["meta"], f"{scope.IGNORED_PREFIX}**"}
    assert excluded == bucketed
