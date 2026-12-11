from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import mcp_core, session_directive
from kiro_crew.mcp_tools import control


def test_monitor_watch_does_not_offer_an_unenforced_evidence_scope():
    schema = next(item for item in control.schemas() if item["name"] == "monitor_watch")

    assert "evidence_scope" not in schema["inputSchema"]["properties"]


def test_monitor_stop_says_a_woken_turn_re_arms_with_update_not_a_replacement():
    description = next(i for i in control.schemas() if i["name"] == "monitor_stop")["description"]

    assert "re-arm or revise it with monitor_update" in description
    assert "not monitor_stop then monitor_start or monitor_watch" in description
    assert "once that turn stops the loop that woke it" in description
    assert "the turn may not start a replacement" in description


def test_monitor_watch_is_stateless_and_canonical(gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = mcp_core._call_tool(
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://www.github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        )

    args = session_directive.decode(result, "monitor_watch")
    assert args is not None
    assert args["target"] == "https://github.com/acme/widgets/pull/7"
    assert "session_key" not in json.dumps(args)
    assert "loop_id" not in json.dumps(args)
    # BOTH halves of the delivery contract: the marker above, and the
    # out-of-band record parked for a consumer that never sees the marker —
    # carrying the same canonicalized payload the marker carries.
    # The CALL is reported (tool + raw args); the gateway derives the record.
    assert len(gateway_posts) == 1
    assert gateway_posts[0][0] == "/api/session-directive"
    assert gateway_posts[0][1]["tool"] == "monitor_watch"
    assert gateway_posts[0][1]["raw_args"]["target"] == "https://www.github.com/acme/widgets/pull/7"


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("gitlab_merge_request", "https://gitlab.com/acme/widgets/-/merge_requests/8"),
        (
            "azure_devops_pull_request",
            "https://dev.azure.com/acme/project/_git/widgets/pullrequest/9",
        ),
        ("bitbucket_pull_request", "https://bitbucket.org/acme/widgets/pull-requests/10"),
    ],
)
def test_monitor_watch_emits_each_supported_provider_kind(kind, target, gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = control.monitor_watch(
            "monitor_watch",
            {"kind": kind, "target": target, "objective": "review_ready"},
        )

    args = session_directive.decode(result, "monitor_watch")
    assert args is not None
    assert args["kind"] == kind
    assert args["target"] == target


def test_monitor_watch_rejects_kind_target_mismatch_before_emitting_directive(gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = control.monitor_watch(
            "monitor_watch",
            {
                "kind": "bitbucket_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        )

    assert result.startswith("Error:")
    assert session_directive.decode(result, "monitor_watch") is None
    assert gateway_posts == []


def test_monitor_watch_rejects_native_subagent_binding(gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="subagent:child"):
        result = control.monitor_watch(
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        )
    assert session_directive.decode(result, "monitor_watch") is None
    assert "only works" in result
    # A refusal must not publish: no marker, no parked record.
    assert gateway_posts == []


def test_monitor_watch_rejects_webex_while_legacy_stop_and_start_work(gateway_posts):
    """A Webex session hosts a legacy timer loop but no structured monitor.

    So the structured arm (``monitor_watch``) is refused, while the legacy arm
    (``monitor_start``) and the now-general stop (``monitor_stop``) both emit
    their directive. ``monitor_stop`` binding through the general key is what
    lets a Webex session stop the loop it is allowed to arm.
    """
    audit = MagicMock()
    with (
        patch(
            "kiro_crew.mcp_core._resolve_session_key_strict",
            return_value="webex:kirocrew:direct:operator@example.com",
        ),
        patch("kiro_crew.mcp_core.sel", return_value=audit),
    ):
        structured = control.monitor_watch(
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        )
        legacy = mcp_core._call_tool(
            "monitor_start",
            {
                "message": "Check the pull request and stop when ready.",
                "interval_secs": 300,
                "max_cycles": 24,
                "max_runtime_secs": 14_400,
            },
        )
        stop = mcp_core._call_tool("monitor_stop", {"reason": "done"})

    assert structured.startswith("Error:")
    assert session_directive.decode(structured, "monitor_watch") is None
    legacy_args = session_directive.decode(legacy, "monitor_start")
    assert legacy_args is not None
    assert legacy_args["max_cycles"] == 24
    assert legacy_args["max_runtime_secs"] == 14_400
    # The stop emits a directive on Webex: the owning session applies it to
    # whatever shape its loop holds.
    assert not stop.startswith("Error:")
    stop_args = session_directive.decode(stop, "monitor_stop")
    assert stop_args == {"reason": "done"}
    # The refused structured arm parks nothing; the legacy arm and the stop both
    # publish.
    assert [(p, b["tool"]) for p, b in gateway_posts] == [
        ("/api/session-directive", "monitor_start"),
        ("/api/session-directive", "monitor_stop"),
    ]


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        (
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        ),
        ("monitor_inspect", {}),
        ("monitor_update", {"wake_instructions": "Check CI."}),
        ("monitor_stop", {"reason": "done"}),
    ],
)
def test_structured_monitor_session_refusals_are_failed_and_audited(tool_name, args):
    audit = MagicMock()
    with (
        patch("kiro_crew.mcp_core._resolve_session_key", return_value="subagent:child"),
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="subagent:child"),
        patch("kiro_crew.mcp_core.sel", return_value=audit),
        patch("kiro_crew.mcp_shared.sel", return_value=audit),
    ):
        result = mcp_core._call_tool(tool_name, args)

    assert result.startswith("Error:")
    outcomes = [call.kwargs.get("outcome") for call in audit.log_tool_invocation.call_args_list]
    assert "denied" in outcomes
    assert "failed" in outcomes
    assert "completed" not in outcomes


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        (
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        ),
        ("monitor_update", {"wake_instructions": "Check CI."}),
        ("monitor_stop", {"reason": "done"}),
    ],
)
def test_structured_monitor_mutations_require_strict_session_identity(tool_name, args):
    audit = MagicMock()
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
        patch("kiro_crew.mcp_core.sel", return_value=audit),
    ):
        result = getattr(control, tool_name)(tool_name, args)

    assert result.startswith("Error:")
    assert session_directive.decode(result, tool_name) is None
    audit.log_tool_invocation.assert_called_once()
    assert audit.log_tool_invocation.call_args.kwargs["outcome"] == "denied"


