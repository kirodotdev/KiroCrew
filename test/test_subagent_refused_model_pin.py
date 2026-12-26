"""A spawn pinned to a model its session will not serve fails instead of running on the default.

A session can withhold a startup pin and stay on the backend default without raising,
recording the id in ``model_pin_refused``. A spawn that named
that model would otherwise answer as the default while its caller reads the answer as
the named model's, so a local "review on model X" became a second review by the
parent's own model. The run now stops before its prompt with ``model_unavailable``.
A configured role pin keeps the old behaviour: only the spawn's own pin is judged.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
import subagent_continuable_helpers
from subagent_continuable_helpers import _manager, _mock_sessions

from kiro_crew.subagent import SubagentInfo, _refused_spawn_pin

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_close_subagent_managers = subagent_continuable_helpers._close_subagent_managers


def _info(model: str | None) -> SubagentInfo:
    return SubagentInfo(id="sub-1", task="review", model=model)


@pytest.mark.parametrize(
    ("model", "refused", "expected"),
    [
        ("gpt-6.1-sol", "gpt-6.1-sol", "gpt-6.1-sol"),
        ("gpt-6.1-sol", "", ""),
        (None, "claude-opus-5.5", ""),
        ("auto", "auto", ""),
        ("GPT-6.1-Sol", "gpt-6.1-sol", "gpt-6.1-sol"),
        ("kiro::gpt-6.1-sol", "gpt-6.1-sol", "gpt-6.1-sol"),
        (
            "claude-opus-4.8",
            "global.anthropic.claude-opus-4-8[1m]",
            "global.anthropic.claude-opus-4-8[1m]",
        ),
        ("claude-opus-5.5", "gpt-5.4-codex", ""),
        ("opus", "claude-opus-4.8", "claude-opus-4.8"),
        ("claude-sonnet-5.5[high]", "claude-sonnet-5.5", "claude-sonnet-5.5"),
        ("claude-opus-5.5", "claude-sonnet-5.5", ""),
        ("unknown-model-x", "unknown-model-y", ""),
    ],
    ids=[
        "pinned-and-refused",
        "pinned-and-served",
        "unpinned",
        "auto",
        "another-case",
        "namespace-qualified",
        "another-harness-spelling",
        "a-fallback-model-refused",
        "a-family-alias",
        "an-effort-suffix",
        "another-registered-model",
        "two-unregistered-models",
    ],
)
def test_only_a_refused_spawn_pin_is_reported(model, refused, expected):
    client = SimpleNamespace(model_pin_refused=refused)
    assert _refused_spawn_pin(_info(model), client) == expected


@pytest.mark.parametrize("client", [object(), SimpleNamespace(model_pin_refused=None)])
def test_a_client_without_a_string_answer_reports_nothing(client):
    assert _refused_spawn_pin(_info("gpt-6.1-sol"), client) == ""


# The model a session reports serving is not refusal evidence for an in-scope
# pin: only a recorded refusal or a pin the harness scopes out fails the spawn.
@pytest.mark.parametrize(
    ("pinned", "served"),
    [
        ("claude-opus-5.5", "claude-sonnet-5.5"),
        ("claude-opus-5.5", "opus"),
        ("claude-opus-4-8", "global.anthropic.claude-opus-4-8[1m]"),
    ],
    ids=["another-model", "family-alias", "the-wire-id-the-start-path-chose"],
)
def test_a_reported_served_model_is_not_refusal_evidence(pinned, served):
    client = SimpleNamespace(model_pin_refused="", served_model=served)
    assert _refused_spawn_pin(_info(pinned), client) == ""


# A pin another harness's model list owns is scoped out by every start path,
# which inherits the harness default and records no refusal. The guard refuses only a
# model_pin_refused record naming the spawn's pin or a pin the harness scopes out;
# passing it does not confirm which model answered.
_CLAUDE_LIST = ["claude-opus-4.8", "claude-sonnet-4.6"]
_FOREIGN_PIN = "gpt-5.6-sol"


def _rows(models: list[str]) -> list[dict[str, str]]:
    return [{"modelId": m, "name": m} for m in models]


def _session(backend: str, advertised: list[str], refused: str = "") -> SimpleNamespace:
    rows = _rows(advertised)
    return SimpleNamespace(
        backend=backend, model_pin_refused=refused, available_models=lambda: rows
    )


@pytest.fixture
def kiro_serves_the_pin(monkeypatch):
    """Both harnesses have run: kiro advertised the pin, claude its own list."""
    from kiro_crew import model_registry

    monkeypatch.setattr(
        model_registry,
        "_ADVERTISED_MODELS",
        {"claude_code": list(_CLAUDE_LIST), "acp": [_FOREIGN_PIN, "claude-opus-4.8"]},
    )


@pytest.mark.usefixtures("kiro_serves_the_pin")
@pytest.mark.parametrize(
    ("backend", "advertised", "model", "expected"),
    [
        ("claude", _CLAUDE_LIST, _FOREIGN_PIN, _FOREIGN_PIN),
        ("claude", _CLAUDE_LIST, "claude-opus-4.8", ""),
        ("claude", _CLAUDE_LIST, None, ""),
        ("claude", _CLAUDE_LIST, "auto", ""),
        ("kas", ["gpt-5.6-sol", "claude-opus-4.8"], _FOREIGN_PIN, ""),
        ("strands", [], _FOREIGN_PIN, ""),
        ("", _CLAUDE_LIST, _FOREIGN_PIN, ""),
    ],
    ids=[
        "another-harnesses-pin",
        "this-harnesses-pin",
        "unpinned",
        "auto",
        "the-harness-that-serves-it",
        "a-launch-argument-harness",
        "no-backend",
    ],
)
def test_a_spawn_pin_the_harness_scopes_out_is_reported(backend, advertised, model, expected):
    assert _refused_spawn_pin(_info(model), _session(backend, advertised)) == expected


def test_a_harness_that_advertised_no_list_is_no_evidence(monkeypatch):
    from kiro_crew import model_registry

    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"acp": [_FOREIGN_PIN]})
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), _session("claude", [])) == ""


@pytest.mark.usefixtures("kiro_serves_the_pin")
def test_an_unreadable_model_list_falls_back_to_the_cached_one():
    def _broken() -> list:
        raise RuntimeError("list unavailable")

    client = SimpleNamespace(backend="claude", model_pin_refused="", available_models=_broken)
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), client) == _FOREIGN_PIN


@pytest.mark.asyncio
@pytest.mark.usefixtures("kiro_serves_the_pin")
async def test_the_dedicated_client_start_drops_a_foreign_pin_and_the_spawn_refuses_it():
    from kiro_crew.acp.client import ACP_BACKEND_CLAUDE, DEFAULT_MODEL, AcpClient

    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "sess-1"
    client._model = _FOREIGN_PIN
    client._available_models = _rows(_CLAUDE_LIST)
    client._resolved_model_id = _CLAUDE_LIST[0]
    sent: list = []

    async def _send_request(method, params=None):
        sent.append((method, params))
        return 1

    client._send_request = _send_request

    await client._apply_startup_model()

    assert client._model == DEFAULT_MODEL
    assert client.model_pin_refused == ""
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), client) == _FOREIGN_PIN


@pytest.mark.asyncio
@pytest.mark.usefixtures("kiro_serves_the_pin")
async def test_the_shared_runtime_start_drops_a_foreign_pin_and_the_spawn_refuses_it():
    from unittest.mock import AsyncMock

    from kiro_crew.acp.session_handle_model_selection import apply_configured_model

    rows = _rows(_CLAUDE_LIST)
    handle = SimpleNamespace(available_models=rows, model_pin_refused="", set_model=AsyncMock())

    assert await apply_configured_model(handle, _FOREIGN_PIN, backend="claude") is None

    handle.set_model.assert_not_awaited()
    assert handle.model_pin_refused == ""
    provider = SimpleNamespace(
        backend="claude", model_pin_refused=handle.model_pin_refused, available_models=lambda: rows
    )
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), provider) == _FOREIGN_PIN


@pytest.mark.asyncio
@pytest.mark.usefixtures("kiro_serves_the_pin")
async def test_the_warm_pool_claim_drops_a_foreign_pin_and_the_spawn_refuses_it():
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.session import SessionManager

    cfg = MagicMock()
    cfg.session.pool_size = 2
    cfg.session.pool_agent = "kirocrew"
    cfg.session.pool_ttl_secs = 1800
    cfg.session.timeout_secs = 3600
    cfg.agent.default_agent = ""
    cfg.agent.model = "auto"

    pooled = MagicMock(spec=AcpProvider)
    pooled.client = MagicMock()
    pooled.client.backend = "claude"
    pooled.client._model = _CLAUDE_LIST[0]
    pooled.client.model_pin_refused = _CLAUDE_LIST[1]
    pooled.client.rekey = MagicMock()
    pooled.available_models = MagicMock(return_value=_rows(_CLAUDE_LIST))
    pooled.is_process_alive = MagicMock(return_value=True)
    pooled.cwd = ""
    pooled.kas_memory_mode = ""

    mgr = SessionManager(cfg, MagicMock(return_value=pooled))
    mgr._drain_and_claim = AsyncMock(return_value=pooled)
    mgr._schedule_replenish = MagicMock()
    with patch(
        "kiro_crew.session_allocation_parts.get_or_create._pool_template_pick",
        return_value=_CLAUDE_LIST[0],
    ):
        provider, _is_new, _resumed = await mgr.get_or_create(
            "slot-1", agent=None, model=_FOREIGN_PIN
        )

    assert provider is pooled
    assert pooled.client.model_pin_refused == ""
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), pooled) == _FOREIGN_PIN


async def _run(
    model: str | None, refused: str, *, scoped_out: str = ""
) -> tuple[SubagentInfo, object]:
    sessions = _mock_sessions()
    provider = sessions.get_or_create.return_value[0]
    provider.model_pin_refused = refused
    provider.model_pin_scoped_out = scoped_out
    provider.served_model = model or ""
    manager = _manager(sessions)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("review the diff", model=model)
        assert info is not None and not info.error, info.error
        await manager._tasks[info.id]
    return info, provider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "refused"),
    [
        ("gpt-6.1-sol", "gpt-6.1-sol"),
        ("claude-opus-4.8", "global.anthropic.claude-opus-4-8[1m]"),
    ],
    ids=["same-spelling", "another-harness-spelling"],
)
async def test_a_refused_spawn_pin_fails_the_run_before_its_prompt(model, refused):
    info, provider = await _run(model, refused)

    assert info.done
    assert (
        f"model_unavailable: model '{refused}' was not applied when the session started"
        in info.error
    ), info.error
    assert info.error_code == "model_unavailable"
    provider.stream.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.usefixtures("kiro_serves_the_pin")
async def test_a_spawn_pinned_to_another_harnesses_model_fails_before_its_prompt():
    sessions = _mock_sessions()
    provider = sessions.get_or_create.return_value[0]
    provider.model_pin_refused = ""
    provider.client.backend = "claude"
    provider.available_models = lambda: _rows(_CLAUDE_LIST)
    manager = _manager(sessions)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("review the diff", model=_FOREIGN_PIN)
        assert info is not None and not info.error, info.error
        await manager._tasks[info.id]

    assert info.done
    assert (
        f"model_unavailable: model '{_FOREIGN_PIN}' was not applied when the session started"
        in info.error
    ), info.error
    assert "on the backend that serves this model" in info.error
    assert info.error_code == "model_unavailable"
    provider.stream.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "refused"),
    [("gpt-5.6-sol", ""), (None, "claude-opus-5.5"), ("claude-opus-5.5", "gpt-5.4-codex")],
    ids=["served-pin", "refused-role-pin", "refused-fallback-of-a-foreign-pin"],
)
async def test_a_served_pin_or_an_unpinned_spawn_still_runs(model, refused):
    info, provider = await _run(model, refused)

    assert not info.error, info.error
    provider.stream.assert_called_once()


@pytest.mark.asyncio
async def test_a_runtime_session_refreshes_its_model_list_with_a_forced_probe():
    """The warm-pool claim asks this before it refuses a named model."""
    from unittest.mock import AsyncMock

    from kiro_crew.acp.session_provider import AcpSessionProvider

    rows = [{"modelId": "gpt-6.1-sol"}]
    handle = SimpleNamespace(refresh_available_models=AsyncMock(return_value=rows))

    async def guarded(awaitable):
        return await awaitable

    fake = SimpleNamespace(_handle=handle, _guarded=guarded)
    assert await AcpSessionProvider.refresh_available_models(fake) == rows
    handle.refresh_available_models.assert_awaited_once_with(force=True)


# A start that scopes the pin out before the session lists its models records it in
# model_pin_scoped_out, so a fresh list that now carries the pin cannot hide the drop.
_FRESH_LIST = [_FOREIGN_PIN, *_CLAUDE_LIST]


@pytest.mark.usefixtures("kiro_serves_the_pin")
@pytest.mark.parametrize(
    ("override", "scoped_out"),
    [(_FOREIGN_PIN, _FOREIGN_PIN), ("claude-opus-4.8", ""), ("auto", ""), (None, "")],
    ids=["another-harnesses-pin", "this-harnesses-pin", "auto", "no-override"],
)
def test_the_factory_selection_names_the_override_it_scoped_out(override, scoped_out):
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    model, dropped = cfg.acp_model_selection(None, override, namespace="claude_code")

    assert dropped == scoped_out
    assert model == cfg.acp_effective_model(None, override, namespace="claude_code")


@pytest.mark.usefixtures("kiro_serves_the_pin")
def test_a_cold_start_records_the_pin_its_factory_scoped_out_and_the_spawn_refuses_it():
    from unittest.mock import MagicMock

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.providers.acp import AcpProvider

    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = "claude"
    with patch("kiro_crew.providers.acp.AcpProvider") as built:
        built.return_value = MagicMock()
        cfg.create_provider_factory()(session_key="subagent:sub-1", model_override=_FOREIGN_PIN)
    kwargs = built.call_args.kwargs
    assert kwargs["model"] != _FOREIGN_PIN

    provider = AcpProvider(
        acp_backend="claude",
        model=kwargs["model"],
        **{k: v for k, v in kwargs.items() if k == "model_pin_scoped_out"},
    )
    provider.client._available_models = _rows(_FRESH_LIST)
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), provider) == _FOREIGN_PIN


@pytest.mark.asyncio
@pytest.mark.usefixtures("kiro_serves_the_pin")
async def test_the_shared_runtime_selection_records_the_pin_it_scoped_out():
    from unittest.mock import AsyncMock

    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.subagent import _apply_shared_start_model

    info = _info(_FOREIGN_PIN)
    info.requested_model = _FOREIGN_PIN
    handle = SimpleNamespace(
        available_models=_rows(_FRESH_LIST),
        model_pin_refused="",
        model_pin_scoped_out="",
        set_model=AsyncMock(),
    )

    await _apply_shared_start_model(info, handle, SimpleNamespace(acp_backend="claude"))

    assert handle.model_pin_scoped_out == _FOREIGN_PIN
    provider = SimpleNamespace(
        backend="claude",
        model_pin_refused=handle.model_pin_refused,
        model_pin_scoped_out=AcpSessionProvider.model_pin_scoped_out.fget(
            SimpleNamespace(_handle=handle)
        ),
        available_models=lambda: _rows(_FRESH_LIST),
    )
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), provider) == _FOREIGN_PIN


class _LaunchStopped(Exception):
    """Raised right after a Strands launch picks its model, ending the launch there."""


async def _strands_launch_pick(
    monkeypatch,
    tmp_path,
    pin: str,
    foreign: bool,
    *,
    session: SimpleNamespace | None = None,
    launch_model: str | None = None,
) -> SimpleNamespace:
    """Run a Strands launch on *pin* up to its model pick; return its session."""
    from unittest.mock import AsyncMock

    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.acp.harness import strands as strands_mod
    from kiro_crew.acp.harness.base import SpawnContext

    monkeypatch.setattr(launch_mod, "_run_preflight_bounded", AsyncMock(return_value=()))
    monkeypatch.setattr(
        launch_mod,
        "resolve_self_served_launch",
        AsyncMock(return_value=("/bin/strands", ["/bin/strands"], "strands", "strands")),
    )
    monkeypatch.setattr(strands_mod, "_strands_version_issue", lambda _bin: "")
    monkeypatch.setattr(strands_mod, "strands_project_dir", lambda: str(tmp_path))
    monkeypatch.setattr(strands_mod, "_seal_strands_gate", lambda: str(tmp_path / "gate.py"))
    monkeypatch.setattr(strands_mod, "strands_python_env_issue", lambda _dir: "")
    monkeypatch.setattr(strands_mod, "_strands_user_project", lambda: ("", ""))
    monkeypatch.setattr(strands_mod, "_state_dir", lambda _home: str(tmp_path / "state"))
    monkeypatch.setattr(strands_mod, "_strands_configured_model", lambda: "bedrock/fallback")
    monkeypatch.setattr(strands_mod, "strands_model_is_foreign", lambda _m: foreign)

    def _stop(_picked):
        raise _LaunchStopped

    monkeypatch.setattr(strands_mod, "_strands_provider_entry_for", _stop)
    if session is None:
        session = SimpleNamespace(
            backend="strands", _model=pin, model_pin_refused="", model_pin_scoped_out=""
        )
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=pin if launch_model is None else launch_model,
        environ={},
        home=tmp_path,
        session=session,
    )
    with pytest.raises(_LaunchStopped):
        await strands_mod.StrandsLaunch().resolve_spawn(ctx)
    session.available_models = lambda: []
    return session


@pytest.mark.asyncio
async def test_a_strands_launch_records_the_pin_it_left_off_and_the_spawn_refuses_it(
    monkeypatch, tmp_path
):
    session = await _strands_launch_pick(monkeypatch, tmp_path, _FOREIGN_PIN, foreign=True)

    assert session.model_pin_scoped_out == _FOREIGN_PIN
    assert _refused_spawn_pin(_info(_FOREIGN_PIN), session) == _FOREIGN_PIN


@pytest.mark.asyncio
async def test_a_strands_relaunch_keeps_the_pin_the_first_launch_left_off(monkeypatch, tmp_path):
    session = await _strands_launch_pick(monkeypatch, tmp_path, _FOREIGN_PIN, foreign=True)
    session._model = "bedrock/fallback"

    await _strands_launch_pick(
        monkeypatch,
        tmp_path,
        _FOREIGN_PIN,
        foreign=True,
        session=session,
        launch_model=session._model,
    )

    assert session.model_pin_scoped_out == _FOREIGN_PIN
    info, provider = await _run(_FOREIGN_PIN, "", scoped_out=session.model_pin_scoped_out)
    assert info.done
    assert info.error_code == "model_unavailable"
    assert "was not applied when the session started" in info.error
    provider.stream.assert_not_called()


@pytest.mark.asyncio
async def test_a_strands_launch_that_runs_the_pin_records_nothing(monkeypatch, tmp_path):
    session = await _strands_launch_pick(monkeypatch, tmp_path, "openai/gpt-4.1", foreign=False)

    assert session.model_pin_scoped_out == ""
    assert _refused_spawn_pin(_info("openai/gpt-4.1"), session) == ""
