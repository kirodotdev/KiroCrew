"""One governance row per check when every item permits (``decisions.audit_batch``).

The gate-level tests (two rows per send, a denial row by row, the rows written
inside the policy bracket) live with the real policy fixtures in
``test_decisions_provider_allowlist.py``. These pin the batch's own rules.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from kiro_crew.decisions import audit_batch


def _row(item: str, outcome: str = "allowed", **extra) -> dict:
    return {
        "session_key": "dashboard:ui",
        "agent": "kirocrew",
        "tool_name": "dashboard_config_decisions",
        "scope": "capabilities.decisions",
        "item": item,
        "outcome": outcome,
        "rule": "r",
        "layer": "l",
        "reason": "",
        **extra,
    }


@pytest.fixture
def written(monkeypatch):
    import kiro_crew.sel as sel_mod

    fake = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: fake)
    # No companion patterns in a unit test: the context pass leaves text as it is.
    monkeypatch.setattr("kiro_crew.platform.context.redact_via_context", lambda text: text)
    return lambda: [c.kwargs for c in fake.log_governance_decision.call_args_list]


def _run(rows: list[dict]) -> None:
    with audit_batch.collect() as batch:
        for row in rows:
            batch.add(**row)


class TestTheBatch:
    def test_permitted_rows_are_written_as_one_row(self, written):
        _run([_row(""), _row("providers:jev"), _row("points:memory.recall")])
        [row] = written()
        assert row["item"] == "capabilities.decisions; providers:jev; points:memory.recall"
        assert row["scope"] == "capabilities.decisions"
        assert row["rule"] == "r; r; r"

    def test_nothing_is_written_before_the_block_ends(self, written):
        with audit_batch.collect() as batch:
            batch.add(**_row(""))
            batch.add(**_row("providers:jev"))
            assert written() == []
        assert len(written()) == 1

    def test_one_permitted_row_is_written_as_it_is(self, written):
        _run([_row("providers:jev")])
        assert written() == [_row("providers:jev")]

    def test_a_denied_row_writes_every_row_by_itself(self, written):
        rows = [_row(""), _row("points:memory.recall", "denied")]
        _run(rows)
        assert written() == rows

    def test_a_block_that_raises_writes_every_row_by_itself(self, written):
        rows = [_row(""), _row("providers:jev")]
        with pytest.raises(RuntimeError):
            with audit_batch.collect() as batch:
                for row in rows:
                    batch.add(**row)
                raise RuntimeError("boom")
        assert written() == rows

    def test_a_row_added_after_the_block_is_written_at_once(self, written):
        with audit_batch.collect() as batch:
            batch.add(**_row(""))
            batch.add(**_row("providers:jev"))
        batch.add(**_row("points:memory.recall"))
        assert written()[-1] == _row("points:memory.recall")
        assert len(written()) == 2

    def test_a_line_longer_than_the_cli_prints_is_written_row_by_row(self, written):
        long_items = [f"endpoints:{'h' * 40}{n}.example" for n in range(3)]
        assert len(audit_batch.JOIN.join(long_items)) > audit_batch.MAX_COALESCED_CHARS
        _run([_row(item) for item in long_items])
        assert [r["item"] for r in written()] == long_items

    def test_a_line_the_redaction_would_rewrite_is_written_row_by_row(self, written, monkeypatch):
        """A rewritten line can grow past the CLI's view after the length check."""
        monkeypatch.setattr(
            "kiro_crew.platform.context.redact_via_context", lambda text: text + "*"
        )
        rows = [_row(""), _row("providers:jev")]
        _run(rows)
        assert written() == rows

    def test_the_cap_is_what_the_cli_prints_of_resources(self):
        import inspect

        from kiro_crew import cli_commands_security

        source = inspect.getsource(cli_commands_security)
        assert f"_safe('resources')[:{audit_batch.MAX_COALESCED_CHARS}]" in source

    def test_a_value_carrying_the_separator_is_written_row_by_row(self, written):
        rows = [_row(""), _row(f"models:a{audit_batch.JOIN}b")]
        _run(rows)
        assert written() == rows

    def test_mixed_scopes_are_kept_in_order(self, written):
        _run([_row(""), _row("", scope="capabilities.decisions_local")])
        [row] = written()
        assert row["scope"] == "capabilities.decisions; capabilities.decisions_local"

    def test_rows_from_two_callers_are_never_merged(self, written):
        _run([_row("providers:jev"), _row("points:memory.recall", session_key="chat-1")])
        assert [r["item"] for r in written()] == ["providers:jev", "points:memory.recall"]

    def test_no_batch_is_open_outside_a_check(self):
        assert audit_batch.current() is None
        with audit_batch.collect() as batch:
            assert audit_batch.current() is batch
        assert audit_batch.current() is None