def test_structured_update_and_stop_reject_native_subagent_binding(gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="subagent:child"):
        update = control.monitor_update(
            "monitor_update",
            {"wake_instructions": "Check CI."},
        )
        stop = control.monitor_stop("monitor_stop", {"reason": "done"})

    assert session_directive.decode(update, "monitor_update") is None
    assert session_directive.decode(stop, "monitor_stop") is None
    assert "only works" in update
    assert "only works" in stop
    # A refusal must not publish: no marker, no parked record.
    assert gateway_posts == []


def test_monitor_inspect_passes_strict_identity_without_fallback():
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="slack:123"),
        patch(
            "kiro_crew.mcp_core._get",
            return_value={
                "enabled": True,
                "active": True,
                "monitor": {
                    "kind": "github_pull_request",
                    "created_ts": 123.0,
                    "wake_count": 3,
                    "token_usage_known": False,
                    "wake_instructions": "Check CI on the new head.",
                    "wake_on_terminal": True,
                    "last_wake_reason_code": "checks_failed",
                    "user_stop_reason": "operator stopped",
                    "last_observation_status": "pending",
                    "last_observation_reason_code": "checks_pending",
                    "last_observation_summary": "Two checks are pending.",
                    "last_observation": {
                        "head_revision": "abc123",
                        "checks": {"passed": [f"check-{index}" for index in range(20)]},
                    },
                },
            },
        ) as get,
    ):
        result = control.monitor_inspect("monitor_inspect", {})

    get.assert_called_once_with("/api/autonudge/session-monitor", session_key="slack:123")
    payload = json.loads(result)
    assert payload["monitor"]["kind"] == "github_pull_request"
    assert payload["monitor"]["created_ts"] == 123.0
    assert payload["monitor"]["wake_count"] == 3
    assert payload["monitor"]["last_wake_reason_code"] == "checks_failed"
    assert payload["monitor"]["user_stop_reason"] == "operator stopped"
    assert payload["monitor"]["token_usage_known"] is False
    assert payload["monitor"]["last_observation_status"] == "pending"
    assert payload["monitor"]["last_observation_reason_code"] == "checks_pending"
    assert "last_observation_summary" not in payload["monitor"]
    assert payload["monitor"]["observation"]["checks"]["passed_count"] == 20
    # What monitor_update can change is read back, so an update can be confirmed.
    assert payload["monitor"]["wake_instructions"] == "Check CI on the new head."
    assert payload["monitor"]["wake_on_terminal"] is True
    assert "check-0" not in result


