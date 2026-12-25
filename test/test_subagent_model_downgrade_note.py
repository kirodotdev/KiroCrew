"""A sub-agent served a different model than its pin names both to the parent.
The rule is the card's ``isModelDowngrade``: no pin, ``auto``, or an alias of the
pin adds nothing, and a routing-prefix or version-tail difference is inconclusive."""

from __future__ import annotations

from typing import Any

import pytest
from idle_tab_drain_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _idle_tab_drains_head_as_turn,
)
from test_subagent_no_tool_calls_note import TestCompletionEventNote as _CompletionHarness

from kiro_crew.model_registry import is_model_downgrade
from kiro_crew.subagent import SubagentInfo

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_QUALIFIER = "model claude-opus-5-5[1m] (asked for deepseek-3.2)"


class TestTheSameModelRuleMatchesTheCard:
    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            ("auto", "claude-opus-4-8"),
            ("AUTO", "gpt-5.6-sol"),
            ("default", "gpt-5.6-sol"),
            ("", "gpt-5.6-sol"),
            ("claude-opus-4.8", ""),
            ("claude-opus-4.8", "global.anthropic.claude-opus-4-8[1m]"),
            ("Claude-Opus-4.8", "us.anthropic.claude-opus-4-8[1m]"),
            ("claude-opus-5-5", "claude-opus-5-5[1m]"),
            ("claude-opus-4-8", "apac.anthropic.claude-opus-4-8"),
            ("gpt-5.6-sol", "newvendor.gpt-5.6-sol"),
            ("claude-opus-4.8", "us.anthropic.claude-opus-4-8-v1:0"),
            ("us.anthropic.claude-opus-4-8-v1:0", "anthropic.claude-opus-4-8-v1:0"),
            ("claude-opus-5-5", "opus"),
            ("opus", "global.anthropic.claude-opus-5-5[1m]"),
        ],
    )
    def test_the_same_model_is_not_a_downgrade(self, requested, served):
        assert is_model_downgrade(requested, served) is False

    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            ("deepseek-3.2", "claude-opus-5-5[1m]"),
            ("claude-opus-4.8", "claude-opus-4-8"),
            ("claude-sonnet-4.6", "claude-haiku-4.5"),
            ("claude-opus-4", "claude-opus-4-1"),
            ("claude-opus-4.8", "us.anthropic.claude-opus-4-7-v1:0"),
            ("claude-3-5-sonnet-20241022", "claude-3-5-sonnet-20240620"),
            ("claude-opus-5-5", "sonnet"),
            ("claude-opus-4.7", "opus"),
            ("anthropic.claude-x-v1:0", "anthropic.claude-x-v2:0"),
        ],
    )
    def test_a_different_model_is_a_downgrade(self, requested, served):
        assert is_model_downgrade(requested, served) is True

    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            ("opus", "global.anthropic.claude-opus-4-8[1m]"),
            ("opus", "global.anthropic.claude-opus-5-5[1m]"),
            ("opus", "global.anthropic.claude-opus-5-6[1m]"),
            ("opus", "claude-opus-5.6"),
            ("opus", "claude-opus-4-8-20251101"),
            ("sonnet", "global.anthropic.claude-sonnet-5-6[1m]"),
        ],
    )
    def test_a_bare_family_request_is_no_downgrade_on_any_served_version(self, requested, served):
        assert is_model_downgrade(requested, served) is False

    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            ("opus", "global.anthropic.claude-sonnet-5-5[1m]"),
            ("opus", "global.anthropic.claude-haiku-5-5[1m]"),
            # The family is read off the served id itself: the Sonnet row lists
            # claude-haiku-4.5, not a Sonnet.
            ("sonnet", "claude-haiku-4.5"),
        ],
    )
    def test_a_bare_family_request_served_another_family_is_a_downgrade(self, requested, served):
        assert is_model_downgrade(requested, served) is True

    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            ("claude-opus-5-5", "global.anthropic.claude-opus-5-6[1m]"),
            ("claude-opus-5-5", "claude-opus-4-8"),
        ],
    )
    def test_a_versioned_request_served_another_version_is_a_downgrade(self, requested, served):
        assert is_model_downgrade(requested, served) is True

    @pytest.mark.parametrize(
        ("requested", "served"),
        [
            # Only a requested bare opus/sonnet carries the any-version rule; a
            # bare haiku or fable keeps the registry's own verdict (origin/main's
            # answer).
            ("haiku", "claude-haiku-4.5"),
            ("fable", "claude-haiku-4.5"),
        ],
    )
    def test_a_bare_haiku_or_fable_request_gets_no_any_version_rule(self, requested, served):
        assert is_model_downgrade(requested, served) is True


