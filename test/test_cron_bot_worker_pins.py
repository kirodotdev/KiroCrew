"""A scheduled turn on a Bot's worker starts on the Bot's model and reasoning effort.

``cron_fire._worker_turn_pins`` reads the pair a hand-off to that worker takes
(``worker_session_defaults``), and ``_acquire_with_model_fallback`` hands it to
``get_or_create``, the retry after a refused model included.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gateway_integration_helpers import _make_llm_job

from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.slack.gateway import _worker_turn_pins

MEMBER = "m-bot-1"


def _cfg(**pins: str) -> SimpleNamespace:
    return SimpleNamespace(agents={"bot": KiroCrewAgentConfig(member_id=MEMBER, **pins)})


def _worker(member_id: str = MEMBER) -> SimpleNamespace:
    return SimpleNamespace(
        selection_kind="template", template_id=MATE_WORKER_AGENT, member_id=member_id
    )


@pytest.mark.parametrize(
    ("job_model", "pins", "expected"),
    [
        ("", {"model": "bot-model", "reasoning_effort": "low"}, ("bot-model", "low", "")),
        (
            "",
            {"model": "bot-model", "worker_model": "auto", "worker_reasoning_effort": "medium"},
            ("auto", "medium", "medium"),
        ),
        ("", {"worker_model": "auto", "reasoning_effort": "max"}, ("auto", "", "")),
        (
            "job-model",
            {"model": "bot-model", "reasoning_effort": "low", "worker_reasoning_effort": "high"},
            ("job-model", "high", "high"),
        ),
        ("job-model", {"reasoning_effort": "low"}, ("job-model", "", "")),
    ],
)
def test_a_bots_worker_takes_the_hand_off_pair(job_model, pins, expected):
    assert _worker_turn_pins(_make_llm_job(model=job_model), _worker(), _cfg(**pins)) == expected


@pytest.mark.parametrize(
    ("pins", "expected"),
    [
        ({"model": "other-harness-model", "reasoning_effort": "low"}, ("", "", "")),
        (
            {
                "model": "other-harness-model",
                "reasoning_effort": "low",
                "worker_reasoning_effort": "high",
            },
            ("", "high", "high"),
        ),
    ],
)
def test_a_bot_model_the_worker_harness_discards_drops_its_own_effort(
    monkeypatch, caplog, pins, expected
):
    from kiro_crew import mate_worker
    from kiro_crew.dashboard import chat_utils, session_control

    seen: list[tuple] = []
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda cfg, crew: "codex")
    monkeypatch.setattr(session_control, "_child_model_pin", lambda m, b: (m, None))

    def foreign(model, cfg, backend, *, validated_for_worker, crew=""):
        seen.append((model, backend, validated_for_worker, crew))
        return f"{model} is not served by the worker's harness"

    monkeypatch.setattr(session_control, "_inherited_pin_foreign_to_child", foreign)

    assert _worker_turn_pins(_make_llm_job(model=""), _worker(), _cfg(**pins)) == expected
    assert seen == [("other-harness-model", "codex", False, "bot")]
    # A refused pin can be a pasted credential, so the warning never names it.
    assert "model setting was refused" in caplog.text
    assert "other-harness-model" not in caplog.text

    # A pin the guards keep keeps the Bot's own pair.
    monkeypatch.setattr(session_control, "_inherited_pin_foreign_to_child", lambda *a, **k: None)
    cfg = _cfg(model="served", reasoning_effort="low")
    assert _worker_turn_pins(_make_llm_job(model=""), _worker(), cfg) == ("served", "low", "")

    # A pin the guards respell starts the worker on the id they accepted.
    monkeypatch.setattr(session_control, "_child_model_pin", lambda m, b: (f"{m}-id", None))
    assert _worker_turn_pins(_make_llm_job(model=""), _worker(), cfg) == ("served-id", "low", "")

    # A deprecated name is replaced before the guards read it, as a hand-off does.
    old, new = next(iter(chat_utils._DEPRECATED_MODEL_MAP.items()))
    cfg = _cfg(model=old, reasoning_effort="low")
    assert _worker_turn_pins(_make_llm_job(model=""), _worker(), cfg) == (f"{new}-id", "low", "")


def test_any_other_turn_keeps_the_jobs_model_and_no_effort():
    cfg = _cfg(model="bot-model", reasoning_effort="low")
    member_turn = SimpleNamespace(selection_kind="member", template_id="bot", member_id=MEMBER)

    assert _worker_turn_pins(_make_llm_job(model="m"), member_turn, cfg) == ("m", "", "")
    assert _worker_turn_pins(_make_llm_job(model=""), _worker("gone"), cfg) == ("", "", "")


async def _acquire(monkeypatch, cfg, job, get_or_create, sessions=None):
    from kiro_crew import execution_context, kas_record_retirement, mate_worker
    from kiro_crew.slack import gateway
    from kiro_crew.slack.gateway import GatewayOrchestrator

    monkeypatch.setattr(execution_context, "bind_session_execution", MagicMock())
    monkeypatch.setattr(mate_worker, "note_worker_session", MagicMock())
    monkeypatch.setattr(kas_record_retirement, "note_stateless_run_session", MagicMock())
    monkeypatch.setattr(gateway, "live", SimpleNamespace(snapshot=lambda: cfg))
    gw = SimpleNamespace(sessions=sessions or MagicMock(), ctx_builder=SimpleNamespace(), _cfg=None)
    gw.sessions.get_or_create = get_or_create
    return await GatewayOrchestrator._acquire_with_model_fallback(
        gw, job, _worker(), "cron:job-1", MATE_WORKER_AGENT
    )


@pytest.mark.asyncio
async def test_the_acquire_starts_the_worker_on_the_bots_pair(monkeypatch):
    get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    cfg = _cfg(model="bot-model", reasoning_effort="low")

    got = await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    kwargs = get_or_create.call_args.kwargs
    assert (kwargs["model"], kwargs["reasoning_effort_override"]) == ("bot-model", "low")
    assert got[3] is False


@pytest.mark.asyncio
async def test_a_refused_bot_model_retries_on_the_default_with_the_worker_effort(monkeypatch):
    calls: list[dict] = []

    async def get_or_create(key, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("model 'bot-model' not found")
        return MagicMock(), True, False

    cfg = _cfg(model="bot-model", reasoning_effort="low")
    got = await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    assert "model" not in calls[1] and calls[1]["reasoning_effort_override"] is None
    # Only the job's own model is reported as downgraded.
    assert got[3] is False

    calls.clear()
    cfg = _cfg(model="bot-model", reasoning_effort="low", worker_reasoning_effort="medium")
    await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    assert calls[1]["reasoning_effort_override"] == "medium"


@pytest.mark.asyncio
async def test_a_pin_refused_without_raising_puts_the_worker_effort_on_the_serving_model(
    monkeypatch,
):
    def refusing_client() -> MagicMock:
        client = MagicMock(model_pin_refused="bot-model", accepts_effort_level=None)
        client.change_effort = AsyncMock(return_value=True)
        return client

    client = refusing_client()
    cfg = _cfg(model="bot-model", reasoning_effort="low", worker_reasoning_effort="medium")
    get_or_create = AsyncMock(return_value=(client, True, False))
    got = await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    client.change_effort.assert_awaited_once_with("medium")
    assert got[3] is False

    # The Bot's own effort was chosen for the refused model and is not pushed.
    client = refusing_client()
    cfg = _cfg(model="bot-model", reasoning_effort="low")
    get_or_create = AsyncMock(return_value=(client, True, False))
    await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    client.change_effort.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("running", "pushed"), [("bot-model", ["max"]), ("", [])])
async def test_a_cold_start_pushes_the_bots_effort_only_on_the_model_it_was_set_for(
    monkeypatch, running, pushed
):
    from kiro_crew.acp.types import ACP_BACKEND_KAS
    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider(
        acp_backend=ACP_BACKEND_KAS, model="bot-model", effort_per_model={"bot-model": "max"}
    )
    # A refused pin leaves the session's model unset; the engine's default serves.
    provider._client = MagicMock(
        backend=ACP_BACKEND_KAS,
        _model=running,
        _resolved_model_id=running or "default-model",
        acp_config_options=[],
    )
    monkeypatch.setattr("kiro_crew.effort.model_supports_effort", lambda model: True)
    push = AsyncMock(return_value=True)
    monkeypatch.setattr(provider, "_set_effort_config_option", push)

    await provider._apply_initial_effort()

    assert [call.args[0] for call in push.await_args_list] == pushed


@pytest.mark.asyncio
async def test_a_failed_effort_write_returns_the_claimed_session(monkeypatch):
    client = MagicMock(model_pin_refused="bot-model", accepts_effort_level=None)
    client.change_effort = AsyncMock(side_effect=TimeoutError("model effort timed out"))
    cfg = _cfg(model="bot-model", worker_reasoning_effort="medium")
    get_or_create = AsyncMock(return_value=(client, True, False))

    got = await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create)

    # The session the claim holds comes back for the caller to release; no retry.
    assert got[0] is client and get_or_create.await_count == 1


@pytest.mark.asyncio
async def test_a_cancelled_effort_write_releases_the_claim(monkeypatch):
    import asyncio

    client = MagicMock(model_pin_refused="bot-model", accepts_effort_level=None)
    client.change_effort = AsyncMock(side_effect=asyncio.CancelledError())
    cfg = _cfg(model="bot-model", worker_reasoning_effort="medium")
    get_or_create = AsyncMock(return_value=(client, True, False))
    sessions = MagicMock()

    with pytest.raises(asyncio.CancelledError):
        await _acquire(monkeypatch, cfg, _make_llm_job(model=""), get_or_create, sessions)

    sessions.release.assert_called_once_with("cron:job-1")
    assert get_or_create.await_count == 1
