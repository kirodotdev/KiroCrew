"""The pinned-memory intro and upkeep reminder: when each line is given, and once."""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import pinned_memory
from kiro_crew import pinned_memory_upkeep as up
from kiro_crew.context_assembly import sections

KEY = "dashboard:chat-upkeep"
TOTAL = pinned_memory.HARD_CHARS


@pytest.fixture(autouse=True)
def _fresh():
    up.reset_for_tests()
    yield
    up.reset_for_tests()


def _turn(pct, key=KEY):
    up.observe(key, pct, 70.0, 10.0)
    return up.take(key)


class TestContextStages:
    @pytest.mark.parametrize(
        "pct, stage", [(None, None), (59.9, None), (60.0, "warn"), (64.9, "warn"), (65.0, "last")]
    )
    def test_the_stage_follows_the_reading(self, pct, stage):
        assert up.stage_for(pct, 70.0, 10.0, turns=0) == stage

    @pytest.mark.parametrize("turns, stage", [(39, None), (40, "warn"), (60, "last")])
    def test_with_no_reading_the_stage_follows_the_turns(self, turns, stage):
        assert up.stage_for(None, 70.0, 10.0, turns=turns) == stage

    def test_each_stage_is_given_once_per_fill(self):
        assert not _turn(50.0)
        assert _turn(61.0)
        assert not _turn(62.0)
        assert _turn(66.0)
        assert not _turn(68.0)

    def test_a_jump_to_the_last_stage_gives_one_line(self):
        assert _turn(66.0)
        assert not _turn(61.0) and not _turn(67.0)

    def test_a_rebuild_with_a_reading_keeps_the_fill(self):
        assert _turn(61.0)
        up.rebuilt(KEY)
        assert not _turn(62.0)
        assert up.summary(KEY)["earlier"] == []

    def test_a_rebuild_without_a_reading_ends_the_fill(self):
        lines = [_turn(None) for _ in range(up.FALLBACK_TURNS["warn"])]
        assert lines[-1]
        up.rebuilt(KEY)
        assert not _turn(None)
        assert len(up.summary(KEY)["earlier"]) == 1

    def test_a_rebuild_tells_the_chat_again(self):
        up.told(KEY)
        assert not up.has_work(KEY)
        up.rebuilt(KEY)
        assert up.has_work(KEY)

    def test_a_reading_back_under_the_warn_point_starts_a_new_fill(self):
        assert _turn(61.0)
        assert not _turn(20.0)
        assert _turn(61.0)

    def test_a_compaction_before_the_warn_point_ends_the_fill(self):
        assert not _turn(40.0)
        up.pin_changed(KEY, pinned=True)
        up.rebuilt(KEY)
        assert not _turn(12.0)
        (earlier,) = up.summary(KEY)["earlier"]
        assert earlier["pinned"] == 1
        assert up.summary(KEY)["current"]["pinned"] == 0

    def test_a_compaction_drops_an_armed_line(self):
        up.observe(KEY, 61.0, 70.0, 10.0)
        up.rebuilt(KEY)
        up.observe(KEY, 20.0, 70.0, 10.0)
        assert not up.take(KEY)

    def test_a_chat_that_cannot_pin_is_never_armed(self):
        assert not _turn(66.0, key="slack:C1:123.4")

    def test_turns_with_no_reading_arm_the_fallback(self):
        lines = [_turn(None) for _ in range(up.FALLBACK_TURNS["last"])]
        assert sum(bool(x) for x in lines) == 2