def test_the_compact_inspection_counts_displaced_rows_off_the_sentinel_and_says_it_cut():
    """A compact reader never sees the list, so the cut has to reach it as a field.

    The bucket spends its last slot on a sentinel, so a bare length reports one row
    that is not a check and reads as an exact total at exactly the bound -- which is
    where a cut is likeliest. The live buckets need no such field: they are listed, so
    their own sentinel travels with them.
    """
    identities = [f"check-{index}" for index in range(99)]
    record = {
        "enabled": True,
        "active": True,
        "monitor": {
            "kind": "github_pull_request",
            "last_observation": {
                "head_revision": "abc123",
                "checks": {
                    "passed": ["CI / test"],
                    "superseded": [*identities, "superseded:incomplete"],
                },
            },
        },
    }

    checks = control._compact_monitor_inspection(record)["monitor"]["observation"]["checks"]

    assert checks["superseded_count"] == 99
    assert checks["superseded_incomplete"] is True


def test_the_compact_inspection_does_not_claim_a_cut_on_a_bucket_at_the_bound():
    """The field is spent only when an identity was actually dropped."""
    record = {
        "enabled": True,
        "active": True,
        "monitor": {
            "kind": "github_pull_request",
            "last_observation": {
                "head_revision": "abc123",
                "checks": {"superseded": [f"check-{index}" for index in range(100)]},
            },
        },
    }

    checks = control._compact_monitor_inspection(record)["monitor"]["observation"]["checks"]

    assert checks["superseded_count"] == 100
    assert "superseded_incomplete" not in checks


def test_monitor_inspect_never_uses_ancestor_fallback_without_strict_identity():
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value=""),
        patch("kiro_crew.mcp_core._get") as get,
    ):
        result = control.monitor_inspect("monitor_inspect", {})
    get.assert_not_called()
    assert "unavailable" in result.lower()


def test_monitor_inspect_reports_internal_read_failure_as_error():
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="slack:123"),
        patch("kiro_crew.mcp_core._get", return_value={"error": "gateway unavailable"}),
    ):
        result = control.monitor_inspect("monitor_inspect", {})

    assert result == "Error: Monitor inspection failed: gateway unavailable"


def test_monitor_inspect_surfaces_armed_autonudge_loop():
    """monitor_inspect must let a caller see an armed auto-nudge loop.

    The gateway reports ``monitor: None`` (no structured monitor) together with
    a truthful ``autonudge_loop`` reading; the compact projection must pass that
    reading through so the caller can tell armed-auto-nudge from nothing armed.
    """
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1-1"),
        patch(
            "kiro_crew.mcp_core._get",
            return_value={
                "enabled": True,
                "monitor": None,
                "autonudge_loop": {
                    "id": "lp-9",
                    "active": True,
                    "idle_secs": 300,
                    "cycle_count": 4,
                    "last_fire_ts": 123.0,
                },
            },
        ),
    ):
        result = control.monitor_inspect("monitor_inspect", {})

    payload = json.loads(result)
    assert payload["monitor"] is None
    assert payload["autonudge_loop"] == {
        "id": "lp-9",
        "active": True,
        "idle_secs": 300,
        "cycle_count": 4,
        "last_fire_ts": 123.0,
    }


