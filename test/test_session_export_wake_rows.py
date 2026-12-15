"""A sub-agent report and a wake that opened a turn reach a sent copy and both exports.

The chat stores a drained sub-agent result as a ``subagent`` row and a monitor or
AutoNudge wake as a ``nudge`` row, and the reply after each answers it, so the
bundle carries each in place or the copy shows replies to nothing.
"""

from __future__ import annotations

from kiro_crew.dashboard import session_markdown as sm
from kiro_crew.dashboard import session_transfer as st
from kiro_crew.history_schema import PERSON_AUTHORITY_WITHHELD_META_KEY

_ROWS = [
    {"role": "user", "content": "Find why the import failed.", "ts": "2026-12-01T01:00:00+00:00"},
    {"role": "assistant", "content": "Starting a sub-agent.", "ts": "2026-12-01T01:00:05+00:00"},
    {"role": "subagent", "content": "REPORT imports-2026", "ts": "2026-12-01T01:05:00+00:00"},
    {"role": "assistant", "content": "Found the cause.", "ts": "2026-12-01T01:05:04+00:00"},
    {"role": "nudge", "content": "WAKE rerun", "ts": "2026-12-01T01:10:00+00:00"},
    {"role": "assistant", "content": "The rerun finished.", "ts": "2026-12-01T01:10:04+00:00"},
]


def test_a_report_and_a_wake_travel_in_place_as_injected_user_turns():
    bundle = st._assemble_bundle(_ROWS, "t", "", "")

    assert [(m["role"], m["content"], m.get("injected")) for m in bundle["messages"]] == [
        ("user", "Find why the import failed.", None),
        ("assistant", "Starting a sub-agent.", None),
        ("user", "REPORT imports-2026", "subagent"),
        ("assistant", "Found the cause.", None),
        ("user", "WAKE rerun", "nudge"),
        ("assistant", "The rerun finished.", None),
    ]


def test_a_steered_report_or_wake_opened_no_turn_and_stays_out():
    rows: list[dict] = [
        {"role": "user", "content": "hello"},
        {"role": "subagent", "content": "steered report", "meta": {"steer": True}},
        {"role": "nudge", "content": "steered wake", "meta": {"steer": True}},
        {"role": "assistant", "content": "hi"},
    ]

    bundle = st._assemble_bundle(rows, "t", "", "")

    assert [m["content"] for m in bundle["messages"]] == ["hello", "hi"]


def test_a_report_is_redacted_like_machine_text(monkeypatch):
    seen: list[str] = []

    def _redact(text):
        seen.append(text)
        return text, []

    monkeypatch.setattr(st, "redact_credentials", _redact)
    st._assemble_bundle(_ROWS, "", "", "")

    assert "REPORT imports-2026" in seen and "WAKE rerun" in seen
    assert "Find why the import failed." not in seen


def test_the_importer_stores_the_report_and_the_wake_as_automation():
    validated, error = st._validate_bundle(st._assemble_bundle(_ROWS, "t", "", ""))
    assert error is None

    rows = st._build_redacted_rows(validated["messages"])

    withheld = {r["content"]: r["meta"].get(PERSON_AUTHORITY_WITHHELD_META_KEY) for r in rows}
    assert withheld["REPORT imports-2026"] is True
    assert withheld["WAKE rerun"] is True
    assert withheld["Find why the import failed."] is None


def test_the_markdown_export_names_the_sender():
    out = "".join(sm.iter_session_markdown(st._assemble_bundle(_ROWS, "t", "", "")))

    assert "| Messages | 6 |" in out
    assert "## Sub-agent — 2026-12-01T01:05:00+00:00\n" in out
    assert "## Wake — 2026-12-01T01:10:00+00:00\n" in out
    assert out.count("## User") == 1


def test_an_empty_report_or_wake_is_left_out():
    rows = [
        {"role": "user", "content": "hello"},
        {"role": "subagent", "content": ""},
        {"role": "nudge", "content": ""},
        {"role": "assistant", "content": "hi"},
    ]

    assert [m["content"] for m in st._assemble_bundle(rows, "t", "", "")["messages"]] == [
        "hello",
        "hi",
    ]


def test_a_reexported_copy_still_sends_the_report_as_injected():
    validated, error = st._validate_bundle(st._assemble_bundle(_ROWS, "t", "", ""))
    assert error is None
    imported = st._build_redacted_rows(validated["messages"])

    again = st._assemble_bundle(imported, "t", "", "")["messages"]

    flagged = {m["content"]: m.get("injected") for m in again}
    assert flagged["REPORT imports-2026"] == "injected"
    assert flagged["WAKE rerun"] == "injected"
    assert flagged["Find why the import failed."] is None
