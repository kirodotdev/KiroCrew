"""A sub-agent served a different model than its pin names both to the parent.
The rule is the card's ``isModelDowngrade``: no pin, ``auto``, or an alias of the
pin adds nothing, and a routing-prefix or version-tail difference is inconclusive."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from idle_tab_drain_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _idle_tab_drains_head_as_turn,
)
from test_subagent_no_tool_calls_note import TestCompletionEventNote as _CompletionHarness

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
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


class TestTheComparisonIsWithThePickedModel:
    """A run is compared with the id its pick resolved to on its backend, not the alias."""

    @staticmethod
    def _run(backend: str, requested: str, picked: str, served: str) -> SubagentInfo:
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = backend
        info.requested_model = requested
        info.picked_model = picked
        info.resolved_model = served
        return info

    @pytest.mark.parametrize(
        ("backend", "requested", "picked", "served"),
        [
            (
                ACP_BACKEND_CLAUDE,
                "opus",
                "global.anthropic.claude-opus-5-6[1m]",
                "global.anthropic.claude-opus-5-6[1m]",
            ),
            # No picked id (an older run) on Claude: the note is missed, not false.
            (ACP_BACKEND_CLAUDE, "opus", "", "claude-opus-4-8"),
        ],
    )
    def test_a_run_on_the_id_it_picked_has_no_note(self, backend, requested, picked, served):
        assert self._run(backend, requested, picked, served).served_model_downgrade == ""

    @pytest.mark.parametrize(
        ("backend", "requested", "picked", "served"),
        [
            (ACP_BACKEND_KIRO, "opus", "claude-opus-4.8", "claude-opus-4.7"),
            # No picked id on Kiro: the registry rule decides, as it does on main.
            (ACP_BACKEND_KIRO, "opus", "", "claude-opus-4.7"),
            # A refused pin served the default: the request is compared, not hidden.
            (ACP_BACKEND_CLAUDE, "deepseek-3.2", "", "claude-opus-5-5[1m]"),
            (
                ACP_BACKEND_CLAUDE,
                "opus",
                "global.anthropic.claude-opus-5-5[1m]",
                "global.anthropic.claude-opus-4-8[1m]",
            ),
            (
                ACP_BACKEND_CLAUDE,
                "sonnet",
                "global.anthropic.claude-sonnet-4-6[1m]",
                "claude-haiku-4.5",
            ),
            (
                ACP_BACKEND_CLAUDE,
                "opus",
                "global.anthropic.claude-opus-5-5[1m]",
                "global.anthropic.claude-sonnet-5-5[1m]",
            ),
        ],
    )
    def test_a_run_served_another_model_than_it_picked_has_the_note(
        self, backend, requested, picked, served
    ):
        expected = f"model {served} (asked for {requested})"
        assert self._run(backend, requested, picked, served).served_model_downgrade == expected


class TestAChangeOfFamilyIsNeverHidden:
    """An unknown pick hides only the version, never a change of family."""

    @staticmethod
    def _run(backend: str, requested: str, picked: str, served: str) -> SubagentInfo:
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = backend
        info.requested_model = requested
        info.picked_model = picked
        info.resolved_model = served
        return info

    @pytest.mark.parametrize(
        ("backend", "requested", "picked", "served", "downgraded"),
        [
            # Claude, bare opus ask, pick unknown or bare: any Opus served stays quiet.
            (ACP_BACKEND_CLAUDE, "opus", "", "claude-opus-4-8", False),
            (ACP_BACKEND_CLAUDE, "opus", "", "claude-opus-5-5[1m]", False),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "claude-opus-5-6", False),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "claude-opus-4-20250514", False),
            (ACP_BACKEND_CLAUDE, "opus", "", "global.anthropic.claude-opus-5-5[1m]", False),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "opus", False),
            # ...but a Sonnet or Haiku id, or a bare sonnet/haiku, is a change of family.
            (ACP_BACKEND_CLAUDE, "opus", "", "claude-sonnet-5-5[1m]", True),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "claude-haiku-4.5", True),
            (ACP_BACKEND_CLAUDE, "opus", "", "sonnet", True),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "haiku", True),
            # A bare sonnet ask served by Haiku — the Sonnet registry row lists
            # claude-haiku-4.5 as an alias, so the family is read off the served
            # id, never off the row's alias list.
            (ACP_BACKEND_CLAUDE, "sonnet", "", "claude-haiku-4.5", True),
            (ACP_BACKEND_CLAUDE, "sonnet", "sonnet", "claude-haiku-4.5", True),
            # An opaque served id names no family: only the version is unknown.
            (ACP_BACKEND_CLAUDE, "opus", "", "totally-unknown-model-9000", False),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "acme.vendor-thing-7", False),
            # A served model the registry knows that is not a Claude one is a family change.
            (ACP_BACKEND_CLAUDE, "opus", "", "fable-5", True),
            (ACP_BACKEND_CLAUDE, "opus", "opus", "amazon-ergo-1.0", True),
            # A pick naming a version is compared as picked.
            (ACP_BACKEND_CLAUDE, "opus", "5.5", "claude-opus-5-5", False),
            (ACP_BACKEND_CLAUDE, "opus", "5.5", "claude-opus-4-8", True),
            (ACP_BACKEND_CLAUDE, "opus", "5.5", "claude-sonnet-5-5", True),
            (ACP_BACKEND_CLAUDE, "opus", "5.6", "claude-opus-5-6", False),
            # Kiro keeps the registry's own verdict, as on main.
            (ACP_BACKEND_KIRO, "opus", "", "claude-opus-4.8", False),
            (ACP_BACKEND_KIRO, "opus", "", "claude-opus-4.7", True),
            (ACP_BACKEND_KIRO, "opus", "", "claude-sonnet-4.6", True),
            # A versioned pin is compared as asked, whatever the pick.
            (ACP_BACKEND_CLAUDE, "claude-opus-4.8", "opus", "claude-opus-5.5", True),
            (ACP_BACKEND_KIRO, "claude-opus-4.8", "claude-opus-5-6", "claude-opus-4-8", True),
            # No harness recorded: as on main.
            ("", "opus", "", "claude-sonnet-5-5[1m]", True),
            ("", "opus", "", "opus", False),
        ],
    )
    def test_a_change_of_family_is_never_hidden_by_an_unknown_pick(
        self, backend, requested, picked, served, downgraded
    ):
        expected = f"model {served} (asked for {requested})" if downgraded else ""
        assert self._run(backend, requested, picked, served).served_model_downgrade == expected

    @pytest.mark.parametrize(
        ("requested", "served", "downgraded"),
        [
            # Real Claude ids of every shape: dated 3.x, an anthropic/ prefix,
            # an au.anthropic. routing prefix, bare and [1m]-suffixed 5.x.
            ("opus", "claude-3-opus-20240229", False),
            ("sonnet", "claude-3-5-haiku-20241022", True),
            ("opus", "claude-3-7-sonnet-20250219", True),
            ("sonnet", "anthropic/claude-haiku-4.5", True),
            ("opus", "au.anthropic.claude-sonnet-5-5", True),
            ("opus", "claude-opus-5-5", False),
            ("opus", "global.anthropic.claude-opus-5-6[1m]", False),
            # An opaque id naming no registry row is never a family change,
            # whatever the pin: the family is read only off a real Claude id
            # shape, never off a family token glued into someone else's id.
            ("opus", "acme-opus-x", False),
            ("sonnet", "acme-opus-x", False),
            ("opus", "my-haiku-proxy", False),
            ("sonnet", "my-haiku-proxy", False),
            # A registry id that is not a Claude one stays a family change.
            ("opus", "amazon-ergo-1.0", True),
            # One routing prefix + vendor, then optional `claude-` and version:
            # anything else before the family token leaves the id opaque (A8).
            ("opus", "my-proxy/opus", False),
            ("opus", "acme.opus", False),
            ("opus", "vendor/sonnet-4", False),
            ("opus", "us-east.claude-opus-4", False),
            ("opus", "foo.bar.claude-opus-4", False),
            ("opus", "x/opus", False),
            ("opus", "1.opus", False),
            ("opus", "claude-1-2-3-opus", False),
            ("opus", "openrouter/anthropic/claude-sonnet-4.5", False),
            ("opus", "anthropic/claude-sonnet-4.5", True),
            ("opus", "global.anthropic.claude-haiku-4-5", True),
            ("opus", "bedrock/claude-3-5-haiku-20241022", True),
        ],
    )
    def test_the_family_comes_only_from_a_claude_id_shape(self, requested, served, downgraded):
        expected = f"model {served} (asked for {requested})" if downgraded else ""
        assert self._run(ACP_BACKEND_CLAUDE, requested, "", served).served_model_downgrade == (
            expected
        )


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


class TestAPickOnlyStandsForABareAlias:
    """``picked`` replaces the request only when the request is itself a bare opus/sonnet."""

    def test_a_versioned_pin_compared_with_the_bare_pick_is_a_downgrade(self):
        assert is_model_downgrade("claude-opus-4.8", "claude-opus-5.5", "opus") is True

    def test_a_versioned_pin_on_claude_served_another_version_has_the_note(self):
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = ACP_BACKEND_CLAUDE
        info.requested_model = "claude-opus-4.8"
        info.picked_model = "opus"
        info.resolved_model = "claude-opus-5.5"
        assert info.served_model_downgrade == "model claude-opus-5.5 (asked for claude-opus-4.8)"

    def test_a_versioned_pin_with_no_pick_on_claude_has_the_note(self):
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = ACP_BACKEND_CLAUDE
        info.requested_model = "claude-opus-4.8"
        info.picked_model = ""
        info.resolved_model = "claude-opus-5.5"
        assert info.served_model_downgrade == "model claude-opus-5.5 (asked for claude-opus-4.8)"

    def test_a_bare_opus_with_no_backend_served_an_unregistered_version_stays_amber(self):
        assert is_model_downgrade("opus", "claude-opus-5-6", "") is True

    @pytest.mark.parametrize(
        ("served", "expected"),
        [
            ("claude-opus-5.6", "model claude-opus-5.6 (asked for claude-opus-5-5)"),
            ("claude-opus-5-5", ""),
        ],
    )
    def test_a_versioned_pin_with_no_pick_on_claude_is_compared_with_the_served_model(
        self, served, expected
    ):
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = ACP_BACKEND_CLAUDE
        info.requested_model = "claude-opus-5-5"
        info.resolved_model = served
        assert info.served_model_downgrade == expected


class TestAWindowSuffixedFamilyPickIsVersionless:
    """``opus[1m]`` as a pin or a pick is still a family without a version, like the
    bare alias: served by any version of its own family it gets no note."""

    @staticmethod
    def _run(requested: str, picked: str, served: str) -> SubagentInfo:
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = ACP_BACKEND_CLAUDE
        info.requested_model = requested
        info.picked_model = picked
        info.resolved_model = served
        return info

    @pytest.mark.parametrize(
        ("requested", "picked", "served"),
        [
            ("opus[1m]", "opus[1m]", "claude-opus-5-5[1m]"),
            ("opus[1m]", "opus[1m]", "global.anthropic.claude-opus-5-6[1m]"),
            ("sonnet[1m]", "sonnet[1m]", "claude-sonnet-5-5[1m]"),
        ],
        ids=["opus-served-its-own", "opus-served-newer", "sonnet-served-its-own"],
    )
    def test_a_window_suffixed_family_pick_served_its_own_family_has_no_note(
        self, requested, picked, served
    ):
        assert self._run(requested, picked, served).served_model_downgrade == ""

    @pytest.mark.parametrize(
        ("requested", "picked", "served"),
        [("opus[1m]", "opus[1m]", "claude-haiku-4.5")],
    )
    def test_a_window_suffixed_family_pick_served_another_family_still_has_the_note(
        self, requested, picked, served
    ):
        expected = f"model {served} (asked for {requested})"
        assert self._run(requested, picked, served).served_model_downgrade == expected


_WINDOW_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "window_downgrade_cases.json").read_text(encoding="utf-8")
)["cases"]

_WINDOW_SUFFIX_RE = re.compile(r"\[\w+\]\s*$")


class TestAnExplicitWindowPromiseIsCheckedAgainstTheRegistryRow:
    """A pin or pick carrying a window suffix (``[1m]``) promises that window: a
    served model whose registry-row window is known and smaller is a downgrade,
    an unknown window decides nothing, and no suffix promises none. The rows are
    the shared table the card's ``isModelDowngrade`` reads too."""

    @pytest.mark.parametrize(
        "case",
        [case for case in _WINDOW_CASES if case["backend"] == "claude"],
        ids=[case["name"] for case in _WINDOW_CASES if case["backend"] == "claude"],
    )
    def test_the_claude_family_branch(self, case):
        info = SubagentInfo(id="a1", task="t")
        info.harness_backend = ACP_BACKEND_CLAUDE
        info.requested_model = case["requested"]
        info.picked_model = case["picked"]
        info.resolved_model = case["served"]
        expected = (
            f"model {case['served']} (asked for {case['requested']})" if case["downgrade"] else ""
        )
        assert info.served_model_downgrade == expected

    @pytest.mark.parametrize(
        "case",
        [case for case in _WINDOW_CASES if case["backend"] == ""],
        ids=[case["name"] for case in _WINDOW_CASES if case["backend"] == ""],
    )
    def test_the_general_path(self, case):
        assert (
            is_model_downgrade(case["requested"], case["served"], case["picked"])
            is case["downgrade"]
        )

    @staticmethod
    def _answer(case: dict) -> bool:
        if case["backend"] == "claude":
            info = SubagentInfo(id="a1", task="t")
            info.harness_backend = ACP_BACKEND_CLAUDE
            info.requested_model = case["requested"]
            info.picked_model = case["picked"]
            info.resolved_model = case["served"]
            return bool(info.served_model_downgrade)
        return is_model_downgrade(case["requested"], case["served"], case["picked"])

    @staticmethod
    def _bare(form: str) -> str:
        stripped = _WINDOW_SUFFIX_RE.sub("", form.strip().lower())
        return stripped if stripped in ("", "opus", "sonnet") else form

    def test_the_suffix_never_removes_a_note_the_bare_form_gives(self):
        """Rule 2 over the table: only a bare pin/pick's suffix is stripped, and it never removes a note."""
        for case in _WINDOW_CASES:
            bare = self._answer(
                {
                    **case,
                    "requested": self._bare(case["requested"]),
                    "picked": self._bare(case["picked"]),
                }
            )
            assert self._answer(case) == bare or self._answer(case) is True, case["name"]

    def test_an_id_asked_picked_and_served_as_itself_never_notes(self):
        """Over the whole table: the same id as pin, pick and served is never a downgrade."""
        for case in _WINDOW_CASES:
            id_ = case["served"]
            assert (
                self._answer(
                    {**case, "requested": id_, "picked": id_, "served": id_, "backend": ""}
                )
                is False
            ), case["name"]
            assert (
                self._answer(
                    {**case, "requested": id_, "picked": id_, "served": id_, "backend": "claude"}
                )
                is False
            ), f"claude {case['name']}"