class TestTheRunRecordNamesIt:
    @pytest.mark.parametrize(
        ("requested", "served", "expected"),
        [
            ("deepseek-3.2", "claude-opus-5-5[1m]", _QUALIFIER),
            ("auto", "claude-opus-5-5[1m]", ""),
            ("claude-opus-5-5", "claude-opus-5-5[1m]", ""),
            ("deepseek-3.2", "", ""),
        ],
    )
    def test_the_property(self, requested, served, expected):
        info = SubagentInfo(id="a1", task="t")
        info.requested_model = requested
        info.resolved_model = served
        assert info.served_model_downgrade == expected

    def test_a_per_spawn_pin_counts_when_the_effective_pin_is_unset(self):
        info = SubagentInfo(id="a1", task="t")
        info.model = "deepseek-3.2"
        info.resolved_model = "claude-opus-5-5[1m]"
        assert info.served_model_downgrade == _QUALIFIER


_SECRET = "sk-" + "proj-Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56Qr78St90"


class TestTheParentIsToldInTheCompletion:
    _harness = _CompletionHarness()

    def _info(self, aid: str, *, requested: str, resolved: str, **kw: Any) -> SubagentInfo:
        info = self._harness._info(aid, 2, **kw)
        info.requested_model = requested
        info.resolved_model = resolved
        return info

    @pytest.mark.asyncio
    async def test_a_lone_run_carries_one_line(self):
        info = self._info("a1", requested="deepseek-3.2", resolved="claude-opus-5-5[1m]")
        (event,) = await self._harness._deliver([info])
        assert f"Warning: Agent `a1` ran on {_QUALIFIER}." in event
        assert event.count("asked for") == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("requested", ["auto", "claude-opus-5-5"])
    async def test_a_lone_run_on_its_pin_has_no_line(self, requested):
        info = self._info("a1", requested=requested, resolved="claude-opus-5-5[1m]")
        (event,) = await self._harness._deliver([info])
        assert "asked for" not in event

    @pytest.mark.asyncio
    async def test_a_failed_lone_run_has_no_line(self):
        info = self._info("a1", requested="deepseek-3.2", resolved="claude-opus-5-5[1m]")
        info.error = "boom"
        (event,) = await self._harness._deliver([info])
        assert "asked for" not in event

    @pytest.mark.asyncio
    async def test_a_lone_run_redacts_the_requested_model(self):
        info = self._info("a1", requested=_SECRET, resolved="claude-opus-5-5[1m]")
        (event,) = await self._harness._deliver([info])
        assert "Warning: Agent `a1` ran on model claude-opus-5-5[1m] (asked for " in event
        assert _SECRET not in event

    @pytest.mark.asyncio
    async def test_a_wave_line_redacts_both_models(self):
        wave = {"batch_id": "w", "batch_total": 2}
        (digest,) = await self._harness._deliver(
            [
                self._info("m0", requested=_SECRET, resolved="claude-opus-5-5[1m]", **wave),
                self._info("m1", requested="deepseek-3.2", resolved=_SECRET, **wave),
            ]
        )
        assert digest.count("asked for") == 2
        assert _SECRET not in digest

    @pytest.mark.asyncio
    async def test_a_wave_names_it_once_on_the_downgraded_members_line(self):
        wave = {"batch_id": "w", "batch_total": 3}
        (digest,) = await self._harness._deliver(
            [
                self._info("m0", requested="deepseek-3.2", resolved="claude-opus-5-5[1m]", **wave),
                self._info("m1", requested="auto", resolved="claude-opus-5-5[1m]", **wave),
                self._info(
                    "m2", requested="claude-opus-5-5", resolved="claude-opus-5-5[1m]", **wave
                ),
            ]
        )
        assert digest.count("asked for") == 1
        (line,) = [ln for ln in digest.splitlines() if "`m0`" in ln and "completed" in ln]
        assert f" · {_QUALIFIER} · " in line
        assert "Warning: Agent `m0` ran on" not in digest
        assert digest.count(" · model claude-opus-5-5[1m] · ") == 2

    @pytest.mark.asyncio
    async def test_a_failed_wave_member_still_names_it_on_its_line(self):
        wave = {"batch_id": "w", "batch_total": 2}
        failed = self._info("m0", requested="deepseek-3.2", resolved="claude-opus-5-5[1m]", **wave)
        failed.error = "boom"
        (digest,) = await self._harness._deliver(
            [
                failed,
                self._info("m1", requested="auto", resolved="claude-opus-5-5[1m]", **wave),
            ]
        )
        assert digest.count("asked for") == 1
        (line,) = [ln for ln in digest.splitlines() if "`m0`" in ln and "failed" in ln]
        assert _QUALIFIER in line


