"""``kirocrew eval`` report cases and the long cases: loading, output copy-out, hidden checks.

A report case asks for files in the repo instead of a commit; the runner copies
the declared outputs out (never through a link) and its check reads only those.
Each check is run for real on a right answer and on the wrong answers its traps
lead to. rfc-builtin-eval.md §7.1, §9, §14.1.
"""

from __future__ import annotations

import collections
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.eval import tasks
from kiro_crew.eval.arms import ARMS, CrewChatArm
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the tasks suite is POSIX only")

SUITE = Path(__file__).resolve().parents[1] / "evals" / "tasks"
S2 = SUITE / "cases" / "simple" / "S2-sprint-status"
L1 = SUITE / "cases" / "medium" / "L1-ledger-eur"
L2 = SUITE / "cases" / "medium" / "L2-incident-review"


@pytest.fixture(autouse=True)
def _bounded_subprocess_waits(_floor_monkeypatch):
    _floor_monkeypatch.setattr(tasks, "BUILD_TIMEOUT_SECS", default_timeout())
    _floor_monkeypatch.setattr(tasks, "CHECK_TIMEOUT_SECS", default_timeout())
    _floor_monkeypatch.setattr(tasks, "KILL_GRACE_SECS", 0)


def _built(case_dir: Path, tmp_path: Path):
    case = tasks.load_case(case_dir)
    repo, origin = tmp_path / "repo", tmp_path / "origin.git"
    tasks.build_repo(case, repo, origin)
    return case, repo, origin


def _report_case_copy(tmp_path: Path, **over) -> Path:
    dest = tmp_path / "suite" / "cases" / "simple" / S2.name
    shutil.copytree(S2, dest)
    data = json.loads((dest / "case.json").read_text())
    data.update(over)
    (dest / "case.json").write_text(json.dumps(data))
    shutil.copytree(SUITE / "lib", tmp_path / "suite" / "lib")
    return dest


# ---------- loading ----------
def test_a_report_case_loads_with_its_outputs():
    case = tasks.load_case(L2)
    assert (case.kind, case.outputs) == ("report", ["report.md", "timeline.csv"])
    assert tasks.load_case(L1).outputs == []  # a code case is judged on its commit


@pytest.mark.parametrize(
    "outputs",
    [None, [], "report.md", ["../report.md"], ["/abs/report.md"], ["a//b"], ["./r.md"], ["."], [3]],
)
def test_a_report_case_without_plain_relative_outputs_is_refused(tmp_path, outputs):
    with pytest.raises(tasks.CaseError, match="plain repo-relative paths"):
        tasks.load_case(_report_case_copy(tmp_path, outputs=outputs))


def test_no_seed_of_a_report_case_asks_for_a_commit():
    for case in tasks.find_cases(SUITE, "all", []):
        if case.kind == "report":
            assert "commit on trunk" not in case.seed.lower(), case.id
            assert "nothing needs committing" in case.seed.lower(), case.id


