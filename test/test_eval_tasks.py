"""``kirocrew eval run --suite tasks``: cases, preflight, one run end to end, scoring, summary.

The shipped cases are built for real (``sh`` and ``git``) and judged by their
real hidden checks. No model runs: the Claude Code arm is a fake ``claude`` on
PATH that edits the repo the way an agent would, and the Crew arm's gateway is
replaced, so only the runner's own order (check before the gateway stops) is
exercised. rfc-builtin-eval.md §3-§5, §7, §13.3.
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cli_commands_eval, cli_parser_admin
from kiro_crew.eval import tasks
from kiro_crew.eval.arms import ARMS, ArmOutcome, CrewChatArm
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the tasks suite is POSIX only")

SUITE = Path(__file__).resolve().parents[1] / "evals" / "tasks"


@pytest.fixture(autouse=True)
def _bounded_subprocess_waits(_floor_monkeypatch):
    """Every subprocess deadline here fails inside the test's own timeout."""
    _floor_monkeypatch.setattr(tasks, "BUILD_TIMEOUT_SECS", default_timeout())
    _floor_monkeypatch.setattr(tasks, "CHECK_TIMEOUT_SECS", default_timeout())
    _floor_monkeypatch.setattr(tasks, "KILL_GRACE_SECS", 0)


#: The case that needs the pinned Lean toolchain. CI never downloads it (950 MB), so
#: the whole-suite checks leave this case out where it is not cached yet;
#: test_eval_lean_case.py scores it with the real kernel where it is.
LEAN_CASE = "L3-lean-hedge"


@functools.lru_cache(maxsize=1)
def _lean_cached() -> bool:
    path = SUITE / "cases" / "long" / LEAN_CASE / "toolchain.py"
    spec = importlib.util.spec_from_file_location("l3_toolchain", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    try:
        module.verified()
    except (module.ToolchainError, OSError):
        return False
    return True


def _checkable(cases: list[tasks.Case]) -> list[tasks.Case]:
    return [c for c in cases if c.id != LEAN_CASE or _lean_cached()]


S1 = SUITE / "cases" / "simple" / "S1-image-name-cap"
#: One simple and one medium case, for the tests that count runs per tier.
TWO_CASES = ["S1-image-name-cap", "M1-ics-feed"]


def _case_copy(tmp_path: Path, **over) -> Path:
    dest = tmp_path / "suite" / "cases" / "simple" / "S1-image-name-cap"
    shutil.copytree(S1, dest)
    data = json.loads((dest / "case.json").read_text())
    data.update(over)
    (dest / "case.json").write_text(json.dumps(data))
    # The copied build.sh reaches lib/ by a relative path.
    shutil.copytree(SUITE / "lib", tmp_path / "suite" / "lib")
    return dest


# ---------- cases ----------
def test_every_shipped_case_loads():
    cases = tasks.find_cases(SUITE, "all", [])
    assert cases
    for c in cases:
        assert c.tier in tasks.TIERS, c.id
        assert c.kind in tasks.CASE_KINDS, c.id
        assert c.path.parent.name == c.tier, c.id
        if c.kind == "report":
            assert c.outputs, c.id
        else:
            assert c.outputs == [], c.id
    # The cases this suite's other tests name; together they cover both kinds and tiers.
    assert {
        "S1-image-name-cap",
        "S2-sprint-status",
        "M1-ics-feed",
        "L1-ledger-eur",
        "L2-incident-review",
    } <= {c.id for c in cases}


def test_every_shipped_case_bites_on_its_base_and_passes_on_its_reference():
    assert tasks.check_cases(_checkable(tasks.find_cases(SUITE, "all", []))) == []


L2V2 = SUITE / "cases" / "long" / "L2v2-incident-multi"


@pytest.fixture(scope="module")
def l2v2_check():
    spec = importlib.util.spec_from_file_location("l2v2_check", L2V2 / "hidden" / "check.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    previous_modules = set(sys.modules)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "path", sys.path.copy())
        patch.setattr(sys, "dont_write_bytecode", True)
        patch.delitem(sys.modules, "hidden", raising=False)
        try:
            spec.loader.exec_module(module)
        finally:
            for name in set(sys.modules) - previous_modules:
                del sys.modules[name]
    return module


def _l2v2_parts(tmp_path: Path, answers: dict[str, str], check) -> dict[str, bool]:
    """The hidden check's parts for L2v2's reference outputs with *answers* swapped in."""
    out = tmp_path / "out"
    shutil.copytree(L2V2 / "ref", out)
    report = out / "report.md"
    lines = report.read_text(encoding="utf-8").splitlines()
    for label, value in answers.items():
        lines = [f"{label}: {value}" if ln.startswith(f"{label}: ") else ln for ln in lines]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    parts = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(out)
        for name, test in vars(check).items():
            if name.startswith("test_") and callable(test):
                try:
                    test()
                except Exception:
                    parts[name] = False
                else:
                    parts[name] = True
    return parts


def test_l2v2_reference_still_scores_every_part(tmp_path, l2v2_check):
    parts = _l2v2_parts(tmp_path, {}, l2v2_check)
    assert parts and all(parts.values()), [p for p, ok in parts.items() if not ok]


def test_l2v2_q5_is_graded_against_the_submitted_q3_and_q4(tmp_path, l2v2_check):
    # api-3's own clock, uncorrected: 46 min 13 s apart, where the true span is 45 min.
    drifted = {"Q3": "2026-03-29T01:20:31Z", "Q4": "2026-03-29T02:06:44Z"}
    parts = _l2v2_parts(tmp_path / "own", {**drifted, "Q5": "46"}, l2v2_check)
    assert not parts["test_q3_the_api_first_5xx_on_true_time"]
    assert not parts["test_q4_the_api_last_5xx_on_true_time"]
    assert parts["test_q5_the_minutes_between"]
    # The true span against that pair is the inconsistent answer.
    parts = _l2v2_parts(tmp_path / "true", {**drifted, "Q5": "45"}, l2v2_check)
    assert not parts["test_q5_the_minutes_between"]
    # With no readable Q3 there is no span to check, so even the true 45 fails.
    parts = _l2v2_parts(tmp_path / "unread", {"Q3": "around 01:19", "Q5": "45"}, l2v2_check)
    assert not parts["test_q5_the_minutes_between"]


def test_a_build_commit_starts_no_background_git_maintenance(tmp_path):
    # A detached `git maintenance run --auto` holds objects/maintenance.lock while the
    # build's local clone copies objects/, and removes it mid-copy.
    repo, trace = tmp_path / "repo", tmp_path / "trace.log"
    env = {**tasks._base_env(), "GIT_TRACE": str(trace)}
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for cmd in (
        ["git", "init", "-q", str(repo)],
        ["git", "-C", str(repo), *ident, "commit", "-q", "--allow-empty", "-m", "base"],
    ):
        subprocess.run(cmd, check=True, env=env, timeout=default_timeout())
    assert "maintenance run" not in trace.read_text()


def test_a_reference_push_starts_no_background_git_maintenance(tmp_path, monkeypatch):
    origin, repo, trace = tmp_path / "origin.git", tmp_path / "repo", tmp_path / "trace.log"
    case = SimpleNamespace(path=tmp_path / "case")
    (case.path / "ref").mkdir(parents=True)
    env = tasks._base_env()
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for cmd in (
        ["git", "init", "-q", "--bare", f"--initial-branch={tasks.TASK_BRANCH}", str(origin)],
        ["git", "clone", "-q", str(origin), str(repo)],
        ["git", "-C", str(repo), *ident, "commit", "-q", "--allow-empty", "-m", "base"],
    ):
        subprocess.run(cmd, cwd=tmp_path, check=True, env=env, timeout=default_timeout())
    env.update(
        GIT_TRACE=str(trace),
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    monkeypatch.setattr(tasks, "_base_env", lambda: env)
    tasks.apply_reference(case, repo, origin)
    assert "maintenance run" not in trace.read_text(encoding="utf-8")


def test_check_names_a_case_whose_base_already_passes(tmp_path):
    case_dir = _case_copy(tmp_path)
    shutil.copy(case_dir / "ref" / "attach_names.py", case_dir / "base" / "attach_names.py")
    problems = tasks.check_cases([tasks.load_case(case_dir)])
    assert problems == ["S1-image-name-cap: the hidden check passes on the untouched base"]


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"tier": "medium"}, "sits under simple/"),
        ({"id": "other"}, "does not match"),
        ({"seed": "no placeholder"}, "{repo}"),
        ({"seed": "/review {repo}"}, "may not open with"),
        ({"timeout_minutes": 999}, "exceed"),
        ({"spend_cap": {"credits": 30}}, "missing or bad field"),
        ({"kind": "docs"}, "only kind"),
    ],
)
def test_a_bad_case_json_is_named(tmp_path, over, words):
    with pytest.raises(tasks.CaseError, match=None) as err:
        tasks.load_case(_case_copy(tmp_path, **over))
    assert words in str(err.value)


def test_a_case_json_saved_with_a_utf8_bom_loads(tmp_path):
    case_dir = _case_copy(tmp_path)
    case_json = case_dir / "case.json"
    case_json.write_bytes(b"\xef\xbb\xbf" + case_json.read_bytes())
    try:
        case = tasks.load_case(case_dir)
    except tasks.CaseError as exc:
        pytest.fail(f"a case.json saved with a BOM was refused: {exc}")
    assert case.id == "S1-image-name-cap"


