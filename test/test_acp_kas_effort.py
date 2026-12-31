"""KAS takes reasoning effort as its ``effortLevel`` session config option.

KAS (``kiro-cli acp --agent-engine v3``) reads none of the cli.json
``chat.modelDefaults`` overlay the kiro family spawns with, and answers the kiro
``/effort`` slash command (``_kiro.dev/commands/execute``) with -32603. Its only
effort channel is ``session/set_config_option`` on ``effortLevel``, a select it
serves once the session has a concrete model -- the ``model`` write's own result
carries it. Without that channel every KAS session ran at the model's built-in
default (``medium`` for claude-opus-5.5) whatever Crew had configured.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from acp_runtime_helpers import _answering_send_for_answer

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    effort_config_option_id,
)
from kiro_crew.providers.acp import AcpProvider

MODEL = "claude-opus-5.5"
LEVELS = ["low", "medium", "high", "xhigh", "max"]

#: The options KAS serves after ``session/set_config_option model=claude-opus-5.5``
#: (kiro-cli 2.28.0), trimmed to the two this path reads.
KAS_OPTIONS_WITH_MODEL = [
    {"type": "select", "id": "model", "currentValue": MODEL, "options": []},
    {
        "type": "select",
        "id": "effortLevel",
        "category": "thought_level",
        "currentValue": "medium",
        "options": [{"value": v, "name": v} for v in LEVELS],
    },
]


def _kas_provider(*, override: str = "", defaults: dict[str, str] | None = None) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    client = MagicMock()
    client.backend = ACP_BACKEND_KAS
    client._model = MODEL
    client._work_dir = MagicMock()
    client.set_config_option = AsyncMock()
    client.send_command = AsyncMock()
    client.supports_config_option = MagicMock(side_effect=lambda cid: cid == "effortLevel")
    client.get_valid_effort_levels = MagicMock(return_value=list(LEVELS))
    provider._client = client
    provider._effort_per_model = {MODEL: override} if override else {}
    provider._effort_defaults = defaults or {}
    # KAS ignores the cli.json overlay; keep the shared write off the filesystem.
    provider._apply_effort_overlay = MagicMock(return_value=True)  # type: ignore[method-assign]
    return provider


def test_kas_is_a_config_option_member_under_its_own_id() -> None:
    assert ACP_BACKEND_KAS in ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION
    assert effort_config_option_id(ACP_BACKEND_KAS) == "effortLevel"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "defaults", "expected"),
    [
        ("xhigh", {}, "xhigh"),  # the slot's own pick
        ("", {MODEL: "high"}, "high"),  # the workspace per-model default
    ],
)
async def test_session_start_pushes_the_configured_level(
    override: str, defaults: dict[str, str], expected: str
) -> None:
    provider = _kas_provider(override=override, defaults=defaults)
    assert provider._resolve_effort() == expected
    await provider._apply_initial_effort()
    assert provider._client.set_config_option.await_args_list == [call("effortLevel", expected)]
    # The kiro /effort slash command answers -32603 on KAS, so it is never sent.
    assert provider._client.send_command.await_count == 0


@pytest.mark.asyncio
async def test_nothing_is_sent_when_no_effort_is_configured() -> None:
    provider = _kas_provider()
    # KAS is on the config-option channel, so only the missing level stops the push.
    assert provider.capabilities.effort_via_config_option is True
    assert not provider._resolve_effort()
    await provider._apply_initial_effort()
    provider._client.set_config_option.assert_not_awaited()
    provider._client.send_command.assert_not_awaited()


def _resumed_options(running: str) -> list[dict]:
    """A ``session/load`` answer (kiro-cli 3.8.1): the session's stored level, and the
    ``defaultEffortLevel`` the ``model`` select names for its model."""
    meta = {"kiro": {"hasEffort": True, "effortLevels": LEVELS, "defaultEffortLevel": "medium"}}
    return [
        {
            "type": "select",
            "id": "model",
            "currentValue": MODEL,
            "options": [{"value": MODEL, "name": MODEL, "_meta": meta}],
        },
        {**KAS_OPTIONS_WITH_MODEL[1], "currentValue": running},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("running", "pushed"), [("max", ["medium"]), ("medium", [])])
async def test_a_resumed_session_with_no_level_goes_back_to_the_model_default(
    running: str, pushed: list[str]
) -> None:
    # KAS restores a session's stored effortLevel on session/load. With no level
    # left to resolve (a Default pick, a Bot saved back to Default), the start puts
    # the session on the model's own level instead of leaving the old one running.
    provider = _kas_provider()
    provider._client.acp_config_options = _resumed_options(running)
    assert not provider._resolve_effort()
    await provider._apply_initial_effort()
    assert provider._client.set_config_option.await_args_list == [
        call("effortLevel", level) for level in pushed
    ]


def _with_meta(meta: object) -> list[dict]:
    options = _resumed_options("max")
    options[0]["options"][0]["_meta"] = meta
    return options


def _with(index: int, key: str, value: object) -> list[dict]:
    options = _resumed_options("max")
    options[index][key] = value
    return options


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        _with_meta("kiro"),
        _with_meta({"kiro": ["medium"]}),
        _with_meta(None),
        _with(0, "options", 1),
        _with(1, "options", True),
        _with(0, "id", ["model"]),
    ],
    ids=[
        "meta-str",
        "kiro-list",
        "meta-none",
        "model-options-int",
        "effort-options-bool",
        "id-list",
    ],
)
async def test_engine_options_of_another_shape_leave_the_start_alone(options: list[dict]) -> None:
    provider = _kas_provider()
    provider._client.acp_config_options = options
    await provider._apply_initial_effort()
    provider._client.set_config_option.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_start_pin_session_goes_back_to_the_model_default_too() -> None:
    # A KAS start's early pin pushes on the session handle, which names its options
    # ``config_options``, before ``self._client`` is that session.
    provider = _kas_provider()
    handle = MagicMock(spec=["config_options", "served_model", "_model", "set_config_option"])
    handle.config_options = _resumed_options("max")
    handle.served_model = MODEL
    handle._model = MODEL
    provider._set_effort_config_option = AsyncMock(return_value=True)  # type: ignore[method-assign]
    await provider._apply_initial_effort(client=handle)
    provider._set_effort_config_option.assert_awaited_once_with("medium", client=handle)


@pytest.mark.asyncio
@pytest.mark.parametrize(("running", "pushed"), [("max", ["medium"]), ("medium", [])])
async def test_a_default_pick_puts_the_live_session_on_the_model_default(
    running: str, pushed: list[str]
) -> None:
    # With no workspace default, Default lands live on the model's own level: a
    # reset would resume the session on the level just cleared.
    provider = _kas_provider(override="max")
    provider._effort_per_model["claude-sonnet-5.5"] = "low"
    provider._client.acp_config_options = _resumed_options(running)
    assert await provider.clear_effort(every_model=True) is True
    assert provider._client.set_config_option.await_args_list == [
        call("effortLevel", level) for level in pushed
    ]
    assert provider._effort_per_model == {}


@pytest.mark.asyncio
async def test_a_default_pick_with_an_inherited_level_asks_for_the_reset() -> None:
    # A Bot's or role's level is what a cold start runs, not the model's own.
    provider = _kas_provider(override="low")
    provider._inherited_effort = "max"
    provider._client.acp_config_options = _resumed_options("low")
    assert await provider.clear_effort(every_model=True) is False
    provider._client.set_config_option.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_refused_default_write_keeps_every_level_and_asks_for_the_reset() -> None:
    provider = _kas_provider(override="max")
    provider._effort_per_model["claude-sonnet-5.5"] = "low"
    provider._client.acp_config_options = _resumed_options("max")
    provider._client.set_config_option.side_effect = RuntimeError("refused")
    assert await provider.clear_effort(every_model=True) is False
    assert provider._effort_per_model == {MODEL: "max", "claude-sonnet-5.5": "low"}


@pytest.mark.asyncio
async def test_a_model_switch_with_no_level_lands_on_the_new_model_default() -> None:
    # KAS keeps the session's level across a live model switch; with no level of
    # its own, the model switched to runs its own default.
    provider = _kas_provider()
    provider._client.acp_config_options = _resumed_options("high")
    assert await provider.reapply_live_effort("") is True
    provider._client.set_config_option.assert_awaited_once_with("effortLevel", "medium")


@pytest.mark.asyncio
async def test_a_live_change_uses_the_config_option_not_the_slash_command() -> None:
    provider = _kas_provider()
    with patch(
        "kiro_crew.dashboard.chat_persistence.get_reasoning_effort_values",
        return_value=frozenset(LEVELS),
    ):
        assert await provider.change_effort("high") is True
    provider._client.set_config_option.assert_awaited_once_with("effortLevel", "high")
    provider._client.send_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_clearing_to_a_workspace_default_uses_the_config_option() -> None:
    provider = _kas_provider(override="low", defaults={MODEL: "high"})
    assert await provider.clear_effort() is True
    provider._client.set_config_option.assert_awaited_once_with("effortLevel", "high")
    provider._client.send_command.assert_not_awaited()


def test_a_model_kas_serves_no_effort_option_for_takes_no_level() -> None:
    provider = _kas_provider()
    assert provider.supports_effort() is True
    # The model's name says it takes a level; the session's options do not.
    provider._client.supports_config_option = MagicMock(side_effect=lambda cid: cid == "model")
    assert provider.supports_effort() is False


@pytest.mark.asyncio
async def test_ergo_takes_no_level_from_a_kas_build_that_serves_the_option() -> None:
    """Ergo runs at one fixed effort, so the served select offers nothing real.

    A level saved for it while Crew offered one stays stored and is not sent.
    """
    provider = _kas_provider()
    provider._client._model = provider._client.served_model = "amazon-ergo"
    provider._effort_per_model = {"amazon-ergo": "high"}
    assert provider._client.supports_config_option("effortLevel") is True

    assert provider.supports_effort() is False
    assert await provider.change_effort("high") is False
    assert await provider.reapply_live_effort("high") is True
    await provider._apply_initial_effort()

    provider._client.set_config_option.assert_not_awaited()
    provider._client.send_command.assert_not_awaited()
    assert provider._effort_per_model == {"amazon-ergo": "high"}


@pytest.mark.asyncio
async def test_the_handle_adopts_the_options_a_config_write_returns() -> None:
    """``effortLevel`` appears only in the ``model`` write's result.

    The matching ``config_option_update`` notification is buffered behind that
    response until the next turn drains the queue, so the startup effort push --
    gated on ``supports_config_option`` -- would otherwise read the session/new
    list, find no ``effortLevel``, and skip.
    """
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KAS
    handle = AcpSessionHandle("s1", asyncio.Queue(), runtime)
    handle._config_options = [{"type": "select", "id": "model", "currentValue": "auto"}]
    runtime.send_request_for_answer = _answering_send_for_answer(
        {"configOptions": KAS_OPTIONS_WITH_MODEL}
    )
    handle._sync_effort_levels = MagicMock()  # type: ignore[method-assign]
    assert handle.supports_config_option("effortLevel") is False

    await handle.set_config_option("model", MODEL)

    assert handle.supports_config_option("effortLevel") is True
    assert handle.get_valid_effort_levels() == LEVELS
    handle._sync_effort_levels.assert_called_once()


@pytest.mark.asyncio
async def test_a_result_without_options_keeps_the_cached_list() -> None:
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KAS
    handle = AcpSessionHandle("s1", asyncio.Queue(), runtime)
    handle._config_options = list(KAS_OPTIONS_WITH_MODEL)
    runtime.send_request_for_answer = _answering_send_for_answer({})

    await handle.set_config_option("effortLevel", "high")

    assert handle._config_options == KAS_OPTIONS_WITH_MODEL


def _kas_handle() -> AcpSessionHandle:
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_KAS
    handle = AcpSessionHandle("s1", asyncio.Queue(), runtime)
    handle._available_models = [{"modelId": MODEL, "name": MODEL, "description": ""}]
    handle.set_config_option = AsyncMock()  # type: ignore[method-assign]
    return handle


@pytest.mark.asyncio
async def test_an_inherited_model_is_served_under_its_applied_spelling_but_not_pinned() -> None:
    """kiro-cli's chat.defaultModel lands on the session without becoming a pin.

    The mark records the spelling KAS was sent (after the namespace fold), not the
    raw setting, and ``model`` stays unpinned so effort binding still runs.
    """
    handle = _kas_handle()

    await handle.set_model("global.anthropic.claude-opus-5-5[1m]", inherit=True)

    assert handle.set_config_option.await_args_list == [call("model", MODEL)]
    assert handle.model == ""
    assert handle.served_model == MODEL
    assert handle.inherited_model == MODEL


@pytest.mark.asyncio
async def test_an_explicit_pick_clears_the_inherited_mark_even_to_the_same_model() -> None:
    """Picking away and back to the inherited model is a pin, so a restart keeps it."""
    handle = _kas_handle()
    await handle.set_model(MODEL, inherit=True)

    await handle.set_model(MODEL)

    assert handle.model == MODEL
    assert handle.inherited_model == ""


@pytest.mark.asyncio
async def test_a_refused_inherit_records_no_mark() -> None:
    """An inherited model the account does not serve is withheld, so nothing is marked."""
    handle = _kas_handle()

    await handle.set_model("claude-sonnet-4.5", inherit=True)

    handle.set_config_option.assert_not_awaited()
    assert handle.inherited_model == ""
    assert handle.model == ""


@pytest.mark.asyncio
async def test_an_unbound_effort_binds_to_the_inherited_model() -> None:
    """A level asked for with no pin binds to the model kiro-cli's setting put the
    session on, because the inherited model does not read as pinned."""
    from kiro_crew.acp.session_provider import AcpSessionProvider

    handle = _kas_handle()
    await handle.set_model(MODEL, inherit=True)
    provider = _kas_provider()
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle = handle
    session._runtime = handle._runtime
    provider._client = session
    provider._unbound_effort = "high"
    provider.change_effort = AsyncMock(return_value=True)  # type: ignore[method-assign]
    with patch.object(AcpProvider, "_resolve_effort", return_value="high"):
        await provider._bind_unbound_effort()

    assert provider._effort_model == MODEL
    provider.change_effort.assert_awaited_once_with("high")


def test_an_engine_promotion_drops_the_inherited_mark() -> None:
    """The engine moved the session off the inherited model for good: a fresh
    conversation must not put it back."""
    from kiro_crew.acp.engine_fallback import EngineFallbackTracker

    handle = _kas_handle()
    handle.inherited_model = MODEL
    notice = MagicMock(promoted=True, from_model=MODEL, to_model="claude-sonnet-4.5")
    notice.engine = "v3"
    EngineFallbackTracker().apply(handle, [notice])

    assert handle.inherited_model == ""
    assert handle.model == ""