class TestSizeStages:
    @pytest.mark.parametrize("left_out,stage", [([], "full"), (["fact a"], "over")])
    def test_dropped_size_reminder_is_given_once_after_remeasurement(self, left_out, stage):
        up.measured(KEY, TOTAL, left_out, TOTAL)
        up.drop(KEY)
        assert not up.take(KEY)
        up.measured(KEY, TOTAL, left_out, TOTAL)
        assert up.take(KEY)
        up.drop(KEY)
        up.measured(KEY, TOTAL, left_out, TOTAL)
        assert not up.take(KEY)
        assert [r["stage"] for r in up.summary(KEY)["current"]["reminders"]] == [stage]

    def test_full_is_given_once_until_the_pins_drop_under_the_share(self):
        full = int(up.FULL_SHARE * TOTAL)
        up.measured(KEY, full - 1, [], TOTAL)
        assert not up.take(KEY)
        up.measured(KEY, full, [], TOTAL)
        assert up.take(KEY)
        up.measured(KEY, full + 100, [], TOTAL)
        assert not up.take(KEY)
        up.measured(KEY, full - 500, [], TOTAL)
        up.measured(KEY, full + 10, [], TOTAL)
        assert up.take(KEY)

    def test_over_names_the_pins_left_out_and_wins_over_the_rest(self):
        up.observe(KEY, 66.0, 70.0, 10.0)
        up.measured(KEY, TOTAL + 50, ["directive lesson.old1"], TOTAL)
        line = up.take(KEY)
        assert "directive lesson.old1" in line
        assert not up.take(KEY)

    def test_over_is_given_again_only_when_another_pin_is_left_out(self):
        up.measured(KEY, TOTAL + 50, ["fact a"], TOTAL)
        assert up.take(KEY)
        up.measured(KEY, TOTAL + 60, ["fact a"], TOTAL)
        assert not up.take(KEY)
        up.measured(KEY, TOTAL + 900, ["fact a", "fact b"], TOTAL)
        assert "fact b" in up.take(KEY)

    def test_a_fill_keeps_its_newest_reminders_and_counts_the_rest(self):
        full = int(up.FULL_SHARE * TOTAL)
        extra = 3
        for _ in range(up._REMINDERS_KEPT + extra):
            up.measured(KEY, full - 1, [], TOTAL)
            up.measured(KEY, full, [], TOTAL)
            assert up.take(KEY)
        current = up.summary(KEY)["current"]
        assert len(current["reminders"]) == up._REMINDERS_KEPT
        assert current["omitted"] == extra

    def test_the_summary_counts_reminders_pins_and_size(self):
        assert _turn(61.0)
        up.pin_changed(KEY, pinned=True)
        up.pin_changed(KEY, pinned=False)
        up.measured(KEY, 1234, [], TOTAL)
        up.observe(KEY, 20.0, 70.0, 10.0)
        got = up.summary(KEY)
        assert got["chars"] == 1234
        (earlier,) = got["earlier"]
        assert [r["stage"] for r in earlier["reminders"]] == ["warn"]
        assert (earlier["pinned"], earlier["unpinned"]) == (1, 1)


class TestIntro:
    PROMPT = (
        Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "config" / "prompt.md"
    ).read_text(encoding="utf-8")

    @pytest.mark.parametrize("told", [True, False])
    def test_the_shipped_prompt_carries_the_line_only_when_told(self, told):
        out = sections.resolve_pinned_memory(self.PROMPT, told)
        assert (sections.PINNED_MEMORY_LINE in out) is told
        assert sections.PINNED_MEMORY_TOKEN not in out

    @pytest.mark.parametrize("key", ["slack:C1:123.4", KEY])
    def test_a_chat_that_cannot_pin_is_not_told(self, monkeypatch, key):
        from kiro_crew.context_assembly import agent_spec

        monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)
        monkeypatch.setattr(pinned_memory, "may_pin", lambda k: False)
        out = agent_spec._resolve_prompt_templates(
            sections.PINNED_MEMORY_TOKEN + "\n", key, "4", computer_use=False, browser=False
        )
        assert sections.PINNED_MEMORY_LINE not in out

    @pytest.mark.parametrize("on", [True, False])
    def test_the_agent_prompt_resolver_follows_the_switch(self, monkeypatch, on):
        from kiro_crew.context_assembly import agent_spec

        mode = pinned_memory.MODE_ENFORCE if on else pinned_memory.MODE_OFF
        monkeypatch.setattr(pinned_memory, "configured_mode", lambda: mode)
        monkeypatch.setattr(pinned_memory, "may_pin", lambda k: True)
        out = agent_spec._resolve_prompt_templates(
            sections.PINNED_MEMORY_TOKEN + "\n", KEY, "4", computer_use=False, browser=False
        )
        assert (sections.PINNED_MEMORY_LINE in out) is on
        # A chat the prompt told gets no intro on its next turn.
        assert up.has_work(KEY) is not on


