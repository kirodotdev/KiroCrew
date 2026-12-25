"""A turn-opening ``inject`` row (a cron notification) reaches both exports.

The chat shows a drained cron notification as an ``inject`` row, and the reply
after it answers it, so a bundle that kept only ``user`` / ``assistant`` rows
dropped a message the chat shows from the JSON and the Markdown export alike.
"""

from __future__ import annotations

from kiro_crew.dashboard import session_markdown as sm
from kiro_crew.dashboard import session_transfer as st
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.history_schema import PERSON_AUTHORITY_WITHHELD_META_KEY

_CRON_ROW = {
    "role": "inject",
    "content": "CRON PING",
    "ts": "2026-09-09T01:33:00+00:00",
    "meta": {"injectKind": "cron", "cronLabel": "ping"},
}

_ROWS = [
    {"role": "user", "content": "hello", "ts": "2026-09-09T01:30:00+00:00"},
    {"role": "assistant", "content": "hi", "ts": "2026-09-09T01:30:05+00:00"},
    _CRON_ROW,
    {"role": "assistant", "content": "pong", "ts": "2026-09-09T01:33:04+00:00"},
]


def test_a_cron_notification_is_exported_once_as_an_injected_user_turn():
    bundle = st._assemble_bundle(_ROWS, "t", "", "")

    cron = [m for m in bundle["messages"] if m["content"] == "CRON PING"]
    assert cron == [
        {
            "role": "user",
            "content": "CRON PING",
            "ts": "2026-09-09T01:33:00+00:00",
            "injected": "cron",
        }
    ]
    assert [m["content"] for m in bundle["messages"]] == ["hello", "hi", "CRON PING", "pong"]


def test_an_inject_row_that_opened_no_turn_stays_out():
    rows = [
        {"role": "inject", "content": "a /note breadcrumb", "meta": {}},
        {"role": "inject", "content": "resume", "meta": {"injectKind": "recovery"}},
        {"role": "inject", "content": "the same words", "meta": {"injectKind": "user_replay"}},
        {"role": "user", "content": "hello"},
    ]

    bundle = st._assemble_bundle(rows, "t", "", "")

    assert [m["content"] for m in bundle["messages"]] == ["hello"]


def test_a_malformed_inject_kind_is_left_out_without_failing_the_export():
    rows = [
        {"role": "inject", "content": "odd", "meta": {"injectKind": ["cron"]}},
        {"role": "inject", "content": "odder", "meta": {"injectKind": {"k": "cron"}}},
        {"role": "user", "content": "hello"},
    ]

    bundle = st._assemble_bundle(rows, "t", "", "")

    assert [m["content"] for m in bundle["messages"]] == ["hello"]


def test_an_injected_prompt_is_redacted_like_machine_text(monkeypatch):
    seen: list[str] = []

    def _redact(text):
        seen.append(text)
        return text, []

    monkeypatch.setattr(st, "redact_credentials", _redact)
    st._assemble_bundle([_CRON_ROW, {"role": "user", "content": "typed"}], "", "", "")

    assert "CRON PING" in seen and "typed" not in seen


def test_the_importer_accepts_the_injected_turn_as_a_user_turn():
    bundle = st._assemble_bundle(_ROWS, "t", "", "")

    validated, error = st._validate_bundle(bundle)

    assert error is None
    assert {
        "role": "user",
        "content": "CRON PING",
        "ts": "2026-09-09T01:33:00+00:00",
        "injected": True,
    } in validated["messages"]


def test_an_imported_injected_turn_lends_no_person_authority():
    validated, _ = st._validate_bundle(st._assemble_bundle(_ROWS, "t", "", ""))

    rows = st._build_redacted_rows(validated["messages"])

    withheld = {r["content"]: r["meta"].get(PERSON_AUTHORITY_WITHHELD_META_KEY) for r in rows}
    assert withheld == {"hello": None, "hi": None, "CRON PING": True, "pong": None}


def test_an_imported_injected_turn_is_marked_as_text_the_person_did_not_write():
    validated, _ = st._validate_bundle(st._assemble_bundle(_ROWS, "t", "", ""))

    rows = st._build_redacted_rows(validated["messages"])

    marked = {r["content"]: r["meta"].get(TEXT_INJECTED_META_KEY) for r in rows}
    assert marked == {"hello": None, "hi": None, "CRON PING": True, "pong": None}


def test_an_imported_injected_turn_is_redacted_like_machine_text(monkeypatch):
    validated, _ = st._validate_bundle(st._assemble_bundle(_ROWS, "t", "", ""))
    seen: list[str] = []

    def _redact(text):
        seen.append(text)
        return text, []

    monkeypatch.setattr(st, "redact_credentials", _redact)
    st._build_redacted_rows(validated["messages"])

    assert "CRON PING" in seen and "hello" not in seen


def test_an_injected_turn_stays_withheld_after_a_second_transfer():
    # An app's live turn: withheld on its first run, but not an injected row.
    app_turn = {"turnActor": "app", PERSON_AUTHORITY_WITHHELD_META_KEY: True}
    rows = [*_ROWS, {"role": "user", "content": "app says", "meta": app_turn}]

    def transfer(rows):
        bundle = st._assemble_bundle(rows, "t", "", "")
        validated, _ = st._validate_bundle(bundle)
        return bundle["messages"], st._build_redacted_rows(validated["messages"])

    sent, first = transfer(rows)
    resent, second = transfer(first)

    assert [m.get("injected") for m in sent] == [None, None, "cron", None, None]
    assert [m.get("injected") for m in resent] == [None, None, "injected", None, None]
    withheld = {r["content"]: r["meta"].get(PERSON_AUTHORITY_WITHHELD_META_KEY) for r in second}
    assert withheld == {
        "hello": None,
        "hi": None,
        "CRON PING": True,
        "pong": None,
        "app says": None,
    }


def test_the_markdown_export_counts_and_heads_the_cron_message():
    out = "".join(sm.iter_session_markdown(st._assemble_bundle(_ROWS, "t", "", "")))

    assert "| Messages | 4 |" in out
    assert out.count("CRON PING") == 1
    assert "## Cron — 2026-09-09T01:33:00+00:00\n" in out
    assert out.count("## User") == 1


def test_an_unlisted_injected_kind_gets_the_generic_heading():
    heading = sm._message_heading({"role": "user", "injected": "heartbeat", "ts": ""})

    assert heading == "## Injected\n"