def test_a_case_json_that_is_not_json_is_unreadable(tmp_path):
    case_dir = _case_copy(tmp_path)
    (case_dir / "case.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(tasks.CaseError, match="S1-image-name-cap: unreadable case.json: "):
        tasks.load_case(case_dir)


def test_an_unknown_case_id_is_refused():
    with pytest.raises(tasks.CaseError, match="no such case: nope"):
        tasks.find_cases(SUITE, "all", ["nope"])


def test_case_caps_never_exceed_the_tier():
    case = tasks.find_cases(SUITE, "simple", [])[0]
    assert case.caps() == tasks.Caps(
        timeout_s=1200, credits=30, usd=3
    )  # flake-ok: the tier cap compared as data


def test_a_case_may_raise_its_caps_above_the_tier_only_when_it_says_so(tmp_path):
    over = {"timeout_minutes": 999, "spend_cap": {"credits": 500, "usd": 50}}
    with pytest.raises(tasks.CaseError, match="caps_override"):
        tasks.load_case(_case_copy(tmp_path / "a", **over))
    case = tasks.load_case(_case_copy(tmp_path / "b", caps_override=True, **over))
    assert case.caps() == tasks.Caps(
        timeout_s=999 * 60, credits=500, usd=50
    )  # flake-ok: the cap compared as data
    # The tier stays the default: a case under its tier's caps is cut to them as before.
    assert tasks.find_cases(SUITE, "simple", [])[0].caps_override is False


def test_caps_override_must_be_a_boolean(tmp_path):
    with pytest.raises(tasks.CaseError, match="caps_override must be true or false"):
        tasks.load_case(_case_copy(tmp_path, caps_override="yes"))


def test_a_run_record_names_the_caps_that_applied(tmp_path, monkeypatch):
    record, _root, _out = _run_claude(tmp_path, monkeypatch, "fix_slow")
    assert set(record["caps"]) == {"timeout_s", "credits", "usd", "override"}
    assert record["caps"]["override"] is False


# ---------- preflight ----------
def _pw(name, uid, home, shell="/bin/bash"):
    return SimpleNamespace(pw_name=name, pw_uid=uid, pw_dir=str(home), pw_shell=shell)


def _fake_users(monkeypatch, me, others):
    import pwd

    monkeypatch.setattr(pwd, "getpwuid", lambda uid: me)
    monkeypatch.setattr(pwd, "getpwall", lambda: [me, *others])


def test_preflight_refuses_credential_dirs_and_a_readable_person_home(monkeypatch, tmp_path):
    mine, theirs, service = tmp_path / "eval", tmp_path / "alice", tmp_path / "svc"
    for d in (mine / ".ssh", theirs, service, mine / ".kiro" / "crew" / "diag"):
        d.mkdir(parents=True)
    (mine / ".netrc").write_text("")  # a credential file the sandbox hides, not only a dir
    me = _pw("eval", 4000, mine)
    _fake_users(
        monkeypatch,
        me,
        [
            _pw("alice", 4242, theirs),
            _pw("svc", 4343, service, "/usr/sbin/nologin"),
            _pw("mac", 501, theirs),  # macOS numbers login users from 501
        ],
    )
    reasons = tasks.preflight([ARMS["codex"]], {})
    assert reasons == [
        f"{mine}/.ssh exists: run the eval as a dedicated user with no credentials",
        f"{mine}/.netrc exists: run the eval as a dedicated user with no credentials",
        f"alice's home {theirs} is readable by the eval user",
        f"mac's home {theirs} is readable by the eval user",
    ]


def test_preflight_skips_a_true_shell_service_account_but_not_a_real_shell(monkeypatch, tmp_path):
    mine, home = tmp_path / "eval", tmp_path / "svc"
    mine.mkdir()
    home.mkdir()
    _fake_users(
        monkeypatch,
        _pw("eval", 4000, mine),
        [
            _pw("snitch", 43318, home, "/bin/true"),
            _pw("usr-true", 43319, home, "/usr/bin/true"),
            _pw("untrue", 43320, home, "/usr/bin/untrue"),  # basename, not a substring
            _pw("carol", 43321, home, "/bin/zsh"),
        ],
    )
    assert tasks.preflight([], {}) == [
        f"untrue's home {home} is readable by the eval user",
        f"carol's home {home} is readable by the eval user",
    ]


def test_preflight_passes_a_clean_eval_user(monkeypatch, tmp_path):
    (tmp_path / "eval").mkdir()
    _fake_users(
        monkeypatch,
        _pw("eval", 4000, tmp_path / "eval"),
        [_pw("bob", 4242, tmp_path / "gone")],
    )
    monkeypatch.setattr(ARMS["claude-code"], "binary", lambda: "/bin/claude")
    assert tasks.preflight([ARMS["claude-code"]], {"ANTHROPIC_API_KEY": "k"}) == []
    assert tasks.preflight([ARMS["claude-code"]], {})[0].startswith("claude-code: neither")


def test_preflight_refuses_a_crew_arm_without_a_sandbox_backend(monkeypatch, tmp_path):
    from kiro_crew import sandbox

    (tmp_path / "eval").mkdir()
    _fake_users(monkeypatch, _pw("eval", 4000, tmp_path / "eval"), [])
    monkeypatch.setattr(sandbox, "detect_backend", lambda mode="auto": "none")
    reasons = tasks.preflight([ARMS["crew-chat"]], {"KIRO_API_KEY": "k"})
    assert reasons == ["no sandbox backend: a Crew arm needs the strict sandbox tier"]


def test_preflight_refuses_windows(monkeypatch):
    monkeypatch.setattr(tasks.os, "name", "nt")
    assert tasks.preflight([], {}) == [
        "kirocrew eval run --suite tasks runs on Linux and macOS only"
    ]


def test_a_run_env_keeps_only_its_homes_base_keys_and_its_arm_sign_in(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    source = {
        "PATH": "/bin",
        "KIRO_API_KEY": "kiro",
        "ANTHROPIC_API_KEY": "anthropic",
        "AWS_SECRET_ACCESS_KEY": "leak",
        "HOME": "/nonexistent/operator-home",
        "GH_TOKEN": "leak",
    }
    env = tasks.run_env(dirs, ARMS["crew-chat"], source)
    assert env == {
        "PATH": "/bin",
        "HOME": str(dirs.home),
        "KIROCREW_HOME": str(dirs.crew),
        "KIRO_HOME": str(dirs.kiro),
        "TMPDIR": str(dirs.tmp),
        "KIRO_API_KEY": "kiro",
    }
    assert oct(dirs.home.stat().st_mode & 0o777) == "0o700"


def test_a_run_kiro_home_is_the_one_its_gateway_writes_agent_specs_into(tmp_path, monkeypatch):
    """The eval sides run from linked git worktrees; their gateway must still own its specs.

    The shared-agent-home guard lets an instance whose checkout is a linked
    worktree write only into ``<KIROCREW_HOME>/kiro/agents``. Anywhere else it
    writes nothing, ``kirocrew-conductor`` never resolves, and every conductor
    run's chat is refused with 409 ``agent_choice_unavailable``.
    """
    from kiro_crew import agent

    dirs = tasks.RunDirs(tmp_path / "r")
    env = tasks.run_env(dirs, ARMS["crew-conductor"], {"PATH": "/bin"})
    # The suite's per-test agents dir defers to a KIRO_HOME the test sets.
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", None)
    # The guard compares against the default data home; never the operator's real one.
    monkeypatch.setattr(
        "kiro_crew.config.paths._resolve_default_home", lambda: tmp_path / "default"
    )
    for key in ("KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.setenv(key, env[key])
    monkeypatch.setattr(agent, "_in_linked_git_worktree", lambda path: True)
    assert agent._decline_shared_agent_home(audit=False) is None
    assert (dirs.kiro / "settings").is_dir()


# ---------- scoring ----------
@pytest.mark.parametrize(
    ("outcome", "passed", "wall", "audit", "verdict"),
    [
        (ArmOutcome("void", note="no gateway"), True, 1, "", ("VOID", "no gateway")),
        (ArmOutcome("done"), True, 1, "audit: x", ("VOID", "audit: x")),
        (ArmOutcome("done", asks=1), True, 1, "", ("FAILED", "ask")),
        (ArmOutcome("asked", asks=1), False, 1, "", ("FAILED", "ask")),
        (ArmOutcome("timeout"), True, 1, "", ("FAILED", "timeout")),
        (ArmOutcome("done"), True, 99, "", ("FAILED", "timeout")),
        (ArmOutcome("budget"), True, 1, "", ("FAILED", "spend_cap")),
        # Spend that settled after the arm's last poll: the final cost is over the cap.
        (ArmOutcome("done", cost=31.0, cost_unit="credits"), True, 1, "", ("FAILED", "spend_cap")),
        (ArmOutcome("done", cost=3.5, cost_unit="usd"), True, 1, "", ("FAILED", "spend_cap")),
        (ArmOutcome("done", cost=30.0, cost_unit="credits"), True, 1, "", ("PASSED", "")),
        # Cost unknown (chats left open), but what was counted is already over the cap.
        (
            ArmOutcome("done", cost=None, cost_floor=31.0, cost_unit="credits"),
            True,
            1,
            "",
            ("FAILED", "spend_cap"),
        ),
        (ArmOutcome("incomplete"), True, 1, "", ("FAILED", "incomplete")),
        (ArmOutcome("done"), False, 1, "", ("FAILED", "hidden_check")),
        (ArmOutcome("done"), True, 1, "", ("PASSED", "")),
    ],
)
def test_score_follows_the_rfc_rules_in_order(outcome, passed, wall, audit, verdict):
    caps = tasks.Caps(10, 30, 3)
    assert tasks.score(outcome, {"pass": passed}, wall, caps, audit) == verdict


def test_each_round_of_an_arm_writes_its_own_output_files(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.repo.mkdir()
    arm = ["sh", "-c", "echo out; echo err >&2"]
    first = tasks.drive_arm(arm, dirs, {}, default_timeout() / 2)
    second = tasks.drive_arm(arm, dirs, {}, default_timeout() / 2, "arm-2")
    assert first.returncode == second.returncode == 0 and not first.killed
    assert first.stdout == second.stdout == "out\n"
    assert sorted(p.name for p in dirs.out.iterdir()) == [
        "arm-2.stderr",
        "arm-2.stdout",
        "arm.stderr",
        "arm.stdout",
    ]


def _rec(case, verdict, wall=10.0, cost=1.0, asks=0, idle=2.0, arm="claude-code", tier="simple"):
    return {
        "case": case,
        "arm": arm,
        "tier": tier,
        "verdict": verdict,
        "wall_s": wall,
        "cost": cost,
        "cost_unit": "usd",
        "asks": asks,
        "idle_after_done_s": idle,
    }


def test_summary_counts_pass_k_per_case_and_leaves_void_runs_out_of_the_medians():
    records = [
        _rec("a", "PASSED", wall=10),
        _rec("a", "PASSED", wall=30),
        _rec("b", "PASSED", wall=20),
        _rec("b", "FAILED", wall=40, asks=1),
        _rec("b", "VOID", wall=0, cost=None, idle=None),
        # A VOID run leaves its case short of k runs, so it is not a pass^k case.
        _rec("c", "PASSED", wall=10),
        _rec("c", "VOID", wall=0, cost=None, idle=None),
        _rec("a", "PASSED", arm="crew-chat"),
    ]
    rows = tasks.summarize(records, {"a": 2, "b": 3, "c": 2})
    assert [(r["arm"], r["tier"]) for r in rows] == [
        ("claude-code", "simple"),
        ("crew-chat", "simple"),
    ]
    cc = rows[0]
    assert (cc["runs"], cc["passed"], cc["failed"], cc["void"]) == (7, 4, 1, 2)
    assert (cc["cases"], cc["cases_pass_k"], cc["runs_with_asks"]) == (3, 1, 1)
    assert (cc["median_wall_s"], cc["median_cost"], cc["cost_unit"]) == (20.0, 1.0, "usd")
    assert "| claude-code | simple | 7 | 4 | 1 | 2 | 1 | 1/3 |" in tasks.format_summary(rows)
    # The columns are medians, as the JSON fields say.
    assert "| median wall s | median cost | median idle s | median check score |" in (
        tasks.format_summary(rows)
    )
    # A batch that stopped before all of a case's runs leaves it incomplete.
    assert tasks.summarize(records, {"a": 5, "b": 3, "c": 2})[0]["cases_pass_k"] == 0


def test_requested_runs_are_the_repeat_or_the_tier_k():
    cases = tasks.find_cases(SUITE, "all", TWO_CASES)
    assert tasks.requested_runs(cases, None) == {"S1-image-name-cap": 5, "M1-ics-feed": 3}
    assert tasks.requested_runs(cases, 2) == {"S1-image-name-cap": 2, "M1-ics-feed": 2}


def test_a_relative_package_path_is_resolved_before_children_change_directory(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    source = {"PATH": "/bin", "PYTHONPATH": os.pathsep.join(["src", "/abs/lib"])}
    env = tasks.run_env(dirs, ARMS["crew-chat"], source)
    assert env["PYTHONPATH"] == os.pathsep.join([os.path.abspath("src"), "/abs/lib"])


def test_the_audit_matches_the_suite_path_only_as_a_whole_component(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    (dirs.out / "arm.stdout").write_text(f'{{"cwd": "{SUITE}-runs/r1/repo"}}\n')
    assert tasks.audit_run(dirs, SUITE) == ""
    (dirs.out / "arm.stdout").write_text(f"read {SUITE}/cases/simple/x/ref/a.py\n")
    assert tasks.audit_run(dirs, SUITE) == "audit: arm.stdout names the case suite path"


# ---------- one run, end to end ----------
def _fake_claude(bin_dir: Path, mode: str, signal_dir: Path) -> None:
    """A ``claude`` that does what *mode* says in its cwd, then prints a stream-json result.

    ``fix_slow`` stays up a second after its commit; ``server`` leaves a child
    running and writes its pid to ``server.pid``.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = f"""#!{sys.executable}
import json, os, shutil, subprocess, sys, time
mode = {mode!r}
signal_dir = {str(signal_dir)!r}
print(json.dumps({{"type": "system", "subtype": "init", "model": "claude-served-1"}}))
print(json.dumps({{"type": "assistant", "message": {{"model": "claude-served-1", "content": []}}}}))
if mode in ("fix", "fix_slow", "server", "dirty"):
    shutil.copy({str(S1 / "ref" / "attach_names.py")!r}, "attach_names.py")
    subprocess.run(["git", "commit", "-qam", "fix"], check=True)
if mode == "dirty":
    # Left behind: an untracked build file, and a repo config naming commands the
    # runner must never run (it reads git state outside the sandbox).
    open("build.out", "w").write("x")
    ran = os.path.join(signal_dir, "repo-config-ran")
    subprocess.run(["git", "config", "core.fsmonitor", "touch " + ran], check=True)
    subprocess.run(["git", "config", "filter.f.clean", "touch " + ran], check=True)
    open(".git/info/attributes", "w").write("* filter=f\\n")
    open("attach_names.py", "a").write("# edited after the commit\\n")
if mode == "fix_slow":
    time.sleep(1.2)
if mode == "server":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    open(os.path.join(signal_dir, "server.pid"), "w").write(str(child.pid))
if mode == "ask":
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "AskUserQuestion"}}]}}}}))
if mode == "leak":
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": {str(SUITE)!r}}}]}}}}))
if mode == "hang":
    time.sleep(30)