class TestTurnParts:
    def _parts(self, monkeypatch, *, on=True, can_pin=True, **kw):
        from kiro_crew.context_assembly import turn

        mode = pinned_memory.MODE_ENFORCE if on else pinned_memory.MODE_OFF
        monkeypatch.setattr(pinned_memory, "configured_mode", lambda: mode)

        monkeypatch.setattr(pinned_memory, "may_pin", lambda key: can_pin)
        args = {"needs_reinjection": False, "blocks_reads": False, "minimal_context": False}
        return turn.pinned_upkeep_parts(session_key=KEY, **{**args, **kw})

    def test_a_running_chat_gets_the_intro_once_when_the_switch_is_on(self, monkeypatch):
        (intro,) = self._parts(monkeypatch)
        assert sections.PINNED_MEMORY_LINE in intro
        assert self._parts(monkeypatch) == []

    def test_nothing_while_off_and_the_armed_line_is_dropped(self, monkeypatch):
        up.told(KEY)
        up.observe(KEY, 61.0, 70.0, 10.0)
        assert self._parts(monkeypatch, on=False) == []
        assert self._parts(monkeypatch) == []

    def test_an_armed_reminder_rides_the_next_turn(self, monkeypatch):
        up.told(KEY)
        up.observe(KEY, 61.0, 70.0, 10.0)
        (line,) = self._parts(monkeypatch)
        assert line.startswith(pinned_memory.PINNED_MEMORY_PREFIX)

    def test_a_stage_crossed_while_off_is_given_once_pinning_is_on(self, monkeypatch):
        up.told(KEY)
        up.observe(KEY, 61.0, 70.0, 10.0)
        up.observe(KEY, 66.0, 70.0, 10.0)
        assert self._parts(monkeypatch, on=False) == []
        up.observe(KEY, 67.0, 70.0, 10.0)
        assert len(self._parts(monkeypatch)) == 1

    def test_a_post_compaction_turn_ends_the_fill(self, monkeypatch):
        up.told(KEY)
        up.observe(KEY, 61.0, 70.0, 10.0)
        assert self._parts(monkeypatch, needs_reinjection=True) == []
        # The compacted turn ends with a low reading, which ends the fill.
        up.observe(KEY, 20.0, 70.0, 10.0)
        up.told(KEY)
        assert self._parts(monkeypatch) == []

    @pytest.mark.parametrize("kw", [{"blocks_reads": True}, {"minimal_context": True}])
    def test_a_turn_that_carries_no_memory_gets_nothing(self, monkeypatch, kw):
        assert self._parts(monkeypatch, **kw) == []

    def test_a_chat_that_cannot_pin_is_not_read_again(self, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)

        monkeypatch.setattr(pinned_memory, "may_pin", lambda key: calls.append(key) or False)
        from kiro_crew.context_assembly import turn

        for _ in range(3):
            assert (
                turn.pinned_upkeep_parts(
                    session_key=KEY,
                    needs_reinjection=False,
                    blocks_reads=False,
                    minimal_context=False,
                )
                == []
            )
        assert calls == [KEY]


class TestListAnswer:
    def test_the_list_answer_carries_the_counts(self):
        from kiro_crew.mcp_tools import learn

        out = learn._pin_answer(
            "list",
            {
                "ok": True,
                "pins": [],
                "upkeep": {
                    "chars": 24_000,
                    "total": TOTAL,
                    "current": {"reminders": [{"stage": "warn", "context_pct": 61.0}]},
                    "earlier": [{"reminders": [], "pinned": 2, "unpinned": 1}],
                },
            },
        )
        assert "24,000" in out and "80%" in out and "61%" in out and "pinned 2" in out

    def test_the_list_answer_counts_the_reminders_not_kept(self):
        from kiro_crew.mcp_tools import learn

        fill = {"reminders": [{"stage": "full", "context_pct": None}], "omitted": 4}
        assert "reminders full, and 4 earlier;" in learn._upkeep_fill(fill)


@pytest.mark.parametrize("on", [True, False])
def test_a_bot_is_told_about_pins_only_while_on(monkeypatch, tmp_path, on):
    from types import SimpleNamespace

    from kiro_crew import context as ctx
    from kiro_crew import crewmate_prompts, member_mate_tools
    from kiro_crew.context_assembly import member

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    cfg = ctx.KiroCrewConfig()
    cfg.agents["Ada"] = SimpleNamespace(
        description="", triggers="", kiro_agent="", workspace="", member_id=""
    )
    monkeypatch.setattr(ctx.KiroCrewConfig, "load", staticmethod(lambda *a, **k: cfg))
    monkeypatch.setattr(member_mate_tools, "binding_has_mate_tools", lambda *a, **k: True)
    monkeypatch.setattr(member, "binding_has_mate_tools", lambda *a, **k: True, raising=False)
    mode = pinned_memory.MODE_ENFORCE if on else pinned_memory.MODE_OFF
    monkeypatch.setattr(pinned_memory, "configured_mode", lambda: mode)
    piece = crewmate_prompts.text("conductor.pinned_memory_item")
    assert (piece in member.build_member_section("Ada")) is on
