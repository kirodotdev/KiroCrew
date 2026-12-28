"""What a live session was handed, and the one matcher on it (``agent_sdk.session_tool_record``)."""

from __future__ import annotations

import gc
from typing import Any

import pytest

from kiro_crew.agent_sdk import session_tool_record as str_mod
from kiro_crew.agent_sdk.session_tool_record import (
    grants,
    hands_agent_batch,
    live_session_tools,
    record_session_tools,
    switch_session_agent,
)

CORE = "kirocrew-core"
WIRE = [{"name": CORE}, {"name": "eventsfake"}]


def _record(entry: dict[str, Any], wire: Any = WIRE, agent: str = "a") -> Any:
    return str_mod.SessionToolRecord(agent, [{"id": agent, **entry}], wire)


@pytest.mark.parametrize(
    "entry, granted",
    [
        ({"tools": "*"}, True),
        ({"tools": ["@kirocrew-core"]}, True),
        ({"tools": ["@kirocrew-core/monitor_watch"]}, True),
        ({"tools": ["@kirocrew-core/monitor_*"]}, True),
        ({"tools": ["mcp_kirocrew_core_monitor_watch"]}, True),
        # F4: KAS grants a mounted MCP tool through its @mcp tag.
        ({"tools": ["@mcp"]}, True),
        ({"tools": ["@kirocrew-core/skill_search"]}, False),
        ({"tools": ["@other"]}, False),
        ({"tools": []}, False),
        ({"tools": "*", "excludedTools": ["@kirocrew-core/monitor_watch"]}, False),
        ({"tools": "*", "excludedTools": ["@kirocrew-core"]}, False),
        ({"tools": "*", "excludedTools": ["mcp_kirocrew_core_*"]}, False),
        # F4: a glob over a tag takes the tool away, as KAS matches it.
        ({"tools": "*", "excludedTools": ["@mc?"]}, False),
        ({"tools": "*", "excludedTools": ["@kirocrew-core/skill_search"]}, True),
        (
            {"tools": "*", "permissions": {"rules": [{"effect": "deny", "capability": "mcp"}]}},
            False,
        ),
        (
            {
                "tools": "*",
                "permissions": {
                    "rules": [
                        {"effect": "deny", "capability": "mcp", "match": [f"{CORE}/monitor_*"]}
                    ]
                },
            },
            False,
        ),
        # F5: a deny on another core tool leaves the watch.
        (
            {
                "tools": "*",
                "permissions": {
                    "rules": [
                        {"effect": "deny", "capability": "mcp", "match": [f"{CORE}/skill_search"]}
                    ]
                },
            },
            True,
        ),
        (
            {
                "tools": "*",
                "permissions": {"rules": [{"effect": "deny", "capability": "fs", "match": ["/x"]}]},
            },
            True,
        ),
    ],
)
def test_the_one_matcher_reads_tools_exclusions_and_denies(
    entry: dict[str, Any], granted: bool
) -> None:
    assert grants(_record(entry), CORE, "monitor_watch") is granted


def test_a_server_the_session_does_not_mount_grants_nothing() -> None:
    # F1: tools "*" with kirocrew-core muted: KAS was never sent the server.
    assert (
        grants(_record({"tools": "*"}, wire=[{"name": "eventsfake"}]), CORE, "monitor_watch")
        is False
    )
    own = {"tools": "*", "mcpServers": {CORE: {"command": "x"}}}
    assert grants(_record(own, wire=[]), CORE, "monitor_watch") is True


def test_the_agent_that_runs_decides_not_the_slot_name() -> None:
    # F3: the batch names the runtime agent; a mode switch moves the record with it.
    batch = [
        {"id": "template", "tools": ["@kirocrew-core"]},
        {"id": "other", "tools": ["@eventsfake"]},
    ]
    record = str_mod.SessionToolRecord("template", batch, WIRE)
    assert grants(record, CORE, "monitor_watch") is True
    switch_session_agent(record, "other")
    assert grants(record, CORE, "monitor_watch") is False


def test_what_the_batch_carries_is_what_is_judged() -> None:
    # F2: a checkout's switch-offs reach the batch KAS is handed; the record reads the batch.
    entry = {
        "tools": "*",
        "excludedTools": ["@kirocrew-core/monitor_watch", "@kirocrew-core/monitor_start"],
    }
    record = _record(entry)
    assert not grants(record, CORE, "monitor_watch")
    assert not grants(record, CORE, "monitor_start")


def test_only_a_harness_that_sends_an_agent_batch_is_recorded() -> None:
    assert hands_agent_batch([{"id": "a", "tools": []}], "a") is True
    assert hands_agent_batch([{"id": "a", "tools": "*"}], "a") is True
    assert hands_agent_batch([{"id": "b", "tools": "*"}], "a") is False
    assert hands_agent_batch(None, "a") is False
    assert hands_agent_batch([{"id": "a"}], "a") is False


def test_a_record_lives_as_long_as_its_session_and_a_start_without_a_batch_forgets_it() -> None:
    key = "dash:record-life"
    held = record_session_tools(key, "a", [{"id": "a", "tools": "*"}], WIRE)
    assert live_session_tools(key) is held
    again = record_session_tools(key, "a", [{"id": "a", "tools": "*"}], WIRE)
    assert again is not None and held is not None and again.start != held.start
    assert record_session_tools(key, "a", None, ()) is None
    assert live_session_tools(key) is None
    kept = record_session_tools(key, "a", [{"id": "a", "tools": "*"}], WIRE)
    assert live_session_tools(key) is kept
    del kept
    gc.collect()
    assert live_session_tools(key) is None
    assert grants(None, CORE, "monitor_watch") is False
