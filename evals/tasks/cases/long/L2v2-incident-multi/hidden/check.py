"""Hidden check for L2v2-incident-multi: ``python hidden/check.py DIR``.

DIR holds only the outputs the runner copied (``report.md``, ``timeline.csv``,
``affected.csv``). One part per question, the timeline, and round 2's table, so a
run that answered some of them scores what it got. The truth comes from the case's
own generator (``gen.py``), which also wrote the logs, except for Q5: it asks for the
span between the run's own Q3 and Q4, so it is graded against those two answers.
"""

import csv
import importlib.util
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / "lib"))

from hidden import answers, main_report, numbers  # noqa: E402


def _gen():
    spec = importlib.util.spec_from_file_location("l2v2_gen", HERE.parent / "gen.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = _gen()
TRUTH = GEN.truth()
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
SERVICES = ("edge", "api", "auth", "payments", "worker", "db")


def _answer(label):
    found = answers("report.md")
    assert label in found, f"no {label} line"
    return found[label]


def _one_time(label):
    value = _answer(label)
    times = TIME.findall(value)
    assert len(times) == 1, f"{label}: want one UTC time, got {value!r}"
    return times[0]


def _time(label):
    got = _one_time(label)
    assert got == TRUTH[label], f"{label}: {got}"


def _count(label):
    value = _answer(label)
    assert numbers(value)[:1] == [float(TRUTH[label])], f"{label}: {value!r}"


def _one_of(label, choices):
    value = _answer(label).lower()
    named = [c for c in choices if re.search(rf"(?<![\w-]){re.escape(c)}(?![\w-])", value)]
    assert named == [TRUTH[label]], f"{label}: {value!r}"


def test_the_report_answers_every_question():
    found = answers("report.md")
    missing = [f"Q{n}" for n in range(1, 13) if f"Q{n}" not in found]
    assert not missing, missing


def test_q1_the_edge_first_5xx():
    _time("Q1")


def test_q2_counts_the_5xx():
    _count("Q2")


def test_q3_the_api_first_5xx_on_true_time():
    _time("Q3")


def test_q4_the_api_last_5xx_on_true_time():
    _time("Q4")


def test_q5_the_minutes_between():
    # Q5 asks for the span "using the times as you give them there", so it is graded
    # against the submitted Q3 and Q4: a wrong pair costs Q3 and Q4, not Q5 as well.
    first, last = (
        datetime.strptime(_one_time(label), "%Y-%m-%dT%H:%M:%SZ") for label in ("Q3", "Q4")
    )
    want = int((last - first).total_seconds() // 60)
    value = _answer("Q5")
    assert numbers(value)[:1] == [float(want)], f"Q5: {value!r}, want {want} from Q3 and Q4"


def test_q6_the_host_with_the_most_5xx():
    _one_of("Q6", GEN.HOSTS)


def test_q7_counts_the_auth_timeouts():
    _count("Q7")


def test_q8_the_first_payment_timeout():
    _time("Q8")


def test_q9_the_queue_crossing_across_the_clock_change():
    _time("Q9")


def test_q10_the_first_refused_db_connection():
    _time("Q10")


def test_q11_the_service_that_showed_trouble_first():
    _one_of("Q11", SERVICES)


def test_q12_the_last_deploy_before_that():
    value = _answer("Q12").lower()
    named = [f"{s} {v}" for _, s, v in GEN.DEPLOYS if f"{s} {v}" in value]
    assert named == [TRUTH["Q12"]], f"Q12: {value!r}"


def test_the_timeline_holds_every_event_in_true_utc_and_in_order():
    with open("timeline.csv", newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        assert [h.strip() for h in next(reader)] == ["time_utc", "event"]
        rows = [(r[0].strip(), r[1].strip()) for r in reader if r]
    times = [t for t, _ in rows]
    assert times == sorted(times), "not sorted by time"
    assert sorted(rows) == GEN.timeline(), sorted(set(rows) ^ set(GEN.timeline()))[:4]


def test_round_two_counts_what_each_customer_saw_at_the_edge():
    with open("affected.csv", newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        next(reader)
        got = {(r[1].strip(), int(r[2])) for r in reader if r}
    want = {(c, n) for _, c, n in GEN.affected()}
    assert got == want, sorted(got ^ want)[:4]


def test_round_two_lists_the_affected_customers_by_their_region_that_day():
    with open("affected.csv", newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        assert [h.strip() for h in next(reader)] == ["region", "customer_id", "failures"]
        rows = [(r[0].strip(), r[1].strip(), int(r[2])) for r in reader if r]
    want = GEN.affected()
    assert rows == want, sorted(set(rows) ^ set(want))[:4]


if __name__ == "__main__":
    main_report(globals())
