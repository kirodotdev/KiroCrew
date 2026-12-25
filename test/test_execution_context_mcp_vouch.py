"""The two retained MCP server tuples of a session's execution record and its vouch:
the bounds that refuse an oversized tuple, the line each refusal logs, and a real grant
union that stays under them. Split out of ``test_execution_context.py``, whose
``members`` fixture these use.
"""

import logging
from dataclasses import replace

import pytest
from test_execution_context import members as _members_fixture

from kiro_crew import execution_context as execution

members = _members_fixture  # the fixture these tests take, under its own name


@pytest.mark.parametrize("fabric", ["0", "1"])
@pytest.mark.parametrize("field", ["mcp_selection", "mcp_granted"])
def test_an_oversized_mcp_server_tuple_is_not_vouched(members, monkeypatch, field, fabric):
    # With the fabric on the two MCP server tuples are retained too: too many entries,
    # or one entry over the string bound, is not vouched, as an oversized id. Off,
    # main's check: only the strings it has, so every case is vouched.
    from kiro_crew.validation import MAX_SHORT_STRING

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    alice = execution.resolve_member_execution(members, "alice")
    cap = execution.MAX_RETAINED_SERVERS
    cases = {
        "long": (("s" * (MAX_SHORT_STRING + 1),), False),
        "at-cap": (tuple(f"s{i}" for i in range(cap)), True),
        "over-cap": (tuple(f"s{i}" for i in range(cap + 1)), False),
    }
    for label, (names, vouched) in cases.items():
        key = f"dashboard:{field}-{label}"
        record = replace(alice, **{field: names})
        if field == "mcp_granted":
            record = replace(record, mcp_selection=())
        execution.bind_session_execution(key, record, vouch=True)
        expected = vouched or fabric == "0"
        assert (execution.read_vouched_session_execution(key) is not None) is expected, label


@pytest.mark.parametrize("field", ["mcp_selection", "mcp_granted"])
def test_the_overflow_line_names_the_bound_that_refused(members, monkeypatch, caplog, field):
    # A count overflow names the count bound and never "chars"; an over-long entry, like
    # an oversized id, names the string bound.
    from kiro_crew.validation import MAX_SHORT_STRING

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    alice = execution.resolve_member_execution(members, "alice")
    cases = {
        "count": tuple(f"s{i}" for i in range(execution.MAX_RETAINED_SERVERS + 1)),
        "long": ("s" * (MAX_SHORT_STRING + 1),),
    }
    lines = {}
    for label, names in cases.items():
        monkeypatch.setattr(execution, "_vouched_overflow_reported", False)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=execution.__name__):
            execution.bind_session_execution(
                f"dashboard:{field}-{label}", replace(alice, **{field: names}), vouch=True
            )
        lines[label] = " ".join(
            r.getMessage() for r in caplog.records if r.name == execution.__name__
        )
    assert f"{field} holds more than {execution.MAX_RETAINED_SERVERS} entries" in lines["count"]
    assert "chars" not in lines["count"]
    assert f"{field} exceeds {MAX_SHORT_STRING} chars was not vouched" in lines["long"]


def test_a_real_grant_union_of_two_hundred_is_vouched(members, monkeypatch):
    # The writer with no per-record cap: grants accumulate, 16 per call, up to the
    # servers the worker's spec offers. A union of 200 stays far under the bound.
    from kiro_crew import mcp_grant_record

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    alice = execution.resolve_member_execution(members, "alice")
    key = "dashboard:granted"
    servers = {f"srv{i:03d}": {"command": "x"} for i in range(200)}
    spec = {"name": "w", "tools": [f"@{n}" for n in servers], "mcpServers": servers}
    execution.bind_session_execution(key, replace(alice, mcp_selection=()), vouch=True)
    names = sorted(servers)
    for start in range(0, 200, 16):
        mcp_grant_record.grant(
            key, tuple(names[start : start + 16]), granter="", backend="kas", spec_of=lambda r: spec
        )
    granted = execution.read_session_execution(key)
    assert len(granted.mcp_granted) == 200
    execution.bind_session_execution(key, granted, replace_existing=True, vouch=True)
    assert execution.read_vouched_session_execution(key).mcp_granted == granted.mcp_granted


def test_off_an_oversized_id_logs_mains_line(members, monkeypatch, caplog):
    # Off, the string bound's refusal is logged with main's call shape: the field and
    # the bound as two arguments (MAIN_BASE ``_vouch``).
    from kiro_crew.validation import MAX_SHORT_STRING

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(execution, "_vouched_overflow_reported", False)
    alice = execution.resolve_member_execution(members, "alice")
    long = replace(alice, selection_name="s" * (MAX_SHORT_STRING + 1))
    with caplog.at_level(logging.WARNING, logger=execution.__name__):
        execution.bind_session_execution("dashboard:long", long, vouch=True)
    said = [r for r in caplog.records if r.name == execution.__name__]
    (row,) = [r for r in said if "was not vouched" in r.getMessage()]
    assert row.args[-2:] == ("selection_name", MAX_SHORT_STRING)


@pytest.mark.parametrize("fabric", ["0", "1"])
@pytest.mark.parametrize("field", ["mcp_selection", "mcp_granted"])
def test_a_stored_server_list_decodes_to_a_bounded_tuple(members, monkeypatch, field, fabric):
    # The switch off still decodes and keeps both lists, so the decode bounds them. What
    # is cut stays over its bound, so with the switch on it is still not vouched.
    from kiro_crew.validation import MAX_SHORT_STRING

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    alice = execution.resolve_member_execution(members, "alice")
    cap = execution.MAX_RETAINED_SERVERS
    for label, names in {"count": ["s"] * (cap * 4), "long": ["s" * 100_000]}.items():
        record = {execution.EXECUTION_CONTEXT_KEY: {**alice.to_record(), field: names}}
        decoded = execution.execution_from_record(record, required=True)
        kept = getattr(decoded, field)
        assert len(kept) <= cap + 1 and max(map(len, kept)) <= MAX_SHORT_STRING + 1
        key = f"dashboard:{field}-{label}"
        execution.bind_session_execution(key, decoded, vouch=True)
        assert (execution.read_vouched_session_execution(key) is None) is (fabric == "1")