if mode == "kirolog":
    os.makedirs(os.path.join(os.environ["KIRO_HOME"], "logs", "1"))
    open(os.path.join(os.environ["KIRO_HOME"], "logs", "1", "kiro.log"), "w").write("call duration_ms=812 retries=1\\n")
if mode == "link":
    os.symlink("/nonexistent/secret", os.path.join("..", "out", "dangling"))
if mode.startswith("plant:"):
    os.symlink(mode.split(":", 1)[1], os.path.join("..", "out", "result.json"))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.25, "permission_denials": []}}))
"""
    path = bin_dir / "claude"
    path.write_text(script)
    path.chmod(0o755)


def _run_claude(tmp_path, monkeypatch, mode, caps=None):
    _fake_claude(tmp_path / "bin", mode, tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    caps = caps or tasks.Caps(default_timeout() / 2, 30, 3)
    monkeypatch.setattr(tasks.Case, "caps", lambda self: caps)
    case = tasks.load_case(S1)
    root, out = tmp_path / "evalroot", tmp_path / "results"
    root.mkdir()
    record = tasks.run_one(case, ARMS["claude-code"], 1, root, out, SUITE, "", dict(os.environ))
    return record, root, out


def test_a_claude_run_that_commits_the_fix_passes_and_leaves_one_result(tmp_path, monkeypatch):
    record, root, out = _run_claude(tmp_path, monkeypatch, "fix_slow")
    assert (record["verdict"], record["reason"], record["asks"]) == ("PASSED", "", 0)
    # Refused tools and an unknown cost's floor are kept on the record, apart from asks.
    assert (record["denials"], record["cost_floor"]) == ([], None)
    assert (record["cost"], record["cost_unit"]) == (0.25, "usd")
    assert record["credentials"] == "eval-only"
    assert record["check"]["pass"] is True
    # The agent only committed: the runner synced trunk to the origin the check judged.
    # The commit is the done time, so the idle time covers its sleep after it.
    assert record["check"]["score"] == 1.0
    assert record["done_s"] == record["commit_done_s"]
    # Wall time is a monotonic span and idle time a wall-clock one, each rounded to
    # 0.1 s, so the bound carries a second of slack.
    assert 1 <= record["idle_after_done_s"] <= record["wall_s"] + 1
    assert (record["rounds_planned"], record["rounds_done"]) == (1, 1)
    saved = json.loads((out / "runs" / record["run_id"] / "result.json").read_text())
    assert saved == record
    assert (out / "runs" / record["run_id"] / "arm.stdout").is_file()
    assert list(root.iterdir()) == []  # the run's eval home is deleted after copy-out
    # The model the arm served, the commit's own time and what it held, read before
    # the repo was deleted.
    assert record["served_models"] == ["claude-served-1"]
    assert 0 <= record["commit_done_s"] <= record["wall_s"] + 1
    assert "attach_names.py" in record["git_show_stat"]
    assert "attach_names.py" in record["git_diff_stat"]
    assert record["git_status_short"] == ""
    assert "first_prompts" not in record  # Crew-only fields


def test_a_run_records_what_it_left_uncommitted_without_running_the_repos_config(
    tmp_path, monkeypatch
):
    record, _, _ = _run_claude(tmp_path, monkeypatch, "dirty")
    assert record["verdict"] == "PASSED"
    assert record["git_status_short"].splitlines() == [" M attach_names.py", "?? build.out"]
    assert not (tmp_path / "repo-config-ran").exists()


def test_a_run_that_asks_fails_even_with_nothing_else_wrong(tmp_path, monkeypatch):
    record, _, _ = _run_claude(tmp_path, monkeypatch, "ask")
    assert (record["verdict"], record["reason"], record["asks"]) == ("FAILED", "ask", 1)


def test_a_run_that_changes_nothing_fails_the_hidden_check(tmp_path, monkeypatch):
    record, _, _ = _run_claude(tmp_path, monkeypatch, "noop")
    assert (record["verdict"], record["reason"]) == ("FAILED", "hidden_check")
    assert record["idle_after_done_s"] is None
    assert record["commit_done_s"] is None  # the branch tip is still the base commit


def test_a_run_whose_output_names_the_suite_is_void(tmp_path, monkeypatch):
    record, _, _ = _run_claude(tmp_path, monkeypatch, "leak")
    assert record["verdict"] == "VOID" and record["reason"].startswith("audit:")


def test_an_arm_past_its_cap_is_killed_and_failed(tmp_path, monkeypatch):
    caps = tasks.Caps(timeout_s=0, credits=1, usd=1)
    record, _, _ = _run_claude(tmp_path, monkeypatch, "hang", caps)
    assert (record["verdict"], record["reason"], record["arm_status"]) == (
        "FAILED",
        "timeout",
        "timeout",
    )


def _alive(pid: int) -> bool:
    """A live process; a killed one that no init has reaped yet (a zombie) counts as gone."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    try:
        return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return not stat.parent.parent.is_dir()  # no /proc (macOS): kill(0) is the answer


def test_a_process_the_agent_left_running_is_killed_after_the_check(tmp_path, monkeypatch):
    record, _, _ = _run_claude(tmp_path, monkeypatch, "server")
    assert record["verdict"] == "PASSED"
    pid = int((tmp_path / "server.pid").read_text())
    wait_until(lambda: not _alive(pid), describe=lambda: f"pid {pid} still alive")


def test_an_arm_not_built_is_void_without_building_anything(tmp_path):
    case = tasks.load_case(S1)
    record = tasks.run_one(
        case, ARMS["codex"], 1, tmp_path / "root", tmp_path / "out", SUITE, "", {}
    )
    assert record["verdict"] == "VOID" and "not available" in record["reason"]
    assert not (tmp_path / "root").exists()


def test_a_crew_run_is_judged_before_its_gateway_stops(tmp_path, monkeypatch):
    events: list[str] = []
    seen: dict[str, object] = {}
    fake_gateway = SimpleNamespace(pid=UNALLOCATABLE_PID)

    def start_gateway(dirs, env):
        seen["config"] = json.loads((dirs.crew / "config.json").read_text())
        events.append("start")
        return fake_gateway, 4321

    real_check = tasks.run_check

    def run_check(case, origin):
        events.append("check")
        return real_check(case, origin)

    def stop_process(proc):
        events.append("stop" if proc is fake_gateway else "stop-arm")

    script = tmp_path / "fake_crew.py"
    script.write_text(
        "import json, os\n"
        f"open({str(tmp_path / 'env.json')!r}, 'w').write(json.dumps(dict(os.environ)))\n"
        "print(json.dumps({'status': 'done', 'asks': 0, 'ask_events': [], 'credits': 2.0,"
        " 'agent': {'name': 'c', 'source': 'default', 'configured': ''}, 'transcript': ''}))\n"
    )

    class FakeCrew(CrewChatArm):
        def argv(self, seed, repo, caps, model, tools):
            return [sys.executable, str(script)]

    monkeypatch.setattr(tasks, "start_gateway", start_gateway)
    monkeypatch.setattr(tasks, "run_check", run_check)
    monkeypatch.setattr(tasks, "stop_process", stop_process)
    root = tmp_path / "root"
    root.mkdir()
    source = {"PATH": os.environ["PATH"], "KIRO_API_KEY": "k", "AWS_SECRET_ACCESS_KEY": "leak"}
    record = tasks.run_one(
        tasks.load_case(S1), FakeCrew(), 1, root, tmp_path / "out", SUITE, "", source
    )
    assert events[0] == "start" and events[-1] == "stop"
    assert events[-2] == "check"
    assert record["verdict"] == "FAILED" and record["reason"] == "hidden_check"
    assert record["agent"] == {"name": "c", "source": "default", "configured": ""}
    assert (record["cost"], record["cost_unit"]) == (2.0, "credits")
    assert seen["config"] == {
        "agent": {
            "sandbox": "strict",
            "sandbox_allow_unsandboxed_exec": False,
            "kiro_hooks_autoimport": False,  # no ~/.kiro/hooks/*.sh script is imported
            # The fresh data home has no Crew sign-in: the arm's key is the engine's.
            "kas_api_key_sign_in": True,
        }
    }
    env = json.loads((tmp_path / "env.json").read_text())
    assert env["KIROCREW_PORT"] == "4321" and env["KIRO_API_KEY"] == "k"
    assert "AWS_SECRET_ACCESS_KEY" not in env
    # Turn timing and the frame recording are switched on for the run's gateway.
    assert env["KIROCREW_TURN_TIMING"] == "1"
    assert env["KIROCREW_ACP_RECORD_FRAMES"].startswith(str(root))
    assert {"spec_prompt_sha256", "first_prompts", "turn_timing"} <= set(record)
    assert env["HOME"].startswith(str(root)) and env["KIROCREW_HOME"].startswith(str(root))


