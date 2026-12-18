"""Soft confirm reads a shell tool's command when its ACP kind is not ``execute``.

The DeepSeek Harness streams its ``bash`` as ``kind: "other"``, so the permission
event is not a shell event and carries no ``shell_command``. The deny tier already
judges such a call's own ``command``/``cmd`` argument
(``tool_identity.raw_shell_commands``); soft confirm reads the same source, so an
irreversible cloud command still gets its confirm card under Trust and its audit row
when nobody is there to ask, as on Kiro. A call that names its MCP server is not read.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.security import soft_confirm

_FIXTURE = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "deepseek" / "permission-request-live.jsonl"
)
_RECORDED_COMMAND = "echo kiro-crew-gate-probe"
_DELETE = "aws s3 rb s3://example-bucket --force"


@pytest.fixture(autouse=True)
def _fresh_caches():
    soft_confirm.reset_cache()


def _deepseek_event(command: str):
    """The recorded DeepSeek ``bash`` pair, replayed with *command* in its place."""
    text = _FIXTURE.read_text(encoding="utf-8").replace(_RECORDED_COMMAND, command)
    frames = [json.loads(line) for line in text.splitlines() if line.strip()]
    caches: dict = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "tool_input_redacted_cache": {},
        "cache_scope": "s",
    }
    names: dict[str, str] = {}
    for frame in frames:
        if frame.get("method") == "session/update":
            parse_session_update(
                frame["params"]["update"],
                harness_tool_name_cache=names,
                harness_backend="deepseek",
                **caches,
            )
        elif frame.get("method") == "session/request_permission":
            event, _ = build_permission_event(
                JsonRpcMessage.from_dict(frame),
                harness_backend="deepseek",
                harness_tool_name_cache=names,
                **caches,
            )
            assert event is not None
            return event
    raise AssertionError("the fixture holds no permission request")


def test_the_recorded_bash_call_is_not_a_shell_event():
    event = _deepseek_event(_DELETE)
    assert event.is_shell is False
    assert event.shell_command is None


def test_an_irreversible_delete_is_held():
    event = _deepseek_event(_DELETE)
    assert soft_confirm.event_command(event) == _DELETE
    hit = soft_confirm.held_hit(event)
    assert hit is not None and hit.row.id == "aws-s3-rm-rb"


def test_a_read_is_not_held():
    assert soft_confirm.held_hit(_deepseek_event("aws s3 ls")) is None


@pytest.mark.asyncio
async def test_unattended_writes_its_audit_row():
    log = MagicMock()
    with (
        patch.object(
            soft_confirm,
            "off_state",
            return_value=soft_confirm.OffState(
                all_off=False, off_ids=frozenset(), on_ids=frozenset()
            ),
        ),
        patch("kiro_crew.sel.sel", return_value=log),
    ):
        await soft_confirm.audit_unattended(
            _deepseek_event(_DELETE), session_key="cron:1", agent="a", surface="headless"
        )
    log.log_tool_invocation.assert_called_once()
    assert log.log_tool_invocation.call_args.kwargs["metadata"]["rule"] == "aws-s3-rm-rb"


def test_a_call_that_names_its_mcp_server_is_not_read():
    event = _deepseek_event(_DELETE)
    event.mcp_server_name = "some-server"
    assert soft_confirm.event_command(event) == ""