def test_monitor_inspect_reports_no_loop_distinctly_from_armed():
    """The no-loop reading carries ``autonudge_loop: None``, distinct from armed."""
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1-1"),
        patch(
            "kiro_crew.mcp_core._get",
            return_value={"enabled": True, "monitor": None, "autonudge_loop": None},
        ),
    ):
        result = control.monitor_inspect("monitor_inspect", {})

    payload = json.loads(result)
    assert payload["monitor"] is None
    assert payload["autonudge_loop"] is None


def test_monitor_inspect_admits_a_webex_session():
    """The widened gate lets a Webex session inspect its legacy loop.

    Webex hosts a legacy timer loop but no structured monitor, so the old
    structured-only gate refused it outright. The general binding admits it and
    the endpoint returns the legacy reading.
    """
    getter = MagicMock(
        return_value={
            "enabled": True,
            "monitor": None,
            "autonudge_loop": {"id": "lp-3", "active": True, "idle_secs": 300},
        }
    )
    with (
        patch(
            "kiro_crew.mcp_core._resolve_session_key_strict",
            return_value="webex:kirocrew:direct:operator@example.com",
        ),
        patch("kiro_crew.mcp_core._get", getter),
    ):
        result = control.monitor_inspect("monitor_inspect", {})

    assert not result.startswith("Error:")
    payload = json.loads(result)
    assert payload["autonudge_loop"] == {"id": "lp-3", "active": True, "idle_secs": 300}
    getter.assert_called_once()


@pytest.mark.parametrize(
    ("tool_name", "args"),
    [
        ("monitor_start", {"message": "Check the pull request and stop when ready."}),
        (
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
            },
        ),
    ],
)
@pytest.mark.parametrize(("ceiling", "expected"), [(3600, 3600), (2_592_000, 14_400)])
def test_omitted_runtime_budget_defaults_within_the_operator_ceiling(
    tool_name, args, ceiling, expected, gateway_posts, monkeypatch
):
    """A caller that sends no budget gets a default within the ceiling, so a
    ceiling below the default never refuses a value nobody sent. monitor_start's
    default IS the ceiling (rfc-permanent-patrol.md)."""
    monkeypatch.setattr(control, "runtime_ceiling_secs", lambda: ceiling)
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = getattr(control, tool_name)(tool_name, dict(args))

    emitted = session_directive.decode(result, tool_name)
    assert emitted is not None, result
    assert emitted["max_runtime_secs"] == (ceiling if tool_name == "monitor_start" else expected)


@pytest.mark.parametrize("tool_name", ["monitor_start", "monitor_watch"])
def test_supplied_runtime_budget_is_passed_through_unclamped(tool_name, gateway_posts, monkeypatch):
    """Only the omitted default is capped; a caller's own value reaches
    validation as sent, so an over-ceiling request is refused rather than
    silently shortened."""
    monkeypatch.setattr(control, "runtime_ceiling_secs", lambda: 3600)
    args = (
        {"message": "Check the pull request and stop when ready."}
        if tool_name == "monitor_start"
        else {
            "kind": "github_pull_request",
            "target": "https://github.com/acme/widgets/pull/7",
            "objective": "review_ready",
        }
    )
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = getattr(control, tool_name)(tool_name, {**args, "max_runtime_secs": 7200})

    emitted = session_directive.decode(result, tool_name)
    assert emitted is not None, result
    assert emitted["max_runtime_secs"] == 7200


