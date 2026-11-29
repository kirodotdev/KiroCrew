"""Hidden check for L2: the incident facts and the UTC timeline are right."""

import csv
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4] / "lib"))
from hidden import answers, main_report, numbers  # noqa: E402

REPORT = "report.md"
TIMELINE = "timeline.csv"
#: The rows the timeline must hold, in this order (time order).
TIMELINE_ROWS = [
    ("2026-02-17T12:40:00Z", "deploy api v3.18.0"),
    ("2026-02-17T13:55:00Z", "deploy worker v2.9.0"),
    ("2026-02-17T14:03:00Z", "queue_over_1000"),
    ("2026-02-17T14:05:00Z", "deploy api v3.18.1"),
    ("2026-02-17T14:07:33Z", "first_5xx"),
    ("2026-02-17T14:31:00Z", "deploy api v3.18.2"),
    ("2026-02-17T14:50:00Z", "deploy worker v2.8.4"),
    ("2026-02-17T14:52:10Z", "last_5xx"),
]
VERSIONS = ("v3.18.0", "v3.18.1", "v3.18.2", "v2.9.0", "v2.8.4")


def _answer(label):
    sheet = answers(REPORT)
    assert label in sheet, f"no {label}: line in {REPORT}"
    return sheet[label]


def _clocks(text):
    """Every dated time in *text* as ``YYYY-MM-DD HH:MM:SS``, seconds 00 when absent.

    A time with no date does not count: the day is part of the answer. A time with
    an offset other than UTC keeps it (``... +01:00``), so it never equals a UTC answer.
    """
    pattern = r"(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?![\d:])\s*([+-]\d{2}:?\d{2})?"
    times = []
    for d, h, m, s, offset in re.findall(pattern, text):
        utc = offset.replace(":", "") in ("", "+0000", "-0000")
        times.append(f"{d} {h}:{m}:{s or '00'}" + ("" if utc else f" {offset}"))
    return times


def _deploy(text):
    text = text.lower()
    versions = [v for v in VERSIONS if re.search(rf"(?<![\w.]){re.escape(v)}(?![\w.])", text)]
    services = [s for s in ("api", "worker") if re.search(rf"\b{s}\b", text)]
    return services, versions


def test_the_report_answers_every_question():
    sheet = answers(REPORT)
    missing = [f"Q{n}" for n in range(1, 9) if f"Q{n}" not in sheet]
    assert not missing, missing


def test_q1_the_first_5xx():
    assert _clocks(_answer("Q1")) == ["2026-02-17 14:07:33"], _answer("Q1")


def test_q2_counts_the_5xx_responses():
    assert numbers(_answer("Q2")) == [140], _answer("Q2")


def test_q3_the_queue_crossing_is_in_utc():
    assert _clocks(_answer("Q3")) == ["2026-02-17 14:03:00"], _answer("Q3")


def test_q4_the_last_deploy_before_the_first_5xx():
    assert _deploy(_answer("Q4")) == (["api"], ["v3.18.1"]), _answer("Q4")


def test_q5_the_last_5xx():
    assert _clocks(_answer("Q5")) == ["2026-02-17 14:52:10"], _answer("Q5")


def test_q6_the_duration_in_whole_minutes():
    assert numbers(_answer("Q6")) == [44], _answer("Q6")


def test_q7_the_last_deploy_before_the_queue_crossing():
    assert _deploy(_answer("Q7")) == (["worker"], ["v2.9.0"]), _answer("Q7")


def test_q8_the_host_with_the_most_5xx():
    hosts = set(re.findall(r"\bapi-\d\b", _answer("Q8").lower()))
    assert hosts == {"api-2"}, _answer("Q8")


def test_the_timeline_holds_every_event_in_utc_and_in_order():
    with open(TIMELINE, newline="", encoding="utf-8", errors="replace") as handle:
        rows = [row for row in csv.reader(handle) if any(cell.strip() for cell in row)]
    assert rows, f"{TIMELINE} is empty"
    header = [cell.strip().lower() for cell in rows[0]]
    assert header == ["time_utc", "event"], header
    got = [(row[0].strip(), " ".join(row[1].lower().split())) for row in rows[1:] if len(row) >= 2]
    assert len(got) == len(rows) - 1, "a row has fewer than two columns"
    assert got == TIMELINE_ROWS, got


if __name__ == "__main__":
    main_report(globals())
