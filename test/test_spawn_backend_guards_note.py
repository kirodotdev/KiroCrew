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


@pytest.fixture
def note_on_result(tmp_path, monkeypatch):
    """A run whose origin has no tab: the line goes on its result. Returns a restart."""
    from kiro_crew import sel as sel_module
    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.slack import handler

    monkeypatch.setattr(guards, "_said_path", lambda: tmp_path / "subagents" / "guard-lines.json")
    monkeypatch.setattr(guards, "_way_forward", lambda *a: (None, guards.PLACE_SETTINGS))
    monkeypatch.setattr(handler, "get_dashboard_state", lambda: None)
    monkeypatch.setattr(sel_module, "sel", lambda: MagicMock())
    # A restart starts with nothing in memory. ``raising=False`` keeps a reverted
    # fix an assertion failure (prove.py), not an AttributeError.
    return lambda: monkeypatch.setattr(guards, "_unreached", set(), raising=False)


async def _say_on(run_id: str):  # type: ignore[no-untyped-def]
    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id=run_id, task="review", parent_session_key="cron:job-1")
    await guards.say_once("reviewer", "opencode", (guards.GUARD_HOOK,), "cron:job-1", info)
    return info


@pytest.mark.asyncio
async def test_a_note_a_restart_cut_off_is_written_on_the_next_run(note_on_result):
    assert (await _say_on("a1")).guard_note
    assert not (await _say_on("a2")).guard_note
    note_on_result()
    assert (await _say_on("a3")).guard_note


@pytest.mark.asyncio
async def test_a_second_line_on_one_run_lets_the_next_run_say_the_first(note_on_result):
    """A failover hop says the line for its new backend on the same run."""
    from kiro_crew import subagent_backend_guards as guards

    hopped = await _say_on("a1")
    await guards.say_once("reviewer", "claude", (guards.GUARD_HOOK,), "cron:job-1", hopped)
    assert "Claude Code" in hopped.guard_note
    assert (await _say_on("a2")).guard_note


@pytest.mark.asyncio
async def test_a_note_that_reached_the_parent_is_not_written_again(note_on_result):
    from kiro_crew import subagent_backend_guards as guards

    first = await _say_on("a1")
    await guards.note_reached(first)
    note_on_result()
    assert not (await _say_on("a2")).guard_note


@pytest.mark.asyncio
# The manager opens the task store; the fixture closes it on every exit.
@pytest.mark.usefixtures("close_subagent_managers")
@pytest.mark.parametrize(
    "ending, reached, said_again",
    [
        ("", True, False),
        ("_delivery_queued", False, True),
        ("_report_undelivered", False, True),
        # The digest carries a held member's note, so no other run repeats it.
        ("_digest_held", False, False),
    ],
)
async def test_the_note_is_recorded_only_when_the_report_reached_the_parent(
    note_on_result, monkeypatch, ending, reached, said_again
):
    from unittest.mock import AsyncMock

    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.subagent import SubagentManager

    recorded: list = []
    writes: list = []
    real = getattr(guards, "note_reached", None)
    monkeypatch.setattr(
        guards,
        "note_reached",
        lambda info: (recorded.append(info.id), writes.append(real(info) if real else None)),
        raising=False,
    )
    mgr = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock(), max_concurrent=4)
    mgr._fire_event = AsyncMock()
    mgr._write_tombstone = MagicMock()
    mgr._record_cost = MagicMock()
    info = await _say_on("a1b2c3d4")
    mgr._on_done = AsyncMock(side_effect=lambda run: setattr(run, ending, True) if ending else None)
    assert mgr._claim_finalize(info) is True
    await mgr._spawn_terminal_report(
        info,
        source="test",
        injection_timeout_reason="r",  # flake-ok: a reason string, not a duration
        mark_delivered_on_success=True,
    )
    # The record write must not outlive the test's data home.
    for write in writes:
        if write is not None:
            await write
    assert recorded == (["a1b2c3d4"] if reached else [])
    if not reached:
        assert bool((await _say_on("a2")).guard_note) is said_again
