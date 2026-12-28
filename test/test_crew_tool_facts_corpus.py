"""What each engine's recorded frames say of a tool call, read by both parsers.

``test/fixtures/acp_frames`` holds real frames of every engine. The facts of a call
(``kiro_crew.acp.tool_call_facts``) are read from them by the shared parser and by
``AcpClient``'s, and both are held to the frames themselves: no status, kind, input,
edit or location an engine sent is lost, and nothing it did not send is given.
"""

from __future__ import annotations

from typing import Any

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from acp_frame_replay_harness import backend_dirs, fixture_files, read_fixture

from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.tool_call_facts import ACP_TOOL_STATUSES, ToolCallFacts, facts_event
from kiro_crew.acp.types import AcpEvent, JsonRpcMessage

BACKENDS = [path.name for path in backend_dirs()]
#: The engines whose recordings hold a call that failed, in the engine's own word.
SAY_FAILED = {
    "antigravity",
    "antigravity-cli",
    "claude",
    "copilot",
    "deepseek",
    "kas",
    "kiro",
    "mimocode",
    "opencode",
    "pi",
    "strands",
}


def _caches() -> dict[str, Any]:
    names = ("tool_input", "shell", "raw_params", "mcp_server_name", "tool_name")
    return {**{f"{name}_cache": {} for name in names}, "tool_input_redacted_cache": {}}


def _params(backend: str, method: str) -> list[list[dict[str, Any]]]:
    found = []
    for path in fixture_files():
        if path.parent.name == backend:
            _, frames = read_fixture(path)
            found.append([f["params"] for f in frames if f.get("method") == method])
    return found


def _tool_updates(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    updates = [p.get("update") for p in params]
    kinds = ("tool_call", "tool_call_update")
    return [u for u in updates if isinstance(u, dict) and u.get("sessionUpdate") in kinds]


def _by_client(client: AcpClient, update: dict[str, Any]) -> list[AcpEvent]:
    """The events ``AcpClient``'s turn loop makes of one frame (``client_turn``)."""
    msg = JsonRpcMessage(params={"update": update})
    made = [
        client._extract_tool_event(msg),
        client._extract_tool_call_update(msg),
        client._extract_tool_call_refinement(msg),
    ]
    events = [event for event in made if event]
    return events or [event for event in (facts_event(update),) if event]


def _facts(events: list[AcpEvent]) -> list[ToolCallFacts]:
    return [event.tool_facts for event in events if event.tool_facts is not None]


def _sent(update: dict[str, Any]) -> dict[str, Any]:
    """What the frame itself holds, read without the code under test."""
    content = update.get("content") if isinstance(update.get("content"), list) else []
    diffs = [(b.get("path"), b.get("oldText"), b.get("newText")) for b in content if "newText" in b]
    status = update.get("status")
    assert status is None or status in ACP_TOOL_STATUSES
    return {
        "status": status,
        "kind": update.get("kind") or None,
        "raw_input": update["rawInput"] if isinstance(update.get("rawInput"), dict) else None,
        "diffs": tuple(diffs) or None,
        "locations": (
            tuple((p["path"], p.get("line")) for p in update["locations"])
            if isinstance(update.get("locations"), list)
            else None
        ),
    }


@pytest.mark.parametrize("backend", BACKENDS)
def test_both_parsers_give_every_field_the_engine_sent_and_no_other(backend: str) -> None:
    seen = set()
    for params in _params(backend, "session/update"):
        caches, client = _caches(), AcpClient()
        for update in _tool_updates(params):
            sent = _sent(update)
            seen.add(sent["status"])
            says = any(sent[name] is not None for name in ("status", "diffs", "locations"))
            for events in (
                parse_session_update(update, **caches),
                _by_client(client, update),
            ):
                facts = _facts(events)
                assert facts or not says, update
                for fact in facts:
                    assert {name: getattr(fact, name) for name in sent} == sent
    assert ("failed" in seen) == (backend in SAY_FAILED)


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_approvals_options_are_the_ones_the_engine_offered(backend: str) -> None:
    for params in _params(backend, "session/request_permission"):
        for request in params:
            event, _ = build_permission_event(
                JsonRpcMessage(id=1, method="session/request_permission", params=request)
            )
            offered = [
                {"id": o["optionId"], "kind": o.get("kind"), "label": o.get("name")}
                for o in request["options"]
            ]
            assert event.engine_options == (offered or None)


# ── frames no recording holds ────────────────────────────────────────────────


def _update(**fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call_update", "toolCallId": "c1", **fields}


def _output(text: str) -> list[dict[str, Any]]:
    return [{"type": "content", "content": {"type": "text", "text": text}}]


@pytest.mark.parametrize(
    ("update", "truncated", "size"),
    [
        pytest.param(_update(content=_output("héllo")), False, 6, id="whole"),
        pytest.param(_update(content=_output("x" * 2_000_000)), True, 2_000_000, id="we-cut"),
        pytest.param(
            _update(content=_output("tail"), rawOutput={"metadata": {"truncated": True}}),
            True,
            None,
            id="engine-cut-metadata",
        ),
        pytest.param(
            _update(content=_output("tail"), rawOutput={"truncated": True}),
            True,
            None,
            id="engine-cut",
        ),
        pytest.param(
            _update(
                content=_output("tail"),
                _meta={"claudeCode": {"toolResponse": {"truncated": True}}},
            ),
            True,
            None,
            id="engine-cut-claude",
        ),
        pytest.param(_update(status="completed"), None, None, id="no-output"),
    ],
)
def test_the_outputs_size_is_what_the_gateway_knows(
    update: dict[str, Any], truncated: bool | None, size: int | None
) -> None:
    update = {"status": "completed", **update}
    for events in (parse_session_update(update, **_caches()), _by_client(AcpClient(), update)):
        (fact,) = _facts(events)
        assert (fact.output_truncated, fact.output_bytes) == (truncated, size)


def test_a_frame_that_shows_nothing_still_says_its_status_and_locations() -> None:
    update = _update(status="in_progress", locations=[{"path": "a.py", "line": 3}, {"line": 1}])
    for events in (parse_session_update(update, **_caches()), _by_client(AcpClient(), update)):
        (event,) = events
        assert (event.kind, event.tool_call_id) == ("tool_call_facts", "c1")
        assert event.tool_facts == ToolCallFacts(status="in_progress", locations=(("a.py", 3),))


@pytest.mark.parametrize(
    ("status", "kept"), [("done", ""), ("", None), (None, None), (7, None), ("failed", "failed")]
)
def test_a_status_acp_does_not_define_is_not_guessed(status: Any, kept: str | None) -> None:
    update = _update(status=status, content=_output("Error: it failed"))
    (fact,) = _facts(parse_session_update(update, **_caches()))
    assert fact.status == kept