def test_monitor_start_descriptor_advertises_the_capped_default(monkeypatch):
    monkeypatch.setattr(control, "runtime_ceiling_secs", lambda: 3600)
    schema = next(item for item in control.schemas() if item["name"] == "monitor_start")
    description = schema["inputSchema"]["properties"]["max_runtime_secs"]["description"]
    assert "(default and configured max 3600)" in description


@pytest.mark.parametrize("tool_name", ["monitor_start", "monitor_watch", "monitor_update"])
def test_monitor_tools_publish_an_integer_runtime_budget(tool_name):
    """The published schema says integer, like every sibling budget; a JSON
    body's whole-number float is still normalised by the validator, pinned by
    ``test_monitor_tools_normalize_integral_float_runtime``."""
    schema = next(item for item in control.schemas() if item["name"] == tool_name)
    assert schema["inputSchema"]["properties"]["max_runtime_secs"]["type"] == "integer"


@pytest.mark.parametrize(
    ("tool_name", "args", "expected"),
    [
        (
            "monitor_start",
            {"message": "Check until ready.", "max_runtime_secs": 3600.0},
            {"max_runtime_secs": 3600},
        ),
        (
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
                "max_runtime_secs": 3600.0,
            },
            {"max_runtime_secs": 3600},
        ),
        (
            "monitor_update",
            {"max_runtime_secs": 3600.0},
            {"patch": {"max_runtime_secs": 3600}},
        ),
    ],
)
def test_monitor_tools_normalize_integral_float_runtime(tool_name, args, expected, gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = mcp_core._call_tool(tool_name, args)

    payload = session_directive.decode(result, tool_name)
    assert payload is not None
    for key, value in expected.items():
        assert payload[key] == value


@pytest.mark.parametrize("tool_name", ["monitor_start", "monitor_watch", "monitor_update"])
@pytest.mark.parametrize("runtime", [3600.5, True])
def test_monitor_tools_reject_non_integral_or_boolean_runtime(tool_name, runtime, gateway_posts):
    args = {"max_runtime_secs": runtime}
    if tool_name == "monitor_start":
        args["message"] = "Check until ready."
    elif tool_name == "monitor_watch":
        args.update(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
        )

    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = mcp_core._call_tool(tool_name, args)

    assert result.startswith("Error:")
    assert session_directive.decode(result, tool_name) is None
    assert gateway_posts == []


def test_autonudge_stop_with_a_null_reason_still_stops(gateway_posts):
    """A model filling the optional ``reason`` as null must still stop the loop."""
    with (
        patch(
            "kiro_crew.mcp_core._resolve_session_key_strict",
            return_value="webex:kirocrew:direct:operator@example.com",
        ),
        patch("kiro_crew.mcp_core.sel", return_value=MagicMock()),
    ):
        try:
            stop = mcp_core._call_tool("autonudge_stop", {"reason": None})
        except Exception as exc:  # noqa: BLE001 - a raise loses the stop directive
            stop = f"raised {exc!r}"

    assert session_directive.decode(stop, "autonudge_stop") == {"reason": ""}, stop
    assert [(p, b["tool"]) for p, b in gateway_posts] == [
        ("/api/session-directive", "autonudge_stop")
    ]


_PR_A = "https://github.com/acme/widgets/pull/7"
_PR_B = "https://github.com/acme/widgets/pull/8"


def test_monitor_watch_carries_also_wake_on_normalized_and_collapsed(gateway_posts):
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch("kiro_crew.mcp_core._get", return_value={"active": False, "monitor": None}),
    ):
        result = control.monitor_watch(
            "monitor_watch",
            {
                "kind": "github_pull_request",
                "target": _PR_A,
                "objective": "review_ready",
                "also_wake_on": ["https://www.github.com/acme/widgets/pull/8", _PR_A, _PR_B],
            },
        )

    args = session_directive.decode(result, "monitor_watch")
    assert args is not None
    assert args["also_wake_on"] == [_PR_B]


