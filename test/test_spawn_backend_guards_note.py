"""A fallback guard notice reaches the reader without changing the run's output."""

import argparse
import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

NOTE = "The reviewer's check before each tool call does not run."


@pytest.mark.parametrize("error", ["", "run failed"])
def test_batch_member_keeps_note(error, monkeypatch):
    from kiro_crew.mcp_tools.spawn_parts import wave

    status = {"done": True, "result": "answer", "guard_note": NOTE, "error": error}
    monkeypatch.setattr(wave.mcp_core, "_get", lambda path: status)
    step = wave._SubAgentsStep(
        sa_ids=["a1"], sa_errors=[], parent_session="", max_wait=5, inline_result=lambda p, t: t
    )
    record = json.loads(step._collect().split("\n\n")[0])
    assert record["status"] == ("error" if error else "completed")
    assert record["text"] == "answer"
    assert record["guard_note"] == NOTE


def test_notification_keeps_note_before_long_result():
    from kiro_crew.slack.gateway import _compose_subagent_completion
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id="a1", task="review", guard_note=NOTE)
    info.result = "long answer " * 200
    report = _compose_subagent_completion(info, _flush_only=False)
    assert report.body.splitlines()[0] == NOTE
    assert info.result in report.body


def test_cli_wait_keeps_note_off_stdout(monkeypatch, capsys):
    from kiro_crew import cli_commands as cli

    responses = iter([{"id": "a1"}, {"done": True, "result": "answer", "guard_note": NOTE}])
    monkeypatch.setattr(cli, "_internal_secret", lambda port: "test")
    monkeypatch.setattr(
        cli, "_gateway_send", lambda *args: io.StringIO(json.dumps(next(responses)))
    )
    cli._spawn_run(
        argparse.Namespace(task="review", fire_and_forget=False, port=1), "http://127.0.0.1"
    )
    captured = capsys.readouterr()
    assert captured.out == "answer\n"
    assert NOTE in captured.err.splitlines()


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["cli", "mcp"])
async def test_list_keeps_note_from_live_record(reader, monkeypatch, capsys):
    from kiro_crew import cli_commands as cli
    from kiro_crew.dashboard.messaging_api import run_views
    from kiro_crew.mcp_tools.spawn_parts import listing
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id="a1", task="review", guard_note=NOTE)
    info.done = True
    request = MagicMock()
    request.get.side_effect = {}.get
    request.query = {}
    request.headers = {}
    state = MagicMock()
    state.subagents = SimpleNamespace(all_agents=[info])
    request.app = {"state": state}
    payload = json.loads((await run_views.api_spawn_list(request)).body)
    if reader == "mcp":
        monkeypatch.setattr(listing.mcp_core, "_get", lambda path: payload)
        monkeypatch.setattr(listing.mcp_core, "list_agents", lambda: [])
        text = listing.spawn_list("spawn_list", {})
    else:
        monkeypatch.setattr(cli, "_internal_secret", lambda port: "test")
        monkeypatch.setattr(cli, "_gateway_send", lambda *args: io.StringIO(json.dumps(payload)))
        cli._spawn(argparse.Namespace(spawn_action="list", port=1))
        text = capsys.readouterr().out
    assert NOTE in text


def test_wave_notification_keeps_held_members_note(monkeypatch):
    from kiro_crew.slack import gateway
    from kiro_crew.subagent import SubagentInfo

    monkeypatch.setattr(gateway, "SUBAGENT_DIGEST_CHUNK_SIZE", 2)
    orchestrator = SimpleNamespace(_batch_progress={}, subagent_mgr=None, dashboard_state=None)
    for index, note in enumerate((NOTE, "")):
        info = SubagentInfo(id=f"a{index}", task="review", guard_note=note)
        info.done = True
        report = gateway._compose_subagent_completion(info, _flush_only=False)
        chunk = gateway.GatewayOrchestrator._subagent_wave_digest(
            orchestrator,
            info,
            report=report,
            _flush_only=False,
            _batch_id="wave",
            _batch_total=2,
            _no_batch_pending=index == 1,
            _injection_slot_name="",
        )
        if index == 0:
            assert chunk is None
    assert chunk.body.splitlines()[0] == NOTE
