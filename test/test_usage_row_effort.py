"""A usage row records the reasoning effort a turn asked for, and ``usage --by effort`` reads it.

The chat turn writes the level it asked for at admission, a sub-agent run its
per-spawn level when the gateway knows it, every other writer none. The report
groups by a known level; any other row is unattributed.
"""

import argparse
import asyncio
import json
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

import kiro_crew.cli_commands_usage as cli_usage_mod
from kiro_crew import cli_commands, cli_parser_gateway, usage_rows
from kiro_crew.acp.types import STOP_REASON_END_TURN, TurnUsage
from kiro_crew.dashboard import chat_persistence, chat_runner
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_store
from kiro_crew.testing.clock import ManualClock

_NOW = datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)


@pytest.fixture
def _shards(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_store, "_TOKEN_USAGE_DIR", tmp_path)
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    return tmp_path


def _rows(shard_dir):
    return [
        json.loads(line)
        for path in sorted(shard_dir.glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def _build(model="model-b", credits=1.5, **kwargs):
    return usage_mod._build_token_record(
        "chat-1", model, TurnUsage(credits=credits), "acp", _NOW, **kwargs
    )


@pytest.mark.parametrize(("level", "written"), [("high", "high"), ("", None)])
def test_the_builder_writes_a_level_only_when_set(level, written):
    assert _build(reasoning_effort=level).get("reasoning_effort") == written


class TestOtherWriters:
    @pytest.mark.asyncio
    async def test_a_writer_passing_no_level_writes_none(self, _shards):
        await usage_mod.persist_token_record_async(
            "cron:job-1", "model-a", TurnUsage(credits=2.0), provider="acp", surface="cron"
        )
        (row,) = _rows(_shards)
        assert row["model"] == "model-a"
        assert "reasoning_effort" not in row


def _stub_seam(monkeypatch):
    monkeypatch.setattr(chat_runner, "read_turn_model", lambda c: "served-model")
    monkeypatch.setattr(chat_runner, "read_context_tokens", lambda c: (10, 100))
    monkeypatch.setattr(chat_runner, "read_effective_agent", lambda c: "kirocrew")
    monkeypatch.setattr(chat_runner, "telemetry_channel_of", lambda sk: "dashboard")
    monkeypatch.setattr(
        chat_runner, "capabilities_of", lambda c: SimpleNamespace(provider_seam="acp")
    )


def _seam_slot(**fields):
    base = dict(
        key="chat-1",
        model="pinned-model",
        agent="default",
        _app="",
        model_withheld=None,
        reasoning_effort="low",
        _deferred_model_switch_key=None,
        _billed_usage=None,
    )
    base.update(fields)
    return SimpleNamespace(**base)


def _seam_turn(slot, **turn_fields):
    """A turn ending without its complete event, holding what its admission asked for."""
    base = dict(
        slot=slot,
        client=object(),
        session_key="chat-1",
        _turn_usage_persisted=False,
        _turn_usage_noted=False,
        _abnormal_usage=None,
        _stop_reason="",
        _turn_stats0=None,
        _saw_text_chunk=True,
        turn_exit=SimpleNamespace(),
    )
    base.update(turn_fields)
    return SimpleNamespace(**base)


async def _seam_row(shards, turn):
    await chat_runner._record_abnormal_turn_usage(turn, "cancelled", (TurnUsage(credits=4.0), 5))
    assert turn._turn_usage_persisted is True
    (row,) = _rows(shards)
    return row


class TestDashboardWriter:
    @pytest.mark.asyncio
    async def test_the_cut_turn_row_names_the_level_the_turn_asked_for(self, _shards, monkeypatch):
        _stub_seam(monkeypatch)
        asked = {"model": "pinned-model", "reasoning_effort_override": "low"}
        row = await _seam_row(_shards, _seam_turn(_seam_slot(), _allocation_kwargs=asked))
        assert row["model"] == "served-model"
        assert row.get("reasoning_effort") == "low"

    @pytest.mark.asyncio
    async def test_a_pick_made_while_the_reply_streams_is_not_on_the_cut_turns_row(
        self, _shards, monkeypatch
    ):
        _stub_seam(monkeypatch)
        # The slot already holds the level the next turn takes.
        slot = _seam_slot(reasoning_effort="max")
        asked = {"model": "pinned-model", "reasoning_effort_override": "low"}
        row = await _seam_row(_shards, _seam_turn(slot, _allocation_kwargs=asked))
        assert row.get("reasoning_effort") == "low"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("override", ["", None])
    async def test_a_turn_that_named_no_level_writes_none(self, _shards, monkeypatch, override):
        _stub_seam(monkeypatch)
        asked = {"model": "pinned-model", "reasoning_effort_override": override}
        row = await _seam_row(_shards, _seam_turn(_seam_slot(), _allocation_kwargs=asked))
        assert row["model"] == "served-model"
        assert "reasoning_effort" not in row

    @pytest.mark.asyncio
    async def test_a_turn_cut_before_its_admission_still_writes_its_row(self, _shards, monkeypatch):
        _stub_seam(monkeypatch)
        row = await _seam_row(_shards, _seam_turn(_seam_slot()))
        assert row["credits"] == pytest.approx(4.0)
        assert "reasoning_effort" not in row

    @pytest.mark.asyncio
    @pytest.mark.parametrize("picked_mid_stream", [False, True])
    async def test_the_complete_path_passes_the_level_the_turn_asked_for(
        self, tmp_path, monkeypatch, picked_mid_stream
    ):
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        monkeypatch.setattr(usage_store, "_TOKEN_USAGE_DIR", tmp_path)
        state = _make_state(tmp_path)
        client = MagicMock()
        client.client = client
        state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
        state.sessions.release = MagicMock()
        state.sessions.reset = AsyncMock()
        state.sessions.set_approval_policy = MagicMock()
        state.sessions.check_context_usage = MagicMock()
        state.sessions.get_slack_link = MagicMock(return_value=(None, None))
        state.sessions.record_failure = AsyncMock()
        state.broadcast_ws = MagicMock()
        state.push_slots_update = MagicMock()
        state.is_yolo_active = MagicMock(return_value=False)
        state._background_tasks = set()
        client.shutdown = AsyncMock()
        client.context_usage_pct = MagicMock(return_value=1.0)
        slot = state.get_or_create_slot("effort-row-slot")
        slot.append("user", "hello", "msg msg-u")
        slot.reasoning_effort = "high"

        async def _complete(msg):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answer")
            if picked_mid_stream:
                # The effort route's busy branch: the slot keeps the new level
                # at once and the session takes it at the next turn.
                slot.reasoning_effort = "low"
            yield LLMEvent(
                kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN, usage=TurnUsage(credits=1.0)
            )

        client.stream = _complete
        client.stream_command = _complete
        seen: list[dict] = []

        async def _capture(slot_key, model, event, **kwargs):
            seen.append(kwargs)

        monkeypatch.setattr(chat_runner, "persist_token_record_async", _capture)
        await chat_runner._run_chat(state, slot, "test message")
        assert len(seen) == 1
        assert seen[0].get("reasoning_effort") == "high"


class _Manager:
    def __init__(self):
        self._report_tasks: set = set()


async def _subagent_row(shards, monkeypatch, info):
    from kiro_crew import subagent as ns
    from kiro_crew.subagent_manager.usage_row import persist_usage_row

    monkeypatch.setattr(ns, "provider_fallback_active", lambda c: False)
    coordinator = SimpleNamespace(_manager=_Manager())
    client = SimpleNamespace(model_pin_refused="", model_pin_partial="")
    persist_usage_row(
        coordinator, TurnUsage(credits=2.0), "sub-1", client, info, "a1", False, [0.0]
    )
    await asyncio.gather(*list(coordinator._manager._report_tasks))
    (row,) = _rows(shards)
    return row


class TestSubagentWriter:
    @pytest.mark.asyncio
    async def test_a_run_names_the_level_its_spawn_asked_for(self, _shards, monkeypatch):
        info = SimpleNamespace(model="model-a", reasoning_effort="high", app="")
        row = await _subagent_row(_shards, monkeypatch, info)
        assert row["model"] == "model-a"
        assert row.get("reasoning_effort") == "high"

    @pytest.mark.asyncio
    async def test_a_level_the_gateway_does_not_know_stays_off_the_row(self, _shards, monkeypatch):
        info = SimpleNamespace(model="model-a", reasoning_effort="not-a-level", app="")
        row = await _subagent_row(_shards, monkeypatch, info)
        assert row["model"] == "model-a"
        assert "reasoning_effort" not in row

    @pytest.mark.asyncio
    async def test_a_run_record_without_the_field_still_writes_its_row(self, _shards, monkeypatch):
        row = await _subagent_row(_shards, monkeypatch, SimpleNamespace(model="model-a", app=""))
        assert row["model"] == "model-a"
        assert "reasoning_effort" not in row

    @pytest.mark.asyncio
    async def test_a_run_with_no_level_writes_none(self, _shards, monkeypatch):
        info = SimpleNamespace(model="", reasoning_effort="", app="")
        row = await _subagent_row(_shards, monkeypatch, info)
        assert "reasoning_effort" not in row


def _stored_rows() -> list[dict]:
    """Four stored rows: a built-in level, a level only an engine reported (outside this
    process's set), one without the key, one that is not a level's shape."""
    rows = [_build(credits=credits) for credits in (3.0, 2.0, 1.0, 0.5)]
    for row, level in zip(rows, ("high", "ultra", None, "Not A Level\n")):
        if level is not None:
            row["reasoning_effort"] = level
    return rows


def _report_rows(report: dict) -> dict[str, dict]:
    return {row["key"]: row for row in report["rows"]}


class TestEffortReport:
    def test_build_report_groups_each_stored_level_and_unattributes_the_rest(self):
        assert "ultra" not in chat_persistence.get_reasoning_effort_values()
        rows = [usage_rows._row_from(obj) for obj in _stored_rows()]
        today = date.fromisoformat(rows[0].day)
        report = usage_rows.build_report(rows, by="effort", days=1, today=today)
        buckets = _report_rows(report)
        assert report["by"] == "effort"
        assert set(buckets) == {"high", "ultra", usage_rows.UNATTRIBUTED_KEY}
        assert buckets["high"]["credits"] == pytest.approx(3.0)
        assert buckets["ultra"]["credits"] == pytest.approx(2.0)
        unattributed = buckets[usage_rows.UNATTRIBUTED_KEY]
        assert unattributed["turns"] == 2 and unattributed["credits"] == pytest.approx(1.5)
        assert "Not A Level" not in json.dumps(report)

    @pytest.fixture
    def _cli(self, monkeypatch):
        rows = [usage_rows._row_from(obj) for obj in _stored_rows()]
        local = datetime.fromtimestamp(rows[0].ts)
        ManualClock(start=local.timestamp()).install(
            monkeypatch, cli_usage_mod, time=False, datetime=True
        )
        monkeypatch.setattr(
            usage_rows, "load_rows", lambda list_shards=None: usage_rows._Scan(rows, 0)
        )

        def run(capsys, *argv: str) -> str:
            root = argparse.ArgumentParser(prog="kirocrew")
            cli_parser_gateway.register_usage_parser(root.add_subparsers(dest="command"))
            cli_commands._usage_report(root.parse_args(["usage", *argv]))
            return capsys.readouterr().out

        return run

    def test_usage_by_effort_prints_the_table_and_the_same_rows_as_json(self, _cli, capsys):
        table = _cli(capsys, "--days", "1", "--by", "effort").splitlines()
        assert table[0].endswith("(1 day, by effort)")
        assert table[1].split() == ["Effort", "Credits", "Turns"]
        assert [line.split() for line in table[2:]] == [
            ["high", "3.00", "1"],
            ["ultra", "2.00", "1"],
            ["(unattributed)", "1.50", "2"],
            ["TOTAL", "6.50", "4"],
        ]
        report = json.loads(_cli(capsys, "--days", "1", "--by", "effort", "--json"))
        keys = [(r["key"], r["turns"]) for r in report["rows"]]
        assert keys == [("high", 1), ("ultra", 1), (usage_rows.UNATTRIBUTED_KEY, 2)]

    def test_usage_by_model_on_the_same_rows_is_unchanged(self, _cli, capsys):
        report = json.loads(_cli(capsys, "--days", "1", "--by", "model", "--json"))
        assert [(r["key"], r["turns"]) for r in report["rows"]] == [("model-b", 4)]