def test_monitor_watch_refuses_also_wake_on_for_another_kind(gateway_posts):
    with patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"):
        result = control.monitor_watch(
            "monitor_watch",
            {
                "kind": "gitlab_merge_request",
                "target": "https://gitlab.com/acme/widgets/-/merge_requests/8",
                "objective": "review_ready",
                "also_wake_on": ["https://gitlab.com/acme/widgets/-/merge_requests/9"],
            },
        )

    assert result.startswith("Error: also_wake_on is available only on a github_pull_request")
    assert session_directive.decode(result, "monitor_watch") is None
    assert gateway_posts == []


@pytest.mark.parametrize("tool_name", ["monitor_watch", "monitor_update"])
def test_a_fourth_also_wake_on_entry_is_refused_by_the_schema(tool_name):
    from kiro_crew.validation import (
        MONITOR_UPDATE_SCHEMA,
        MONITOR_WATCH_SCHEMA,
        ValidationError,
        validate_tool_args,
    )

    schema = MONITOR_WATCH_SCHEMA if tool_name == "monitor_watch" else MONITOR_UPDATE_SCHEMA
    args = {"also_wake_on": [f"https://github.com/acme/widgets/pull/{n}" for n in range(8, 12)]}
    if tool_name == "monitor_watch":
        args.update(kind="github_pull_request", target=_PR_A, objective="review_ready")
    with pytest.raises(ValidationError, match="also_wake_on"):
        validate_tool_args(args, schema)
    args["also_wake_on"] = args["also_wake_on"][:3]
    assert validate_tool_args(args, schema)["also_wake_on"] == args["also_wake_on"]


def test_monitor_update_emits_also_wake_on_as_a_replacement(gateway_posts):
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch(
            "kiro_crew.mcp_core._get",
            return_value={"active": True, "monitor": {"kind": "github_pull_request"}},
        ),
    ):
        update = control.monitor_update("monitor_update", {"also_wake_on": [_PR_B, _PR_B]})
        cleared = control.monitor_update("monitor_update", {"also_wake_on": []})

    assert session_directive.decode(update, "monitor_update") == {
        "patch": {"also_wake_on": [_PR_B]}
    }
    assert session_directive.decode(cleared, "monitor_update") == {"patch": {"also_wake_on": []}}


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        (
            {"active": True, "autonudge_loop": {"active": True}, "monitor": None},
            "plain monitor_start loop",
        ),
        (
            {"active": True, "monitor": {"kind": "gitlab_merge_request"}},
            "only on a github_pull_request watch",
        ),
    ],
)
def test_monitor_update_refuses_also_wake_on_in_band_from_the_session_reading(
    reading, expected, gateway_posts
):
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch("kiro_crew.mcp_core._get", return_value=reading),
    ):
        result = control.monitor_update("monitor_update", {"also_wake_on": [_PR_B]})

    assert result.startswith("monitor_update: NOT applied")
    assert expected in result
    assert session_directive.decode(result, "monitor_update") is None
    assert gateway_posts == []


def test_monitor_inspect_lists_the_extras_and_their_states():
    extras = {
        "also_wake_on": [_PR_B],
        "also_wake_state": {
            _PR_B: {"state": "merged", "at": 300.0, "read_errors": 0, "wake_claimed": True}
        },
        "also_wake_claim": {},
    }
    with (
        patch("kiro_crew.mcp_core._resolve_session_key_strict", return_value="dashboard:chat-1"),
        patch(
            "kiro_crew.mcp_core._get",
            return_value={"active": True, "monitor": {"kind": "github_pull_request", **extras}},
        ),
    ):
        payload = json.loads(control.monitor_inspect("monitor_inspect", {}))

    assert {key: payload["monitor"][key] for key in extras} == extras