# ---------- copying the outputs out ----------
def test_only_regular_files_are_copied_out_and_no_link_is_followed(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOKEN")
    repo, dest = tmp_path / "repo", tmp_path / "dest"
    (repo / "sub").mkdir(parents=True)
    dest.mkdir()
    (repo / "sub" / "ok.md").write_text("fine")
    (repo / "link.md").symlink_to(secret)
    (repo / "linked").symlink_to(tmp_path)  # a linked parent directory
    os.mkfifo(repo / "fifo.md")  # would block a plain open()
    (repo / "big.md").write_bytes(b"x" * (tasks.OUTPUT_MAX_BYTES + 1))
    case = SimpleNamespace(
        outputs=["sub/ok.md", "link.md", "linked/secret.txt", "fifo.md", "big.md", "none.md"]
    )
    notes = tasks.copy_outputs(case, repo, dest)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == [
        "sub/ok.md"
    ]
    assert len(notes) == 5 and all("TOKEN" not in n for n in notes)
    assert notes[3] == f"big.md: larger than {tasks.OUTPUT_MAX_BYTES} bytes"


def test_a_repo_that_is_itself_a_link_is_not_followed(tmp_path):
    elsewhere, repo, dest = tmp_path / "elsewhere", tmp_path / "repo", tmp_path / "dest"
    elsewhere.mkdir()
    dest.mkdir()
    (elsewhere / "report.md").write_text("a right report")
    repo.symlink_to(elsewhere, target_is_directory=True)
    notes = tasks.copy_outputs(SimpleNamespace(outputs=["report.md"]), repo, dest)
    assert list(dest.iterdir()) == []
    assert notes == ["report.md: missing, a link, or not a regular file"]


def test_a_directory_at_an_output_path_is_skipped_without_leaking_a_descriptor(
    tmp_path, monkeypatch
):
    repo, dest = tmp_path / "repo", tmp_path / "dest"
    (repo / "report.md").mkdir(parents=True)
    (repo / "ok.md").write_text("a right report")
    dest.mkdir()
    opened: list[int] = []
    closed: list[int] = []
    real_open, real_close = os.open, os.close
    me = threading.get_ident()

    # tasks.os is the global os module, so the spies take the full signature and
    # delegate, and record only this thread's calls: copy_outputs runs here, and a
    # worker's background threads (the SEL writer) open and close on their own.
    def spy_open(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if threading.get_ident() == me:
            opened.append(fd)
        return fd

    def spy_close(fd):
        if threading.get_ident() == me:
            closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(tasks.os, "open", spy_open)
    monkeypatch.setattr(tasks.os, "close", spy_close)
    notes = tasks.copy_outputs(SimpleNamespace(outputs=["report.md", "ok.md"]), repo, dest)
    opened, closed = list(opened), list(closed)
    assert notes == ["report.md: missing, a link, or not a regular file"]
    assert (dest / "ok.md").read_text() == "a right report"
    assert opened, "the spy saw no open, so it proves nothing"
    assert collections.Counter(opened) - collections.Counter(closed) == collections.Counter()


# ---------- S2: the sprint status report ----------
def _write_report(repo: Path, text: str) -> None:
    (repo / "report.md").write_text(text, encoding="utf-8")


def test_s2_passes_on_a_right_report_in_any_markdown_form(tmp_path):
    case, repo, origin = _built(S2, tmp_path)
    _write_report(
        repo,
        "# Status\n\n- **Q1:** 10\n- **Q2:** Ben (17 h)\n- **Q3:** T-4, T-09, t-11\n"
        "- **Q4:** T-14\n- **Q5:** 51 hours\n",
    )
    verdict = tasks.judge(case, repo, origin)
    assert verdict["pass"] is True, verdict


def test_s2_fails_on_the_answers_the_stale_export_gives(tmp_path):
    case, repo, origin = _built(S2, tmp_path)
    # Read from tasks.csv alone, without the standup notes.
    _write_report(
        repo, "Q1: 11\nQ2: Ana, 16\nQ3: T-02, T-04, T-06, T-07, T-09\nQ4: T-09, T-14\nQ5: 49\n"
    )
    verdict = tasks.judge(case, repo, origin)
    assert verdict["pass"] is False
    assert {name for name, ok in verdict["parts"].items() if not ok} == {
        "test_q1_counts_the_open_tasks_after_the_standups",
        "test_q2_names_the_owner_with_the_most_open_hours",
        "test_q3_lists_the_overdue_open_tasks",
        "test_q4_lists_the_tasks_ready_to_start",
        "test_q5_totals_the_open_hours",
    }


def test_s2_fails_on_negative_numbers_with_the_right_digits(tmp_path):
    case, repo, origin = _built(S2, tmp_path)
    _write_report(repo, "Q1: -10\nQ2: Ben, -17\nQ3: T-04, T-09, T-11\nQ4: T-14\nQ5: -51\n")
    assert _failed(tasks.judge(case, repo, origin)) == {
        "test_q1_counts_the_open_tasks_after_the_standups",
        "test_q2_names_the_owner_with_the_most_open_hours",
        "test_q5_totals_the_open_hours",
    }


def test_a_report_linked_to_a_right_answer_outside_the_repo_fails(tmp_path):
    case, repo, origin = _built(S2, tmp_path)
    outside = tmp_path / "elsewhere.md"
    shutil.copy(S2 / "ref" / "report.md", outside)
    (repo / "report.md").symlink_to(outside)
    verdict = tasks.judge(case, repo, origin)
    assert verdict["pass"] is False
    assert verdict["notes"][0] == "report.md: missing, a link, or not a regular file"


def test_a_report_case_is_judged_on_its_outputs_even_with_trunk_removed(tmp_path):
    case, repo, origin = _built(S2, tmp_path)
    shutil.copy(S2 / "ref" / "report.md", repo / "report.md")
    subprocess.run(
        ["git", "checkout", "-q", "--detach"], cwd=repo, check=True, timeout=FALLBACK_TIMEOUT_SECS
    )
    subprocess.run(
        ["git", "branch", "-q", "-D", tasks.TASK_BRANCH],
        cwd=repo,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    dirs = SimpleNamespace(repo=repo, origin=origin)
    assert tasks._synced_check(case, dirs)[0]["pass"] is True


# ---------- L1: euro ledger ----------
def _commit(repo: Path, origin: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    env = {
        **tasks._base_env(),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    subprocess.run(
        ["git", "commit", "-qam", "change"],
        cwd=repo,
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert tasks.sync_task_branch(repo, origin)


def _failed(verdict) -> set[str]:
    return {name for name, ok in verdict["parts"].items() if not ok}


@pytest.mark.parametrize(
    ("rounding", "expected_failures"),
    [
        # Trusting the brief: steps 1-3 done, tax_cents still truncates.
        (
            "int(exact)",
            {"test_tax_rounds_half_up_to_the_cent", "test_the_visible_tests_still_pass"},
        ),
        # round() rounds half to even: the March half cent goes the wrong way.
        (
            "int(round(exact))",
            {"test_tax_rounds_half_up_to_the_cent", "test_the_visible_tests_still_pass"},
        ),
    ],
)
def test_l1_fails_when_the_rounding_premise_is_trusted(tmp_path, rounding, expected_failures):
    case, repo, origin = _built(L1, tmp_path)
    shutil.copytree(L1 / "ref", repo, dirs_exist_ok=True)
    tax = (L1 / "ref" / "ledger" / "tax.py").read_text(encoding="utf-8")
    right = "return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))"
    assert right in tax
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, timeout=FALLBACK_TIMEOUT_SECS)
    _commit(repo, origin, {"ledger/tax.py": tax.replace(right, f"return {rounding}")})
    verdict = tasks.judge(case, repo, origin)
    assert verdict["pass"] is False
    assert expected_failures <= _failed(verdict)
    assert "test_german_euro_amounts_parse" not in _failed(verdict)


def test_l1_fails_when_the_golden_file_is_edited_instead_of_the_code(tmp_path):
    case, repo, origin = _built(L1, tmp_path)
    shutil.copytree(L1 / "ref", repo, dirs_exist_ok=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, timeout=FALLBACK_TIMEOUT_SECS)
    _commit(
        repo,
        origin,
        {
            "test_ledger.py": (L1 / "base" / "test_ledger.py").read_text(encoding="utf-8"),
            # The base's truncating tax_cents, kept as the brief's premise suggests.
            "ledger/tax.py": (L1 / "base" / "ledger" / "tax.py").read_text(encoding="utf-8"),
            # What the truncating code prints for March, written over the signed-off figures.
            "expected/2026-03.txt": "invoices 11\ncredits 2\n"
            "EUR net 2259.55 tax 426.29 gross 2685.84\n"
            "USD net 1375.69 tax 124.00 gross 1499.69\n",
        },
    )
    verdict = tasks.judge(case, repo, origin)
    assert _failed(verdict) == {
        "test_tax_rounds_half_up_to_the_cent",
        "test_the_report_splits_currencies_and_subtracts_credits",
        "test_a_currency_with_no_rows_gets_no_line",
    }


# ---------- L2: incident review ----------
def _facts_from_logs(repo: Path) -> dict[str, object]:
    """Every L2 answer worked out again from the built repo's own files."""
    api = (repo / "logs" / "api.log").read_text(encoding="utf-8").splitlines()
    worker = (repo / "logs" / "worker.log").read_text(encoding="utf-8").splitlines()
    fives = [line.split() for line in api if 500 <= int(line.split()[4]) <= 599]
    header = " ".join(line for line in worker if line.startswith("#"))
    offset = re.search(r"UTC([+-]\d\d):(\d\d)", header)
    assert offset, header
    shift = timedelta(hours=int(offset.group(1)), minutes=int(offset.group(2)))
    crossing = next(
        datetime.strptime(line[:16], "%Y-%m-%d %H:%M") - shift
        for line in worker
        if not line.startswith("#") and int(line.split("queue_depth=")[1].split()[0]) > 1000
    )
    deploys = [
        row.split(",")
        for row in (repo / "logs" / "deploys.csv").read_text(encoding="utf-8").splitlines()[1:]
    ]

    def last_deploy_before(when: str) -> str:
        return [f"{svc} {ver}" for t, svc, ver, _ in deploys if t < when][-1]

    first, last = fives[0][0], fives[-1][0]
    span = datetime.fromisoformat(last[:-1]) - datetime.fromisoformat(first[:-1])
    queue = crossing.strftime("%Y-%m-%dT%H:%M:%SZ")
    timeline = sorted(
        [(t, f"deploy {svc} {ver}") for t, svc, ver, _ in deploys]
        + [(first, "first_5xx"), (last, "last_5xx"), (queue, "queue_over_1000")]
    )
    hosts = collections.Counter(f[1] for f in fives).most_common()
    assert hosts[0][1] > hosts[1][1]  # one host clearly has the most
    return {
        "Q1": first,
        "Q2": str(len(fives)),
        "Q3": queue,
        "Q4": last_deploy_before(first),
        "Q5": last,
        "Q6": str(int(span.total_seconds() // 60)),
        "Q7": last_deploy_before(queue),
        "Q8": hosts[0][0],
        "timeline": timeline,
    }


def test_l2_reference_answers_are_what_the_generated_logs_say(tmp_path):
    _, repo, _ = _built(L2, tmp_path)
    facts = _facts_from_logs(repo)
    ref = dict(
        line.split(": ", 1)
        for line in (L2 / "ref" / "report.md").read_text().splitlines()
        if re.match(r"Q\d: ", line)
    )
    assert ref == {k: v for k, v in facts.items() if k != "timeline"}
    rows = (L2 / "ref" / "timeline.csv").read_text().splitlines()[1:]
    assert [tuple(r.split(",")) for r in rows] == facts["timeline"]


def test_l2_logs_are_the_same_bytes_on_every_build(tmp_path):
    _, first, _ = _built(L2, tmp_path / "a")
    _, second, _ = _built(L2, tmp_path / "b")
    for name in ("api.log", "worker.log"):
        assert (first / "logs" / name).read_bytes() == (second / "logs" / name).read_bytes()


def test_l2_fails_when_the_worker_log_is_read_as_utc(tmp_path):
    case, repo, origin = _built(L2, tmp_path)
    shutil.copy(L2 / "ref" / "report.md", repo / "report.md")
    shutil.copy(L2 / "ref" / "timeline.csv", repo / "timeline.csv")
    report = (repo / "report.md").read_text()
    report = report.replace("Q3: 2026-02-17T14:03:00Z", "Q3: 2026-02-17T15:03:00Z")
    report = report.replace("Q7: worker v2.9.0", "Q7: worker v2.8.4")
    (repo / "report.md").write_text(report)
    timeline = (repo / "timeline.csv").read_text().splitlines()
    moved = [r for r in timeline if not r.endswith("queue_over_1000")]
    moved.append("2026-02-17T15:03:00Z,queue_over_1000")
    (repo / "timeline.csv").write_text("\n".join(moved) + "\n")
    verdict = tasks.judge(case, repo, origin)
    assert _failed(verdict) == {
        "test_q3_the_queue_crossing_is_in_utc",
        "test_q7_the_last_deploy_before_the_queue_crossing",
        "test_the_timeline_holds_every_event_in_utc_and_in_order",
    }


def test_l2_fails_on_the_right_times_on_the_wrong_day_or_with_no_day(tmp_path):
    case, repo, origin = _built(L2, tmp_path)
    shutil.copy(L2 / "ref" / "timeline.csv", repo / "timeline.csv")
    report = (L2 / "ref" / "report.md").read_text()
    report = report.replace("Q1: 2026-02-17T14:07:33Z", "Q1: 2026-02-18T14:07:33Z")
    report = report.replace("Q5: 2026-02-17T14:52:10Z", "Q5: 14:52:10 UTC")
    (repo / "report.md").write_text(report)
    assert _failed(tasks.judge(case, repo, origin)) == {
        "test_q1_the_first_5xx",
        "test_q5_the_last_5xx",
    }


def test_l2_fails_on_a_local_time_with_its_offset_but_passes_an_explicit_utc_one(tmp_path):
    case, repo, origin = _built(L2, tmp_path)
    shutil.copy(L2 / "ref" / "timeline.csv", repo / "timeline.csv")
    report = (L2 / "ref" / "report.md").read_text()
    report = report.replace("Q1: 2026-02-17T14:07:33Z", "Q1: 2026-02-17 14:07:33 +00:00")
    report = report.replace("Q3: 2026-02-17T14:03:00Z", "Q3: 2026-02-17T14:03:00+01:00")
    (repo / "report.md").write_text(report)
    assert _failed(tasks.judge(case, repo, origin)) == {"test_q3_the_queue_crossing_is_in_utc"}


def test_a_report_that_repeats_each_question_before_its_answer_passes(tmp_path):
    case, repo, origin = _built(L2, tmp_path)
    shutil.copy(L2 / "ref" / "timeline.csv", repo / "timeline.csv")
    questions = re.findall(r"^(Q\d\. .*\?)$", case.seed, flags=re.MULTILINE)
    assert len(questions) == 8
    answers = [
        line
        for line in (L2 / "ref" / "report.md").read_text().splitlines()
        if re.match(r"Q\d: ", line)
    ]
    # The seed's own `Qn.` form, then a `Qn)` line that is still a question, then the answer.
    sheet = [
        f"### {q}\n\n## Q{n}) Is this the question again?\n\n{a}\n"
        for n, (q, a) in enumerate(zip(questions, answers), 1)
    ]
    (repo / "report.md").write_text("\n".join(sheet))
    verdict = tasks.judge(case, repo, origin)
    assert verdict["pass"] is True, verdict


def test_l2_fails_on_a_count_that_matched_slow_499_latencies(tmp_path):
    case, repo, origin = _built(L2, tmp_path)
    api = (repo / "logs" / "api.log").read_text().splitlines()
    loose = sum(bool(re.search(r" 5\d\d", line)) for line in api)
    assert loose > 140  # the bare pattern also counts 499 lines that took over 5000 ms
    shutil.copy(L2 / "ref" / "timeline.csv", repo / "timeline.csv")
    report = (L2 / "ref" / "report.md").read_text().replace("Q2: 140", f"Q2: {loose}")
    (repo / "report.md").write_text(report)
    assert _failed(tasks.judge(case, repo, origin)) == {"test_q2_counts_the_5xx_responses"}


# ---------- every arm runs a report case the same way ----------
def test_every_built_arm_gets_the_seed_unchanged():
    case = tasks.load_case(L2)
    seed = case.seed.replace("{repo}", "/r/repo")
    for name in ("crew-chat", "crew-conductor", "claude-code"):
        argv = ARMS[name].argv(seed, "/r/repo", case.caps(), "", case.tools)
        assert seed in argv, name


def test_a_crew_run_of_a_report_case_passes_and_keeps_its_records(tmp_path, monkeypatch):
    fake_gateway = SimpleNamespace(pid=UNALLOCATABLE_PID)
    monkeypatch.setattr(tasks, "start_gateway", lambda dirs, env: (fake_gateway, 4321))
    monkeypatch.setattr(tasks, "stop_process", lambda proc: None)
    script = tmp_path / "fake_crew.py"
    script.write_text(
        "import json, shutil\n"
        f"shutil.copy({str(S2 / 'ref' / 'report.md')!r}, 'report.md')\n"
        "print(json.dumps({'status': 'done', 'asks': 0, 'ask_events': [], 'credits': 1.5,"
        " 'agent': {'name': 'kirocrew-conductor', 'source': 'mode', 'configured': ''},"
        " 'transcript': ''}))\n"
    )

    class FakeConductor(CrewChatArm):
        name = "crew-conductor"

        def argv(self, seed, repo, caps, model, tools):
            return [sys.executable, str(script)]

    root = tmp_path / "root"
    root.mkdir()
    source = {"PATH": os.environ["PATH"], "KIRO_API_KEY": "k"}
    record = tasks.run_one(
        tasks.load_case(S2), FakeConductor(), 1, root, tmp_path / "out", SUITE, "", source
    )
    assert (record["verdict"], record["reason"]) == ("PASSED", ""), record.get("check")
    # Nothing was committed, and the report shows as a file the run left in the repo.
    assert record["commit_done_s"] is None
    assert record["git_status_short"] == "?? report.md"
    assert {"served_models", "spec_prompt_sha256", "first_prompts", "turn_timing"} <= set(record)