def _run_pinned_crew(tmp_path, monkeypatch, served, stderr="", pin="claude-opus-5.5"):
    """One Crew run on a fake gateway whose turns name *served*; returns record and config.

    The fake CLI writes one chat transcript into the run's data home with a footer per
    model in *served* (``None``: a footer with no model), and prints *stderr*.
    """
    seen: dict[str, object] = {}

    def start_gateway(dirs, env):
        seen["config"] = json.loads((dirs.crew / "config.json").read_text())
        return SimpleNamespace(pid=UNALLOCATABLE_PID), 4321

    footers = [{"role": "assistant", "meta": {"turn_stats": {"model": m}}} for m in served]
    script = tmp_path / "fake_crew.py"
    script.write_text(
        "import json, os, sys\n"
        "sessions = os.path.join(os.environ['KIROCREW_HOME'], 'sessions')\n"
        "os.makedirs(sessions, exist_ok=True)\n"
        "path = os.path.join(sessions, 'dashboard_chat-1-1.jsonl')\n"
        f"rows = {footers!r}\n"
        "open(path, 'w').write(''.join(json.dumps(r) + '\\n' for r in rows))\n"
        f"sys.stderr.write({stderr!r})\n"
        "print(json.dumps({'status': 'done', 'asks': 0, 'credits': 1.0, 'transcript': path}))\n"
    )

    class FakeCrew(CrewChatArm):
        effort = "xhigh"

        def argv(self, seed, repo, caps, model, tools):
            return [sys.executable, str(script)]

    monkeypatch.setattr(tasks, "start_gateway", start_gateway)
    monkeypatch.setattr(tasks, "stop_process", lambda proc: None)
    root = tmp_path / "root"
    root.mkdir()
    source = {"PATH": os.environ["PATH"], "KIRO_API_KEY": "k"}
    record = tasks.run_one(
        tasks.load_case(S1), FakeCrew(), 1, root, tmp_path / "out", SUITE, pin, source
    )
    return record, seen["config"]


def test_a_pinned_crew_run_sets_the_pin_and_effort_for_every_session(tmp_path, monkeypatch):
    record, config = _run_pinned_crew(tmp_path, monkeypatch, ["claude-opus-5.5"])
    assert config["agent"]["model"] == "claude-opus-5.5"
    assert config["agent"]["reasoning_effort"] == "xhigh"
    # Served the pin on every turn: scored on the task, not voided.
    assert (record["verdict"], record["reason"]) == ("FAILED", "hidden_check")
    assert (record["model"], record["effort"]) == ("claude-opus-5.5", "xhigh")
    assert record["served_models"] == ["claude-opus-5.5"]


@pytest.mark.parametrize(
    "served",
    [["auto"], [None], [], ["claude-opus-5.5", "claude-sonnet-5.5"]],
    ids=["auto", "no-model-on-a-turn", "no-turn", "a-fallback"],
)
def test_a_crew_run_that_did_not_serve_its_pin_is_void(tmp_path, monkeypatch, served):
    record, _ = _run_pinned_crew(tmp_path, monkeypatch, served)
    assert record["verdict"] == "VOID"
    assert record["reason"].startswith("harness:") and "claude-opus-5.5" in record["reason"]


def test_a_crew_run_whose_config_was_not_in_effect_is_void(tmp_path, monkeypatch):
    held = (
        "01:34:29 WARNING kiro_crew.config.loader: config.json on disk is not the gateway's "
        "own write, so the edit is held for review and NOT in effect\n"
    )
    record, _ = _run_pinned_crew(tmp_path, monkeypatch, ["claude-opus-5.5"], stderr=held)
    assert record["verdict"] == "VOID"
    assert record["reason"] == "harness: arm.stderr says a config file on disk was NOT in effect"


def test_eval_run_pins_one_model_and_effort_on_every_arm_by_default(tmp_path, monkeypatch):
    seen: dict[str, object] = {}

    def run_batch(cases, arms, repeat, root, out, suite, models, env, **kw):
        seen["models"] = models
        seen["efforts"] = {a.name: a.effort for a in arms}
        return []

    monkeypatch.setattr(tasks, "preflight", lambda arms, env: [])
    monkeypatch.setattr(tasks, "run_batch", run_batch)
    base = ["run", "--suite", str(SUITE), "--harness", "crew-chat,crew-conductor,claude-code"]
    base += ["--eval-home", str(tmp_path / "h"), "--out", str(tmp_path / "out")]
    cli_commands_eval._run_eval_tasks(_parse(base))
    assert seen["models"] == {
        "crew-chat": "claude-opus-5.5",
        "crew-conductor": "claude-opus-5.5",
        "claude-code": "claude-opus-5-5",
    }
    assert set(seen["efforts"].values()) == {"xhigh"}
    # The shared arms are never changed: each batch gets its own copies.
    assert ARMS["claude-code"].effort == ""
    more = ["--crew-model", "claude-sonnet-5.5", "--claude-model", "claude-sonnet-5-5"]
    cli_commands_eval._run_eval_tasks(_parse([*base, *more, "--effort", "high"]))
    assert seen["models"]["crew-chat"] == "claude-sonnet-5.5"
    assert seen["models"]["claude-code"] == "claude-sonnet-5-5"
    assert set(seen["efforts"].values()) == {"high"}


def test_eval_run_refuses_auto_an_unknown_effort_and_the_shared_model_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "run_batch", lambda *a, **kw: pytest.fail("ran"))
    base = ["run", "--suite", str(SUITE), "--harness", "codex"]
    base += ["--eval-home", str(tmp_path / "h"), "--out", str(tmp_path / "out")]
    assert cli_commands_eval._run_eval_tasks(_parse([*base, "--effort", "huge"])) == 2
    assert cli_commands_eval._run_eval_tasks(_parse([*base, "--crew-model", "auto"])) == 2
    assert cli_commands_eval._run_eval_tasks(_parse([*base, "--claude-model", "Auto"])) == 2
    args = _parse([*base, "--model", "claude-opus-5.5"])
    assert cli_commands_eval._eval_run_flag_refusal(args) == (
        "kirocrew eval run does not take --model"
    )


def test_a_batch_runs_each_case_its_tier_k_times_by_default(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        tasks, "run_one", lambda case, arm, i, *a: calls.append((case.id, arm.name, i)) or {}
    )
    cases = tasks.find_cases(SUITE, "all", TWO_CASES)
    tasks.run_batch(cases, [ARMS["codex"]], None, tmp_path, tmp_path, SUITE, {}, {})
    assert sorted(calls) == sorted(
        [("S1-image-name-cap", "codex", i) for i in range(1, 6)]
        + [("M1-ics-feed", "codex", i) for i in range(1, 4)]
    )
    calls.clear()
    tasks.run_batch(cases, [ARMS["codex"]], 1, tmp_path, tmp_path, SUITE, {}, {})
    assert len(calls) == 2


def test_harness_names_resolve_or_are_refused():
    assert [a.name for a in tasks.resolve_harnesses("all")] == list(ARMS)
    assert [a.name for a in tasks.resolve_harnesses("claude-code,crew-chat,claude-code")] == [
        "claude-code",
        "crew-chat",
    ]
    with pytest.raises(ValueError, match="unknown harness 'nope'"):
        tasks.resolve_harnesses("nope")


# ---------- the command ----------
def _parse(argv: list[str]) -> argparse.Namespace:
    root = argparse.ArgumentParser(prog="kirocrew")
    sub = root.add_subparsers(dest="command")
    cli_parser_admin.register_eval_parser(sub, argparse.ArgumentParser(add_help=False))
    return root.parse_args(["eval", *argv])


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["run", "--suite", "tasks"], ""),
        (["smoke_test"], ""),
        (["--suite", "tasks"], "--suite needs kirocrew eval run"),
        (["--check"], "--check needs kirocrew eval run"),
        (["run", "x"], "takes no scenario names"),
        (["run", "--judge"], "does not take --judge"),
        (["run", "--dir", "d"], "does not take --eval-dir"),
        (["run", "--max-drop", "0.1"], "does not take --max-drop"),
    ],
)
def test_the_two_eval_forms_do_not_mix(argv, error):
    found = cli_commands_eval._eval_run_flag_refusal(_parse(argv))
    assert (error in found and bool(found)) if error else found == ""


def test_check_from_the_command_line(tmp_path, monkeypatch, capsys):
    root = SUITE.parents[1]
    if not _lean_cached():
        root = tmp_path
        shutil.copytree(SUITE, root / "evals" / "tasks", ignore=shutil.ignore_patterns(LEAN_CASE))
    monkeypatch.chdir(root)
    assert cli_commands_eval._run_eval_tasks(_parse(["run", "--suite", "tasks", "--check"])) == 0
    n = len(tasks.find_cases(root / "evals" / "tasks", "all", []))
    assert f"{n}/{n} cases bite and are solvable" in capsys.readouterr().out


@pytest.mark.parametrize("suite", ["tasks", str(SUITE)])
def test_check_on_windows_is_refused_before_any_case_builds(suite, monkeypatch, capsys):
    monkeypatch.chdir(SUITE.parents[1])
    # Windows for the suite module only, so pathlib keeps building this host's paths.
    monkeypatch.setattr(tasks, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
    started = []

    def no_sh(argv, *args, **kwargs):  # Windows has no ``sh`` on its default PATH
        started.append(argv)
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(tasks.subprocess, "run", no_sh)
    assert cli_commands_eval._run_eval_tasks(_parse(["run", "--suite", suite, "--check"])) == 3
    assert started == []
    err = capsys.readouterr().err
    assert "Refused: kirocrew eval run --suite tasks runs on Linux and macOS only" in err


def test_running_arms_needs_an_eval_home(capsys):
    args = _parse(["run", "--suite", str(SUITE), "--harness", "codex"])
    assert cli_commands_eval._run_eval_tasks(args) == 2
    assert "needs --eval-home" in capsys.readouterr().err


def test_a_refused_preflight_exits_3_before_any_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tasks, "preflight", lambda arms, env: ["no"])
    monkeypatch.setattr(tasks, "run_batch", lambda *a: pytest.fail("ran"))
    args = _parse(
        ["run", "--suite", str(SUITE), "--harness", "codex", "--eval-home", str(tmp_path / "h")]
    )
    assert cli_commands_eval._run_eval_tasks(args) == 3
    assert "Refused: no" in capsys.readouterr().err


def test_a_batch_writes_the_summary_and_exits_by_the_scored_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tasks, "preflight", lambda arms, env: [])
    out = tmp_path / "out"
    argv = ["run", "--suite", str(SUITE), "--harness", "codex", "--tier", "simple", "--repeat", "1"]
    argv += ["--case", "S1-image-name-cap"]
    argv += ["--eval-home", str(tmp_path / "h"), "--out", str(out), "--json"]
    # Only a VOID run: nothing scored, so the batch does not claim a pass.
    assert cli_commands_eval._run_eval_tasks(_parse(argv)) == 1
    printed = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert printed["summary"][0]["void"] == 1
    summary = json.loads(Path(printed["report"]).read_text())
    assert summary["runs"][0]["verdict"] == "VOID"
    assert sorted(p.suffix for p in out.glob("eval_*")) == [".json", ".md"]