class TestTheStatusToolsCarryIt:
    @staticmethod
    async def _status(**fields: Any) -> dict:
        import json
        from unittest.mock import MagicMock

        from kiro_crew.dashboard.messaging_api.run_views import api_spawn_status

        info = SubagentInfo(id="a1", task="t")
        info.done = True
        info.result = "done"
        info.tool_count = 1
        info.requested_model = "deepseek-3.2"
        info.resolved_model = "claude-opus-5-5[1m]"
        for key, value in fields.items():
            setattr(info, key, value)
        state = MagicMock()
        state.subagents.get = MagicMock(return_value=info)
        request = MagicMock()
        request.app = {"state": state}
        request.match_info = {"agent_id": "a1"}
        request.query = {}
        return json.loads((await api_spawn_status(request)).body)

    @pytest.mark.asyncio
    async def test_the_spawn_status_api_reports_it_for_a_completed_run(self):
        data = await self._status()
        assert data["served_model_downgrade"] == _QUALIFIER

    @pytest.mark.asyncio
    async def test_the_spawn_status_api_redacts_the_requested_model(self):
        data = await self._status(requested_model=_SECRET)
        assert data["served_model_downgrade"].startswith("model claude-opus-5-5[1m] (asked for ")
        assert _SECRET not in data["served_model_downgrade"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fields", [{"error": "boom"}, {"done": False}])
    async def test_the_spawn_status_api_omits_it_unless_completed(self, fields):
        data = await self._status(**fields)
        assert "served_model_downgrade" not in data

    def test_the_spawn_sub_agents_record_carries_it(self):
        from test_subagent_no_tool_calls_note import TestSpawnSubAgentsResultNote

        record = TestSpawnSubAgentsResultNote()._collect({"served_model_downgrade": _QUALIFIER})
        assert record["served_model_downgrade"] == f"This agent ran on {_QUALIFIER}."

    @pytest.mark.parametrize("value", ["", None, True])
    def test_the_spawn_sub_agents_record_without_text_has_none(self, value):
        from test_subagent_no_tool_calls_note import TestSpawnSubAgentsResultNote

        record = TestSpawnSubAgentsResultNote()._collect({"served_model_downgrade": value})
        assert "served_model_downgrade" not in record

    def test_spawn_status_puts_it_ahead_of_the_result(self):
        from test_status_tools_carry_completion_warnings import _call

        payload = {"done": True, "result": "LGTM", "served_model_downgrade": _QUALIFIER}
        out = _call("spawn_status", {"agent_id": "a1"}, payload)
        assert f"This agent ran on {_QUALIFIER}." in out
        assert out.index("asked for") < out.index("LGTM")
