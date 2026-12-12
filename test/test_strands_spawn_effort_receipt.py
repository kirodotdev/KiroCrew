"""A Strands spawn's effort receipt says the level is applied at launch, as it is.

Strands takes its reasoning effort as a launch argument: the provider factory
carries a level the CLI knows (``launch_effort_supported``) whatever model runs,
and ``strands_effort_args`` passes it as ``--effort``. The receipt names that
argument as ``effort_applied`` and reports neither a drop nor a pending outcome.
Every harness outside the launch table keeps its own verdict.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_spawn_reasoning_effort import _hermetic_cfg

from kiro_crew import model_registry
from kiro_crew.acp.harness.strands import strands_configured_model, strands_effort_args
from kiro_crew.agent_sdk.backends import EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND
from kiro_crew.effort import EFFORT_LEVELS

STRANDS_MODEL = strands_configured_model("bedrock", "us.vendor.model-v1:0")


def _outcome(model: str, level: str, backend: str | None) -> dict[str, str]:
    from kiro_crew.subagent import effort_applied_note, effort_drop_reason, effort_pending_note

    return {
        "drop": effort_drop_reason(model, level, "", backend=backend),
        "applied": effort_applied_note(model, level, "", backend=backend),
        "pending": effort_pending_note(model, level, "", backend=backend),
    }


@pytest.mark.parametrize("model", ["", STRANDS_MODEL])
@pytest.mark.parametrize("level", sorted(EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND["strands"]))
def test_a_strands_level_is_reported_as_the_launch_argument(model, level):
    with _hermetic_cfg():
        outcome = _outcome(model, level, "strands")
    argv = strands_effort_args(SimpleNamespace(_launch_effort=level))
    assert argv == ["--effort", level]
    assert outcome == {"drop": "", "applied": f"strands → {' '.join(argv)}", "pending": ""}


@pytest.mark.parametrize(
    "channel_set", ["ACP_BACKENDS_EFFORT_OVERLAY", "ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION"]
)
def test_a_launch_level_is_not_also_pending_when_strands_has_a_wire_channel(
    monkeypatch, channel_set
):
    # The launch verdict wins in all three receipt functions, so an unpinned
    # Strands spawn reports one outcome even if Strands joins a wire channel.
    from kiro_crew import acp_backends

    monkeypatch.setattr(
        acp_backends, channel_set, frozenset(getattr(acp_backends, channel_set)) | {"strands"}
    )
    with _hermetic_cfg():
        outcome = _outcome("", "high", "strands")
    assert outcome == {"drop": "", "applied": "strands → --effort high", "pending": ""}


def test_every_crew_level_is_a_strands_level():
    assert set(EFFORT_LEVELS) <= EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND["strands"]


def test_the_receipt_flag_is_the_only_launch_harness_flag():
    # ``_launch_effort_note`` names Strands' ``--effort``; a second launch-effort
    # harness must name its own flag there before it joins the table.
    assert set(EFFORT_LEVELS_AT_LAUNCH_BY_BACKEND) == {"strands"}


@pytest.mark.parametrize(
    "backend, model, want",
    [
        pytest.param(None, "sonnet-test-model", "applied", id="default-cli-json"),
        pytest.param(None, "deepseek-3.2", "drop", id="default-incapable-model"),
        pytest.param(None, "", "pending", id="default-unpinned"),
        pytest.param("claude", "", "pending", id="claude-config-option"),
        pytest.param("kas", "", "pending", id="kas-config-option"),
        pytest.param("opencode", "", "", id="advertised-option"),
        pytest.param("mimocode", "", "drop", id="no-channel"),
    ],
)
def test_other_harnesses_keep_their_verdict(backend, model, want):
    with _hermetic_cfg():
        outcome = _outcome(model, "high", backend)
    assert [k for k, text in outcome.items() if text] == ([want] if want else [])
    assert "--effort" not in outcome["applied"]
    if backend == "mimocode":
        assert outcome["drop"] == (
            "backend 'mimocode' takes no reasoning-effort level, so it is not applied"
        )
    if want == "applied":
        assert outcome["applied"] == "sonnet-test-model → output_config.effort"


def test_a_config_option_harness_names_its_option():
    with _hermetic_cfg():
        outcome = _outcome("sonnet-test-model", "high", "kas")
    assert outcome == {
        "drop": "",
        "applied": "sonnet-test-model → config option effortLevel",
        "pending": "",
    }


@pytest.fixture
def backends(monkeypatch):
    """Kiro and Strands selectable and installed; no model list advertised."""
    from kiro_crew import acp_backends
    from kiro_crew.agent_sdk import backend_install
    from kiro_crew.agent_sdk.backend_install import INSTALLED, BackendInstallState

    values = ["", "strands"]
    monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: sorted(values))
    monkeypatch.setattr(
        backend_install,
        "probe_backend",
        lambda b: BackendInstallState(
            b,
            b or "kiro",
            INSTALLED,
            missing_components=(),
            install_command="",
            restart_required=False,
        ),
    )
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})


def _request(body: dict) -> tuple[Any, MagicMock]:
    mgr = MagicMock()
    mgr.spawn.return_value = SimpleNamespace(id="a1", done=False, error="")
    mgr.max_concurrent = 4
    state = SimpleNamespace(subagents=mgr, conversation_log=MagicMock())
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {}

    async def _json() -> dict:
        return body

    request.json = _json
    return request, mgr


@pytest.mark.usefixtures("healthy_host_memory", "backends")
@pytest.mark.asyncio
@pytest.mark.parametrize("model", [None, "bedrock/us.vendor.model-v1"])
async def test_a_strands_spawn_is_told_its_effort_is_applied_at_launch(model):
    from kiro_crew.dashboard.handlers.messaging import api_spawn

    body = {"task": "x", "backend": "strands", "reasoning_effort": "high"}
    if model:
        body["model"] = model
    request, mgr = _request(body)
    with _hermetic_cfg():
        resp = await api_spawn(request)
    payload = json.loads(resp.body)
    assert resp.status == 200, payload
    assert mgr.spawn.call_count == 1
    assert mgr.spawn.call_args.kwargs["reasoning_effort"] == "high"
    assert payload["effort_applied"] == "strands → --effort high"
    assert "effort_dropped" not in payload
    assert "effort_pending" not in payload