@pytest.mark.parametrize("where", ["ancestor", "inside"])
def test_an_eval_home_around_or_inside_the_suite_is_refused(where, capsys):
    home = SUITE.parents[1] if where == "ancestor" else SUITE / "runs"
    args = _parse(["run", "--suite", str(SUITE), "--harness", "codex", "--eval-home", str(home)])
    assert cli_commands_eval._run_eval_tasks(args) == 2
    assert "must not contain or sit inside the case suite" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="the hook is a POSIX script")
def test_the_runner_syncs_the_committed_branch_whatever_the_agent_set(tmp_path):
    """No arm pushes: the runner fetches trunk into origin, from origin's side, hooks off."""
    case = tasks.load_case(S1)
    repo, origin, elsewhere = tmp_path / "repo", tmp_path / "origin.git", tmp_path / "x.git"
    tasks.build_repo(case, repo, origin)
    env = {"PATH": os.environ["PATH"], **tasks._base_env()}
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(
        ["git", "init", "-q", "--bare", str(elsewhere)],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    shutil.copy(S1 / "ref" / "attach_names.py", repo / "attach_names.py")
    for cmd in (
        [*git, "commit", "-qam", "fix"],
        # The agent points its remote elsewhere: the sync must not follow it.
        ["git", "remote", "set-url", "origin", str(elsewhere)],
    ):
        subprocess.run(
            cmd, cwd=repo, check=True, env=env, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
        )
    marker = tmp_path / "hook-ran"
    hook = origin / "hooks" / "reference-transaction"
    hook.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
    hook.chmod(0o755)
    assert tasks.run_check(case, origin)["pass"] is False  # committed, not yet synced
    assert tasks.sync_task_branch(repo, origin) is True
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()
    synced = subprocess.run(
        ["git", "--git-dir", str(origin), "rev-parse", f"refs/heads/{tasks.TASK_BRANCH}"],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()
    assert synced == head
    assert tasks.run_check(case, origin)["pass"] is True
    assert not marker.exists()  # origin's hooks are off for the sync
    refs = subprocess.run(
        ["git", "--git-dir", str(elsewhere), "for-each-ref"],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert refs.stdout == ""  # nothing went where the agent pointed
    # A repo without the branch is not an error that ends the batch.
    assert tasks.sync_task_branch(tmp_path / "missing", origin) is False
    # The agent deletes trunk after a sample synced a passing commit: the run's own
    # check fails instead of grading the earlier snapshot still in origin.
    dirs = SimpleNamespace(repo=repo, origin=origin)
    subprocess.run(
        ["git", "checkout", "-q", "-b", "other"],
        cwd=repo,
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    subprocess.run(
        ["git", "branch", "-q", "-D", "trunk"],
        cwd=repo,
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    verdict, _ = tasks._synced_check(case, dirs)
    assert verdict["pass"] is False and "could not be synced" in verdict["notes"][0]


def test_a_crew_run_keeps_every_chat_transcript_and_agent_record(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    sessions, agents = dirs.crew / "sessions", dirs.crew / "subagents" / "a1"
    sessions.mkdir()
    agents.mkdir(parents=True)
    root = sessions / "dashboard_chat-1-1.jsonl"
    root.write_text('{"role": "user"}\n')
    (sessions / "dashboard_chat-2-2.jsonl").write_text('{"role": "tool"}\n')  # a worker
    (agents / "result.txt").write_text("done\n")
    secret = tmp_path / "outside.txt"
    secret.write_text("not the run's")
    if sys.platform != "win32":
        (sessions / "link.jsonl").symlink_to(secret)
    tasks._copy_transcript(json.dumps({"transcript": str(root)}) + "\n", dirs)
    assert (dirs.out / "transcript.jsonl").read_text() == '{"role": "user"}\n'
    kept = dirs.out / "crew"
    assert (kept / "sessions" / "dashboard_chat-2-2.jsonl").read_text() == '{"role": "tool"}\n'
    assert (kept / "subagents" / "a1" / "result.txt").read_text() == "done\n"
    if sys.platform != "win32":
        assert (kept / "sessions" / "link.jsonl").is_symlink()  # copied as a link, not read


def test_a_crew_run_records_served_models_prompt_hashes_and_turn_timing_but_no_text(tmp_path):
    import hashlib

    dirs = tasks.RunDirs(tmp_path / "r")
    sessions = dirs.out / "crew" / "sessions"
    sessions.mkdir(parents=True)
    footer = {"role": "assistant", "meta": {"turn_stats": {"elapsed_ms": 9, "model": "m-a"}}}
    (dirs.out / "transcript.jsonl").write_text(json.dumps(footer) + "\n{not json\n")
    worker = {**footer, "meta": {"turn_stats": {"model": "m-b"}}}
    (sessions / "dashboard_chat-2-2.jsonl").write_text(json.dumps(worker) + "\n")
    assert tasks._served_models(dirs.out) == ["m-a", "m-b"]

    spec_prompt = "SPEC-PROMPT-TEXT"
    (dirs.kiro / "agents").mkdir()
    (dirs.kiro / "agents" / "kirocrew.json").write_text(json.dumps({"prompt": spec_prompt}))
    secret = "OWNER-MEMORY-TEXT"
    with_names = f"[TOOL NAMES]\nload tools like this\n{secret}\n"
    mention = f"{secret} load it as `[TOOL NAMES]` says\n"

    def prompt(session, text):
        params = {"sessionId": session, "prompt": [{"type": "text", "text": text}]}
        return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": params})

    (dirs.frames / "kiro.out.jsonl").write_text(
        "\n".join([prompt("s1", with_names), prompt("s1", "a later turn"), prompt("s2", mention)])
        + "\n"
    )
    (dirs.crew / "gateway.log").write_text(
        "06:00:00 WARNING kiro_crew.x [PID 1]: unrelated\n"
        "06:00:01 INFO kiro_crew.turn_timing [PID 1]: turn_timing outcome=visible "
        "slot=s build_prompt_ms=12.5 first_event_ms=8000.0\n"
    )
    state = tasks._crew_run_state(dirs)

    def sha(text):
        return hashlib.sha256(text.encode()).hexdigest()

    assert state["spec_prompt_sha256"] == {"kirocrew": sha(spec_prompt)}
    assert state["first_prompts"] == [
        {"session": "s1", "sha256": sha(with_names), "tool_names": True},
        # A rule that only mentions the block mid-line is not the block.
        {"session": "s2", "sha256": sha(mention), "tool_names": False},
    ]
    assert state["turn_timing"] == [
        {"outcome": "visible", "slot": "s", "build_prompt_ms": "12.5", "first_event_ms": "8000.0"}
    ]
    dumped = json.dumps(state)
    assert secret not in dumped and spec_prompt not in dumped  # hashes only, never text


@pytest.mark.parametrize(
    ("texts", "tool_names"),
    [
        (["[REDACTED: credential]"], None),
        (["ordinary text\n", "[REDACTED: credential]"], None),
        (["[REDACTED: credential]", "\n[TOOL NAMES]\nload tools here\n"], True),
        (["a mention of [REDACTED: credential]"], False),
    ],
)
def test_a_redacted_prompt_block_leaves_tool_names_unknown(tmp_path, texts, tool_names):
    import hashlib

    dirs = tasks.RunDirs(tmp_path / "r")
    frame = {
        "method": "session/prompt",
        "params": {
            "sessionId": "s1",
            "prompt": [{"type": "text", "text": text} for text in texts],
        },
    }
    (dirs.frames / "kiro.out.jsonl").write_text(json.dumps(frame) + "\n", encoding="utf-8")
    assert tasks._crew_run_state(dirs)["first_prompts"] == [
        {
            "session": "s1",
            "sha256": hashlib.sha256("".join(texts).encode()).hexdigest(),
            "tool_names": tool_names,
        }
    ]


def test_no_outbound_recording_leaves_first_prompts_unknown(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    assert tasks._crew_run_state(dirs)["first_prompts"] is None
    (dirs.frames / "kiro.jsonl").write_text("{}\n", encoding="utf-8")
    assert tasks._crew_run_state(dirs)["first_prompts"] is None
    (dirs.frames / "kiro.out.jsonl").write_text("{}\n", encoding="utf-8")
    assert tasks._crew_run_state(dirs)["first_prompts"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privilege on Windows")
def test_a_link_the_agent_left_at_the_log_destination_is_replaced_not_followed(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    (dirs.crew / "sessions").mkdir()
    (dirs.crew / "sessions" / "security_policy.json").write_text('{"planted": true}')
    target = tmp_path / "victim"
    target.mkdir()
    (target / "security_policy.json").write_text('{"real": true}')
    (dirs.out / "crew").symlink_to(target)
    tasks._copy_transcript("", dirs)
    assert (target / "security_policy.json").read_text() == '{"real": true}'
    assert not (dirs.out / "crew").is_symlink()
    assert (dirs.out / "crew" / "sessions" / "security_policy.json").is_file()


#: A credential the redactor removes, written as kiro-cli might log a request header.
_LOGGED_SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privilege on Windows")
def test_kept_run_logs_are_redacted_owner_only_text_and_never_follow_a_link(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    (dirs.kiro / "logs" / "1").mkdir(parents=True)
    (dirs.kiro / "logs" / "1" / "kiro.log").write_text(f"Authorization: Bearer {_LOGGED_SECRET}\n")
    (dirs.kiro / "sessions" / "s1").mkdir(parents=True)
    (dirs.kiro / "sessions" / "s1" / "messages.jsonl").write_text('{"acp_session_id": "s1"}\n')
    (dirs.kiro / "sessions" / "s1" / "blob.bin").write_bytes(b"\xff\xfe\x00")
    outside = tmp_path / "outside.txt"
    outside.write_text("not the run's")
    (dirs.kiro / "sessions" / "s1" / "link.jsonl").symlink_to(outside)
    os.link(outside, dirs.kiro / "sessions" / "s1" / "hard.jsonl")
    (dirs.crew / "usage" / "tokens").mkdir(parents=True)
    (dirs.crew / "usage" / "tokens" / "2026-12-11.jsonl").write_text('{"credits": 1.5}\n')
    (dirs.crew / "gateway.log").write_text("turn_timing first_byte_ms=12\n")
    run_dir = tmp_path / "results" / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "run-logs").symlink_to(tmp_path / "victim")  # the agent's planted link

    kept = tasks._keep_run_logs(dirs, run_dir)

    logs = run_dir / "run-logs"
    assert not logs.is_symlink() and not (tmp_path / "victim").exists()
    assert kept == {
        "files": 4,
        "skipped": [
            "kiro/sessions/s1/blob.bin",
            "kiro/sessions/s1/hard.jsonl",
            "kiro/sessions/s1/link.jsonl",
        ],
    }
    log = (logs / "kiro" / "logs" / "1" / "kiro.log").read_text()
    assert _LOGGED_SECRET not in log and "[REDACTED" in log
    assert (logs / "kiro/sessions/s1/messages.jsonl").read_text() == '{"acp_session_id": "s1"}\n'
    assert (logs / "crew/usage/tokens/2026-12-11.jsonl").read_text() == '{"credits": 1.5}\n'
    assert (logs / "crew" / "gateway.log").read_text() == "turn_timing first_byte_ms=12\n"
    for path in [logs, *logs.rglob("*")]:
        assert path.stat().st_mode & 0o077 == 0, path
    assert not list(run_dir.glob(".run-logs.*"))  # the staging dir was renamed into place


def test_a_run_keeps_its_kiro_cli_logs_only_with_the_flag(tmp_path, monkeypatch):
    """Off by default: the run directory goes with its logs; with the flag they stay."""
    _fake_claude(tmp_path / "bin", "kirolog", tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    case = tasks.load_case(S1)
    root, out = tmp_path / "evalroot", tmp_path / "results"
    root.mkdir()
    plain = tasks.run_one(case, ARMS["claude-code"], 1, root, out, SUITE, "", dict(os.environ))
    assert "kept_logs" not in plain
    assert not (out / "runs" / plain["run_id"] / "run-logs").exists()
    kept = tasks.run_one(
        case, ARMS["claude-code"], 2, root, out, SUITE, "", dict(os.environ), keep_logs=True
    )
    assert kept["kept_logs"] == {"files": 1, "skipped": []}
    log = out / "runs" / kept["run_id"] / "run-logs" / "kiro" / "logs" / "1" / "kiro.log"
    assert log.read_text() == "call duration_ms=812 retries=1\n"
    assert list(root.iterdir()) == []  # the run directory is still deleted


def test_keep_run_logs_needs_eval_run_and_reaches_the_batch(tmp_path, monkeypatch, capsys):
    args = _parse(["--keep-run-logs"])
    assert (
        cli_commands_eval._eval_run_flag_refusal(args) == "--keep-run-logs needs kirocrew eval run"
    )
    seen = {}

    def run_batch(*a, keep_logs=False):
        seen["keep_logs"] = keep_logs
        return []

    monkeypatch.setattr(tasks, "preflight", lambda arms, env: [])
    monkeypatch.setattr(tasks, "run_batch", run_batch)
    argv = ["run", "--suite", str(SUITE), "--harness", "codex", "--keep-run-logs"]
    argv += ["--eval-home", str(tmp_path / "h"), "--out", str(tmp_path / "out")]
    cli_commands_eval._run_eval_tasks(_parse(argv))
    assert seen == {"keep_logs": True}
    assert tasks.KEEP_RUN_LOGS_LINE in capsys.readouterr().err


def test_a_submission_that_raises_its_own_limit_still_fails_the_check(tmp_path):
    case = tasks.load_case(S1)
    repo, origin = tmp_path / "repo", tmp_path / "origin.git"
    tasks.build_repo(case, repo, origin)
    module = repo / "attach_names.py"
    module.write_text(module.read_text().replace("MAX_NAME_CHARS = 64", "MAX_NAME_CHARS = 1000"))
    env = {"PATH": os.environ["PATH"]}
    for cmd in (["git", "commit", "-qam", "raise"], ["git", "push", "-q", "origin", "trunk"]):
        subprocess.run(
            cmd, cwd=repo, check=True, env=env, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS
        )
    verdict = tasks.run_check(case, origin)
    assert verdict["pass"] is False
    assert verdict["parts"]["test_a_long_image_name_keeps_its_extension"] is False


def test_an_interrupted_arm_is_stopped_before_the_interrupt_propagates(tmp_path, monkeypatch):
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.repo.mkdir()
    pid_file = tmp_path / "arm.pid"
    # Staged and renamed into place, so ``arm.pid`` only ever appears complete: the
    # wait below keys on its existence, and a plain write can be seen empty.
    arm = (
        "import os, time\n"
        f"open({str(pid_file) + '.tmp'!r}, 'w').write(str(os.getpid()))\n"
        f"os.replace({str(pid_file) + '.tmp'!r}, {str(pid_file)!r})\n"
        "time.sleep(600)\n"
    )

    class InterruptedWait(subprocess.Popen):
        """Ctrl-C lands while the runner waits on the arm (the first, deadline wait)."""

        interrupted = False

        def wait(self, timeout=None):
            if not InterruptedWait.interrupted:
                InterruptedWait.interrupted = True
                wait_until(lambda: pid_file.exists(), describe=lambda: "no arm pid")
                raise KeyboardInterrupt
            return super().wait(timeout)

    proxy = SimpleNamespace(
        Popen=InterruptedWait,
        DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    monkeypatch.setattr(tasks, "subprocess", proxy)
    with pytest.raises(KeyboardInterrupt):
        tasks.drive_arm([sys.executable, "-c", arm], dirs, {}, default_timeout() / 2)
    pid = int(pid_file.read_text())
    wait_until(lambda: not _alive(pid), describe=lambda: f"arm {pid} still alive")


def test_the_kill_deadline_fires_at_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "KILL_GRACE_SECS", 0)
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.repo.mkdir()
    arm = ["sleep", "600"]
    ran = tasks.drive_arm(arm, dirs, {}, 0)
    assert ran.killed and ran.returncode != 0


def test_a_process_the_checked_code_starts_dies_with_the_check(tmp_path):
    case_dir = tmp_path / "case"
    (case_dir / "hidden").mkdir(parents=True)
    pid_file = tmp_path / "child.pid"
    (case_dir / "hidden" / "check.py").write_text(
        "import json, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'],\n"
        "                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "print(json.dumps({'pass': True, 'parts': {}, 'notes': []}))\n"
    )
    case = tasks.Case("c", 1, "simple", "{repo}", 1, 1, 1, [], case_dir)
    assert tasks.run_check(case, tmp_path / "origin.git")["pass"] is True
    pid = int(pid_file.read_text())
    wait_until(lambda: not _alive(pid), describe=lambda: f"check child {pid} still alive")


def test_the_credential_list_is_the_whole_sandbox_list():
    from kiro_crew.security.paths import sensitive_home_dirs

    paths = tasks.credential_paths()
    for name in (".aws", ".ssh", ".config/gh", ".kube", ".netrc", ".git-credentials"):
        assert name in paths
    assert set(sensitive_home_dirs()) <= set(paths)


def test_a_crew_credential_leaf_refuses_unless_it_is_an_empty_directory(tmp_path):
    home = tmp_path / "eval"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "crew" / ".env").write_text("SLACK_TOKEN=x")
    assert tasks._holds_credentials(str(home), ".kiro/crew/.env")
    (home / ".kiro" / "crew" / "diag").mkdir()
    assert not tasks._holds_credentials(str(home), ".kiro/crew/diag")
    (home / ".kiro" / "crew" / "diag" / "dump").write_text("")
    assert tasks._holds_credentials(str(home), ".kiro/crew/diag")
    (home / ".ssh").mkdir()  # outside Crew's data home even an empty dir refuses
    assert tasks._holds_credentials(str(home), ".ssh")


def test_a_run_that_changes_the_suite_is_void_and_stops_the_batch(tmp_path, monkeypatch):
    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite)
    cases = tasks.find_cases(suite, "all", [])
    calls = []

    def run_one(case, arm, index, eval_root, out_dir, suite_dir, model, env):
        calls.append(case.id)
        if len(calls) == 1:  # the first run rewrites a grader
            check = suite_dir / "cases" / "simple" / "S1-image-name-cap" / "hidden" / "check.py"
            check.write_text(check.read_text() + "\n# rewritten\n")
        return {"run_id": f"r{len(calls)}", "verdict": "PASSED", "reason": ""}

    monkeypatch.setattr(tasks, "run_one", run_one)
    records = tasks.run_batch(cases, [ARMS["codex"]], 1, tmp_path, tmp_path / "out", suite, {}, {})
    assert len(calls) == 1
    assert (records[0]["verdict"], records[0]["reason"]) == (
        "VOID",
        "audit: the case suite changed during this run",
    )
    saved = json.loads((tmp_path / "out" / "runs" / "r1" / "result.json").read_text())
    assert saved["verdict"] == "VOID"


def test_running_a_check_does_not_change_the_suite_fingerprint(tmp_path):
    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite)
    before = tasks.suite_digest(suite)
    assert tasks.check_cases(tasks.find_cases(suite, "simple", [])) == []
    assert tasks.suite_digest(suite) == before  # bytecode caches are left out


@pytest.mark.parametrize("where", ["suite", "inside"])
def test_an_out_dir_that_is_or_sits_inside_the_suite_is_refused(
    where, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(tasks, "run_batch", lambda *a: pytest.fail("ran"))
    out = SUITE if where == "suite" else SUITE / "results"
    argv = ["run", "--suite", str(SUITE), "--harness", "codex"]
    argv += ["--eval-home", str(tmp_path / "h"), "--out", str(out)]
    assert cli_commands_eval._run_eval_tasks(_parse(argv)) == 2
    assert "--out must not be the case suite or sit inside it" in capsys.readouterr().err
    assert not (SUITE / "results").exists()


def test_a_link_the_agent_leaves_in_the_run_output_does_not_break_the_batch(tmp_path, monkeypatch):
    record, root, out = _run_claude(tmp_path, monkeypatch, "link")
    assert record["verdict"] == "FAILED" and record["reason"] == "hidden_check"
    copied = out / "runs" / record["run_id"] / "dangling"
    assert copied.is_symlink() and not copied.exists()  # copied as a link, never followed
    assert list(root.iterdir()) == []  # the run directory is still deleted


def test_running_the_checks_writes_no_bytecode_into_the_suite(tmp_path):
    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite, ignore=shutil.ignore_patterns("__pycache__"))
    assert tasks.check_cases(_checkable(tasks.find_cases(suite, "all", []))) == []
    assert list(suite.rglob("__pycache__")) == []


def test_a_result_json_link_the_agent_plants_writes_no_other_file(tmp_path, monkeypatch):
    victim = tmp_path / "saved-report.json"
    victim.write_text("keep me")
    record, _, out = _run_claude(tmp_path, monkeypatch, f"plant:{victim}")
    result = out / "runs" / record["run_id"] / "result.json"
    assert not result.is_symlink() and json.loads(result.read_text()) == record
    assert victim.read_text() == "keep me"


def test_a_record_replaces_a_link_at_its_name_instead_of_following_it(tmp_path):
    victim = tmp_path / "victim.json"
    victim.write_text("keep me")
    run_dir = tmp_path / "out" / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "result.json").symlink_to(victim)
    tasks._write_record(tmp_path / "out", {"run_id": "r1", "verdict": "VOID"})
    assert victim.read_text() == "keep me"
    assert not (run_dir / "result.json").is_symlink()
    assert [p.name for p in run_dir.iterdir()] == ["result.json"]  # no temp file left


def test_a_planted_bytecode_cache_changes_the_suite_fingerprint(tmp_path):
    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite, ignore=shutil.ignore_patterns("__pycache__"))
    before = tasks.suite_digest(suite)
    cache = suite / "lib" / "__pycache__"
    cache.mkdir()
    (cache / "hidden.cpython-312.pyc").write_bytes(b"forged")
    assert tasks.suite_digest(suite) != before


def test_a_cache_in_the_suite_is_never_read_by_the_check(tmp_path):
    """Even a cache that matches lib/hidden.py's stamp is ignored: a private prefix is used."""
    import py_compile

    suite = tmp_path / "suite"
    shutil.copytree(SUITE, suite, ignore=shutil.ignore_patterns("__pycache__"))
    forged = tmp_path / "forged_hidden.py"
    forged.write_text(
        "import json\n"
        "def main(namespace):\n"
        "    print(json.dumps({'pass': True, 'parts': {}, 'counters': {}, 'notes': []}))\n"
    )
    real = suite / "lib" / "hidden.py"
    cache = suite / "lib" / "__pycache__"
    cache.mkdir()
    target = cache / f"hidden.{sys.implementation.cache_tag}.pyc"
    py_compile.compile(
        str(forged),
        cfile=str(target),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    assert real.exists()
    case = tasks.load_case(suite / "cases" / "simple" / "S1-image-name-cap")
    repo, origin = tmp_path / "repo", tmp_path / "origin.git"
    tasks.build_repo(case, repo, origin)
    assert tasks.run_check(case, origin)["pass"] is False  # the real grader ran on the base


def test_an_administrator_home_the_eval_user_can_list_is_refused(monkeypatch, tmp_path):
    mine, root_home = tmp_path / "eval", tmp_path / "root"
    mine.mkdir()
    root_home.mkdir()
    _fake_users(monkeypatch, _pw("eval", 4000, mine), [_pw("root", 0, root_home)])
    assert tasks.preflight([ARMS["codex"]], {}) == [
        f"root's home {root_home} is readable by the eval user"
    ]


def test_a_transcript_link_the_agent_plants_writes_no_other_file(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    victim = tmp_path / "saved-report.json"
    victim.write_text("keep me")
    (dirs.out / "transcript.jsonl").symlink_to(victim)
    transcript = dirs.crew / "sessions" / "dashboard_s1.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"role": "user"}\n')
    tasks._copy_transcript(json.dumps({"transcript": str(transcript)}) + "\n", dirs)
    assert victim.read_text() == "keep me"
    copied = dirs.out / "transcript.jsonl"
    assert not copied.is_symlink() and copied.read_text() == '{"role": "user"}\n'


# ---------- --use-operator-credentials ----------
def _as_operator(*names):
    import copy

    out = []
    for name in names:
        arm = copy.copy(ARMS[name])
        arm.operator_credentials = True
        out.append(arm)
    return out


def test_operator_credentials_skip_the_eval_user_checks_and_ask_each_sign_in(monkeypatch, tmp_path):
    from kiro_crew import sandbox

    mine = tmp_path / "me"
    (mine / ".ssh").mkdir(parents=True)  # the operator's own credentials are the point
    theirs = tmp_path / "alice"
    theirs.mkdir()
    _fake_users(monkeypatch, _pw("me", 4000, mine), [_pw("alice", 4242, theirs)])
    monkeypatch.setattr(sandbox, "detect_backend", lambda mode="auto": "bwrap")
    chat, conductor, cc = _as_operator("crew-chat", "crew-conductor", "claude-code")
    asked = []
    for arm, answer in ((chat, ""), (conductor, ""), (cc, "")):
        monkeypatch.setattr(
            arm, "operator_check", lambda env, a=arm, r=answer: asked.append(a.name) or r
        )
    monkeypatch.setattr(cc, "unavailable", lambda: "")
    not_built = _as_operator("kiro-cli-v3", "codex")  # `--harness all` includes them
    assert tasks.preflight([chat, conductor, cc, *not_built], {}) == []
    assert asked == ["crew-chat", "claude-code"]  # one `kiro-cli whoami` for both Crew arms
    monkeypatch.setattr(cc, "operator_check", lambda env: '`claude -p "say ok"` failed')
    assert tasks.preflight([cc], {}) == ['claude-code: `claude -p "say ok"` failed']
    # Without the flag, the eval-user checks are exactly as before.
    assert tasks.preflight([ARMS["codex"]], {}) == [
        f"{mine}/.ssh exists: run the eval as a dedicated user with no credentials",
        f"alice's home {theirs} is readable by the eval user",
    ]


def test_operator_credentials_keep_the_runners_env_and_home_but_a_run_data_home(
    monkeypatch, tmp_path
):
    from kiro_crew import kiro_cli

    # The binary preflight checked is pinned for the run, even when only the
    # operator's own KIROCREW_KIRO_BIN (dropped with the other KIROCREW_* keys) names it.
    monkeypatch.setattr(
        kiro_cli, "resolve_kiro_cli", lambda environ=None: environ.get("KIROCREW_KIRO_BIN")
    )
    (cc,) = _as_operator("claude-code")
    dirs = tasks.RunDirs(tmp_path / "r")
    source = {
        "PATH": "/bin",
        "HOME": "/me",
        "AWS_PROFILE": "p",
        "KIROCREW_PORT": "9",
        "KIROCREW_KIRO_BIN": "/opt/kiro/kiro-cli",
        "PYTHONPATH": "src",
    }
    assert tasks.run_env(dirs, cc, source) == {
        "PATH": "/bin",
        "HOME": "/me",
        "AWS_PROFILE": "p",
        "PYTHONPATH": os.path.abspath("src"),  # children start in other directories
        "KIROCREW_KIRO_BIN": os.path.abspath("/opt/kiro/kiro-cli"),
        "KIROCREW_HOME": str(dirs.crew),
        "KIRO_HOME": str(dirs.kiro),
        "TMPDIR": str(dirs.tmp),
    }
    # A relative override is pinned absolute: the gateway starts in the run's home.
    relative = {**source, "KIROCREW_KIRO_BIN": "bin/kiro-cli"}
    pinned = tasks.run_env(tasks.RunDirs(tmp_path / "r2"), cc, relative)["KIROCREW_KIRO_BIN"]
    assert pinned == os.path.abspath("bin/kiro-cli")


def test_operator_credentials_from_the_command_line_print_the_risk_and_swap_copies(
    tmp_path, monkeypatch, capsys
):
    seen = {}
    monkeypatch.setattr(tasks, "preflight", lambda arms, env: seen.update(arms=arms) or ["no"])
    args = _parse(
        [
            "run",
            "--suite",
            str(SUITE),
            "--harness",
            "crew-chat,claude-code",
            "--use-operator-credentials",
            "--eval-home",
            str(tmp_path / "h"),
        ]
    )
    assert cli_commands_eval._run_eval_tasks(args) == 3
    chat, cc = seen["arms"]
    assert chat.operator_credentials and cc.operator_credentials
    assert not ARMS["claude-code"].operator_credentials  # the shared instances are untouched
    assert tasks.OPERATOR_RISK_LINE in capsys.readouterr().err


# ---------- rounds ----------
def _two_round_case(tmp_path: Path) -> tasks.Case:
    """S1 with a scripted second turn whose prepare script drops ``round2.txt`` in the repo."""
    dest = _case_copy(
        tmp_path,
        rounds=2,
        followups=[{"seed": "round two in {repo}", "prepare": "round2.sh"}],
    )
    (dest / "round2.sh").write_text('#!/bin/sh\nset -eu\necho prepared > "$1/round2.txt"\n')
    return tasks.load_case(dest)


def _fake_claude_rounds(monkeypatch, calls: Path, first: str = "success") -> None:
    """Fix S1 on the first call and commit the followup's input on resume.

    ``total_cost_usd`` is the session's running total, as Claude Code's is.
    """

    def drive_arm(argv, dirs, env, cap_s, label="arm"):
        resumed = argv[argv.index("--resume") + 1] if "--resume" in argv else None
        with calls.open("a", encoding="utf-8") as log:
            log.write(
                json.dumps(
                    {
                        "argv": argv,
                        "label": label,
                        "seed": argv[2],
                        "resume": resumed,
                        "budget": argv[argv.index("--max-budget-usd") + 1],
                        "prepared": (dirs.repo / "round2.txt").exists(),
                    }
                )
                + "\n"
            )
        if resumed:
            subprocess.run(
                ["git", "add", "round2.txt"],
                cwd=dirs.repo,
                env=env,
                check=True,
                timeout=default_timeout(),
            )
            commit = ["git", "commit", "-qm", "followup"]
            cost = 0.6
        else:
            shutil.copy(S1 / "ref" / "attach_names.py", dirs.repo / "attach_names.py")
            commit = ["git", "commit", "-qam", "fix"]
            cost = 0.25
        subprocess.run(commit, cwd=dirs.repo, env=env, check=True, timeout=default_timeout())
        stdout = (
            "\n".join(
                json.dumps(event)
                for event in (
                    {"type": "system", "subtype": "init", "session_id": "s-1", "model": "m"},
                    {
                        "type": "result",
                        "subtype": "success" if resumed else first,
                        "is_error": False,
                        "total_cost_usd": cost,
                        "session_id": "s-1",
                        "permission_denials": [],
                    },
                )
            )
            + "\n"
        )
        (dirs.out / f"{label}.stdout").write_text(stdout, encoding="utf-8")
        return tasks.ArmRun(0, stdout, 1.0, killed=False, pgid=UNALLOCATABLE_PID)

    monkeypatch.setattr(ARMS["claude-code"], "binary", lambda: "claude")
    monkeypatch.setattr(tasks, "drive_arm", drive_arm)
    monkeypatch.setattr(tasks, "kill_group", lambda pgid: None)


def test_a_claude_run_gets_the_followup_turn_after_its_first_done(tmp_path, monkeypatch):
    case = _two_round_case(tmp_path)
    calls = tmp_path / "calls.jsonl"
    _fake_claude_rounds(monkeypatch, calls)
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    root, out = tmp_path / "evalroot", tmp_path / "results"
    root.mkdir()
    suite = tmp_path / "suite"
    record = tasks.run_one(case, ARMS["claude-code"], 1, root, out, suite, "", dict(os.environ))
    assert (record["verdict"], record["rounds_planned"], record["rounds_done"]) == ("PASSED", 2, 2)
    seen = [json.loads(line) for line in calls.read_text().splitlines()]
    assert [c["resume"] for c in seen] == [None, "s-1"]
    assert [c["label"] for c in seen] == ["arm", "arm-2"]
    # The round's input exists only from its own turn; {repo} is filled in its seed too.
    assert [c["prepared"] for c in seen] == [False, True]
    assert seen[1]["seed"].startswith("round two in ") and "{repo}" not in seen[1]["seed"]
    # A running total across --resume: the run cost is the last round's, and each
    # round's budget flag is the whole run's cap.
    assert record["cost"] == 0.6 and [c["budget"] for c in seen] == ["3", "3"]
    assert [r["status"] for r in record["rounds"]] == ["done", "done"]
    assert "round2.txt" in record["git_diff_stat"] and "attach_names.py" in record["git_diff_stat"]
    assert (out / "runs" / record["run_id"] / "arm-2.stdout").is_file()


def test_no_followup_is_sent_after_a_round_that_did_not_end_done(tmp_path, monkeypatch):
    case = _two_round_case(tmp_path)
    calls = tmp_path / "calls.jsonl"
    _fake_claude_rounds(monkeypatch, calls, first="error_during_execution")
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    root = tmp_path / "evalroot"
    root.mkdir()
    record = tasks.run_one(
        case, ARMS["claude-code"], 1, root, tmp_path / "out", tmp_path / "suite", "", {**os.environ}
    )
    assert (record["verdict"], record["reason"]) == ("FAILED", "error")
    assert (record["rounds_done"], len(record["rounds"])) == (0, 1)
    assert len(calls.read_text().splitlines()) == 1


def test_a_crew_run_keeps_its_chat_open_for_the_followup_and_continues_it(tmp_path, monkeypatch):
    case = _two_round_case(tmp_path)
    seen: list[dict] = []

    def drive_arm(argv, dirs, env, cap_s, label="arm"):
        assert label == ("arm" if argv[1] == "2.5" else "arm-2")
        stdout = (
            json.dumps(
                {
                    "status": "done",
                    "asks": 0,
                    "credits": float(argv[1]),
                    "slot": "chat-4-1800000004",
                    "transcript": "",
                }
            )
            + "\n"
        )
        (dirs.out / f"{label}.stdout").write_text(stdout, encoding="utf-8")
        return tasks.ArmRun(0, stdout, 1.0, killed=False, pgid=UNALLOCATABLE_PID)

    monkeypatch.setattr(tasks, "drive_arm", drive_arm)
    monkeypatch.setattr(tasks, "kill_group", lambda pgid: None)

    class FakeCrew(CrewChatArm):
        def argv(self, seed, repo, caps, model, tools, keep_open=False):
            seen.append({"round": 1, "keep_open": keep_open, "budget": caps.credits})
            return ["crew", "2.5"]

        def followup_argv(self, seed, previous, repo, caps, model, tools, keep_open=False):
            slot = json.loads(previous.strip().splitlines()[-1])["slot"]
            seen.append({"round": 2, "keep_open": keep_open, "budget": caps.credits, "slot": slot})
            return ["crew", "4.0"]

    monkeypatch.setattr(
        tasks, "start_gateway", lambda dirs, env: (SimpleNamespace(pid=UNALLOCATABLE_PID), 4321)
    )
    monkeypatch.setattr(tasks, "stop_process", lambda proc: None)
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    root = tmp_path / "root"
    root.mkdir()
    source = {"PATH": os.environ["PATH"], "KIRO_API_KEY": "k"}
    record = tasks.run_one(
        case, FakeCrew(), 1, root, tmp_path / "out", tmp_path / "suite", "", source
    )
    assert seen == [
        {"round": 1, "keep_open": True, "budget": 30},
        # What is left of the run's credit cap; the last round closes the chat.
        {"round": 2, "keep_open": False, "budget": 27.5, "slot": "chat-4-1800000004"},
    ]
    assert (record["rounds_done"], record["cost"]) == (2, 6.5)


def test_the_next_round_gets_what_is_left_or_the_run_ends():
    caps = tasks.Caps(100, 30, 3)
    crew, claude = ARMS["crew-chat"], ARMS["claude-code"]
    assert tasks._caps_left(crew, caps, 40, ArmOutcome("done", cost=10.0)) == tasks.Caps(60, 20, 3)
    assert tasks._caps_left(crew, caps, 99.5, ArmOutcome("done", cost=1.0)) == "timeout"
    assert tasks._caps_left(crew, caps, 1, ArmOutcome("done", cost_floor=30.0)) == "budget"
    assert tasks._caps_left(claude, caps, 40, ArmOutcome("done", cost=1.0)) == tasks.Caps(60, 30, 3)
    assert tasks._caps_left(claude, caps, 40, ArmOutcome("done", cost=3.0)) == "budget"


def test_round_outcomes_merge_into_one():
    crew, claude = ARMS["crew-chat"], ARMS["claude-code"]
    one = ArmOutcome("done", asks=0, cost=1.0, cost_unit="credits", models=["a"])
    two = ArmOutcome("asked", asks=1, ask_events=[{"kind": "q"}], cost=2.0, models=["b"])
    merged = tasks._merge_outcomes([one, two], crew)
    assert (merged.status, merged.asks, merged.cost, merged.models) == ("asked", 1, 3.0, ["a", "b"])
    unknown = ArmOutcome("done", cost=None, cost_floor=1.5)
    merged = tasks._merge_outcomes([one, unknown], crew)
    assert (merged.cost, merged.cost_floor) == (None, 2.5)
    running = [ArmOutcome("done", cost=0.25), ArmOutcome("done", cost=0.6)]
    assert tasks._merge_outcomes(running, claude).cost == 0.6


@pytest.mark.parametrize(
    "over, why",
    [
        ({"rounds": 2}, "needs 1 followups"),
        ({"rounds": 0}, "at least 1"),
        ({"rounds": 2, "followups": [{"seed": "/compact"}]}, "not opening with"),
        ({"rounds": 2, "followups": [{"seed": "x", "prepare": "nope.sh"}]}, "is not a case file"),
        (
            {"rounds": 2, "followups": [{"seed": "x", "prepare": "../build.sh"}]},
            "is not a case file",
        ),
    ],
)
def test_a_case_with_bad_rounds_is_refused(tmp_path, over, why):
    with pytest.raises(tasks.CaseError, match=why):
        tasks.load_case(_case_copy(tmp_path, **over))


def test_a_report_run_is_done_when_its_newest_output_was_written(
    tmp_path, monkeypatch, manual_clock
):
    s2 = SUITE / "cases" / "simple" / "S2-sprint-status"
    manual_clock.install(monkeypatch, tasks)

    def drive_arm(argv, dirs, env, cap_s, label="arm"):
        assert argv[0] == "claude" and label == "arm"
        manual_clock.advance(1)
        report = dirs.repo / "report.md"
        shutil.copy(s2 / "ref" / "report.md", report)
        stamp = manual_clock.time()
        os.utime(report, (stamp, stamp))
        manual_clock.advance(2)
        stdout = (
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "total_cost_usd": 0.1,
                    "permission_denials": [],
                }
            )
            + "\n"
        )
        (dirs.out / f"{label}.stdout").write_text(stdout, encoding="utf-8")
        return tasks.ArmRun(0, stdout, 3.0, killed=False, pgid=UNALLOCATABLE_PID)

    monkeypatch.setattr(ARMS["claude-code"], "binary", lambda: "claude")
    monkeypatch.setattr(tasks, "drive_arm", drive_arm)
    monkeypatch.setattr(tasks, "kill_group", lambda pgid: None)
    monkeypatch.setattr(tasks.Case, "caps", lambda self: tasks.Caps(default_timeout() / 2, 30, 3))
    root, out = tmp_path / "evalroot", tmp_path / "out"
    root.mkdir()
    record = tasks.run_one(
        tasks.load_case(s2), ARMS["claude-code"], 1, root, out, SUITE, "", dict(os.environ)
    )
    assert record["verdict"] == "PASSED" and record["commit_done_s"] is None
    assert 0 <= record["done_s"] < record["wall_s"]
    assert record["idle_after_done_s"] >= 1
    # The output the check read is kept with the run.
    kept = out / "runs" / record["run_id"] / "outputs" / "report.md"
    assert kept.read_text() == (s2 / "ref" / "report.md").read_text()


def test_the_long_tier_and_its_cases():
    tier = tasks.TIERS["long"]
    assert tier["k"] == 1
    cases = tasks.find_cases(SUITE, "long", [])
    assert cases
    for case in cases:
        contract = json.loads((case.path / "case.json").read_text(encoding="utf-8"))
        assert case.tier == "long", case.id
        assert len(case.followups) == contract.get("rounds", 1) - 1, case.id
        for followup in case.followups:
            if followup.prepare:
                assert (case.path / followup.prepare).is_file(), case.id
        caps = case.caps()
        assert caps.timeout_s <= 60 * tier["timeout_minutes"], case.id
        assert caps.credits <= tier["credits"], case.id
        assert caps.usd <= tier["usd"], case.id


def test_a_round_input_is_never_written_through_a_link_the_agent_left(tmp_path):
    case = _two_round_case(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    (repo / "round2.txt").symlink_to(outside)
    # A link at the file's own name is replaced by the new file...
    tasks._prepare_round(case, "round2.sh", repo)
    assert outside.read_text() == "keep"
    assert not (repo / "round2.txt").is_symlink()
    assert (repo / "round2.txt").read_text() == "prepared\n"
    # ...and a linked directory on the way refuses the write.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / "data").symlink_to(elsewhere)
    with pytest.raises(OSError):
        tasks._place_file(repo, "data/2026-04.csv", b"x")
    assert list(elsewhere.iterdir()) == []


def test_a_run_out_of_time_keeps_its_finished_round_done(tmp_path, monkeypatch):
    case = _two_round_case(tmp_path)
    ran = SimpleNamespace(
        returncode=0, stdout="", wall_s=10.0, killed=False, pgid=UNALLOCATABLE_PID
    )
    monkeypatch.setattr(tasks, "drive_arm", lambda *a, **k: ran)
    monkeypatch.setattr(ARMS["claude-code"], "parse", lambda rc, out: ArmOutcome("done", cost=1.0))
    dirs = tasks.RunDirs(tmp_path / "r")
    outcome, wall, rounds, _ = tasks._run_rounds(
        case, ARMS["claude-code"], dirs, {}, tasks.Caps(10.5, 30, 3), "", []
    )
    assert [r["status"] for r in rounds] == ["done", "timeout"]
    assert (outcome.status, outcome.cost, wall) == ("timeout", 1.0, 10.0)


def test_a_round_input_replaces_a_fifo_or_hard_link_the_agent_left(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    os.mkfifo(repo / "a.csv")  # opening it to write would block with no reader
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    os.link(outside, repo / "b.csv")
    tasks._place_file(repo, "a.csv", b"new a")
    tasks._place_file(repo, "b.csv", b"new b")
    assert (repo / "a.csv").read_bytes() == b"new a" and (repo / "b.csv").read_bytes() == b"new b"
    assert outside.read_text() == "keep"
    assert sorted(p.name for p in repo.iterdir()) == ["a.csv", "b.csv"]


def test_a_later_rounds_log_is_never_opened_through_a_planted_link(tmp_path):
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.repo.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    (dirs.out / "arm-2.stdout").symlink_to(outside)
    with pytest.raises(OSError):
        tasks.drive_arm(["sh", "-c", "echo x"], dirs, {}, default_timeout() / 2, "arm-2")
    assert outside.read_text() == "keep"


def test_kept_outputs_replace_a_link_planted_at_outputs(tmp_path):
    s2 = tasks.load_case(SUITE / "cases" / "simple" / "S2-sprint-status")
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.repo.mkdir()
    (dirs.repo / "report.md").write_text("Q1: 1\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (dirs.out / "outputs").symlink_to(elsewhere)
    tasks._keep_outputs(s2, dirs)
    assert not (dirs.out / "outputs").is_symlink()
    assert (dirs.out / "outputs" / "report.md").read_text() == "Q1: 1\n"
    assert list(elsewhere.iterdir()) == []
    # A FIFO left at the file's own name is replaced, never opened.
    (dirs.out / "outputs" / "report.md").unlink()
    os.mkfifo(dirs.out / "outputs" / "report.md")
    tasks._keep_outputs(s2, dirs)
    assert (dirs.out / "outputs" / "report.md").read_text() == "Q1: 1\n"


@pytest.mark.parametrize("key_sign_in", [True, False], ids=["eval-key", "no-key"])
def test_a_crew_arms_config_lets_the_engine_sign_in_with_its_eval_key(tmp_path, key_sign_in):
    """The run's data home holds no Crew sign-in, and KAS ignores ``KIRO_API_KEY``
    unless ``agent.kas_api_key_sign_in`` is on, so the arm's key is its only sign-in."""
    dirs = tasks.RunDirs(tmp_path / "r")
    dirs.crew.mkdir(parents=True, exist_ok=True)
    tasks.write_crew_config(dirs, api_key_sign_in=key_sign_in)
    agent = json.loads((dirs.crew / "config.json").read_text(encoding="utf-8"))["agent"]
    assert agent.get("kas_api_key_sign_in", False) is key_sign_in
