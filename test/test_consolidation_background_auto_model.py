"""Global memory consolidation must not run on the Default Model when Background Model is Auto.

Settings > Background Model says Auto "does not follow your Default Model", and
``AgentConfig.resolve_model`` says role models "deliberately do NOT inherit ``agent.model``".
Each case reads the real path: a ``HistoryConsolidator`` pass over a real transcript, a
real ``SessionManager`` and provider factory, and a real child process (the packaged fake
ACP backend behind the KAS install record, wrapped by ``test/model_logging_engine.py``)
that records the model every prompt runs on.
Nothing on the path is patched except the free-memory reading and the MCP report wait.
All three cases read one engine lifecycle, run by whichever case asks first.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.session import CONSOLIDATE_KEY
from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env

# One engine lifecycle for the module (testing-conventions: a real interpreter child is
# started once per module), in the group test_background_model_reaches_live_sessions.py
# shares, so the two modules' engine starts run on one worker, one at a time.
pytestmark = [
    pytest.mark.usefixtures("ample_host_free_memory"),
    pytest.mark.xdist_group("background_model_engine"),
]

DEFAULT_MODEL = "model-chat"
BACKGROUND_PIN = "model-background"
JOBS = 5
RESTARTS = 3  # idle expiries, each followed by one job
PINNED = 2  # jobs after the pin is saved
ENGINE = Path(__file__).with_name("model_logging_engine.py")
# A reply the pass accepts, so each job is one prompt and one completed pass.
REPLY = json.dumps({"history_entry": "[2026-12-24 10:00] The user asked for a summary."})


def _save_settings(role_models: dict[str, str]) -> None:
    """``config.json`` as Settings saves it, and the ``kirocrew-lite`` spec Crew writes from it."""
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization.service_agents import _install_lite_agent_fallback
    from kiro_crew.config.loader import KiroCrewConfig, config_path

    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps(
            {
                "agent": {
                    "acp_backend": "kas",
                    "model": DEFAULT_MODEL,
                    "role_models": role_models,
                    "sandbox": "off",
                }
            }
        ),
        encoding="utf-8",
    )
    agents = agent_mod.kiro_agents_dir_path()
    agents.mkdir(parents=True, exist_ok=True)
    _install_lite_agent_fallback()
    cfg = KiroCrewConfig.load()
    # The preconditions the user sees in Settings, and the spec Crew wrote from them.
    assert cfg.agent.model == DEFAULT_MODEL
    want = role_models.get("background", "auto")
    assert cfg.agent.resolve_model("background") == want
    spec = json.loads((agents / "kirocrew-lite.json").read_text(encoding="utf-8"))
    assert spec["model"] == want


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role_models: dict[str, str]):
    from kiro_crew.acp import session_handle
    from kiro_crew.config.loader import KiroCrewConfig, build_provider_factory
    from kiro_crew.session import SessionManager

    monkeypatch.setattr(session_handle, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05)
    for name, value in fake_kas_engine_env(tmp_path / "kas-engine", backend=ENGINE).items():
        monkeypatch.setenv(name, value)
    record = tmp_path / "models.jsonl"
    monkeypatch.setenv("MODEL_LOG", str(record))
    monkeypatch.setenv("ENGINE_REPLY_TEXT", REPLY)
    monkeypatch.setenv("ENGINE_MODELS", ",".join(("auto", DEFAULT_MODEL, BACKGROUND_PIN)))
    _save_settings(role_models)
    cfg = KiroCrewConfig.load()
    return SessionManager(cfg, provider_factory=build_provider_factory(cfg)), record


def _consolidator(tmp_path: Path, sessions: object, jobs: int) -> tuple[HistoryConsolidator, list]:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    keys = [f"dashboard:chat-{i}" for i in range(jobs)]
    with history_mod.allow_on_loop_persist():
        for key in keys:
            for n in range(4):
                log.append(key, "user" if n % 2 == 0 else "assistant", f"{key} message {n}")
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    return HistoryConsolidator(log=log, memory=memory, sessions=sessions, migrated=True), keys


def _prompt_models(record: Path) -> list[str]:
    rows = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
    return [row["model"] for row in rows]


async def _expire(sessions) -> None:
    """End ``_consolidate`` the way the idle sweep does."""
    sessions._sessions[CONSOLIDATE_KEY].last_used -= 1.0  # idle past a 0 s limit
    await sessions._expire_idle(0)  # the cleanup loop's own sweep
    assert CONSOLIDATE_KEY not in sessions._sessions


async def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Every case's jobs, in order, on one manager: the models each part ran on."""
    sessions, record = _setup(tmp_path, monkeypatch, role_models={})
    consolidator, keys = _consolidator(tmp_path, sessions, JOBS + RESTARTS + PINNED)
    seen: dict[str, list[str]] = {}
    try:
        for key in keys[:JOBS]:
            assert await consolidator.consolidate_now(key) is True
        seen["warm"] = _prompt_models(record)
        for key in keys[JOBS : JOBS + RESTARTS]:
            await _expire(sessions)
            assert await consolidator.consolidate_now(key) is True
        seen["restarted"] = _prompt_models(record)[len(seen["warm"]) :]
        # The control: a pin, read by the session started after it is saved.
        _save_settings({"background": BACKGROUND_PIN})
        await _expire(sessions)
        for key in keys[JOBS + RESTARTS :]:
            assert await consolidator.consolidate_now(key) is True
        seen["pinned"] = _prompt_models(record)[JOBS + RESTARTS :]
    finally:
        await sessions.close_all()
    return seen


@dataclass
class _Lifecycle:
    seen: dict[str, list[str]] = field(default_factory=dict)
    error: BaseException | None = None
    ran: bool = False


@pytest.fixture(scope="module")
def lifecycle() -> _Lifecycle:
    """The module's one engine lifecycle; :func:`_observed` runs it once."""
    return _Lifecycle()


async def _observed(lifecycle: _Lifecycle, tmp_path, monkeypatch) -> dict[str, list[str]]:
    """Run the lifecycle under the first asking case's isolated home, then reuse it."""
    if not lifecycle.ran:
        lifecycle.ran = True
        try:
            lifecycle.seen = await _run(tmp_path, monkeypatch)
        except BaseException as exc:
            lifecycle.error = exc
            raise
    if lifecycle.error is not None:
        raise AssertionError("the shared engine lifecycle failed") from lifecycle.error
    return lifecycle.seen


@pytest.mark.asyncio
async def test_consolidation_on_background_auto_does_not_run_on_the_default_model(
    tmp_path, monkeypatch, lifecycle
):
    models = (await _observed(lifecycle, tmp_path, monkeypatch))["warm"]
    assert len(models) == JOBS
    on_default = models.count(DEFAULT_MODEL)
    assert on_default == 0, (
        f"{on_default} of {len(models)} consolidation prompts ran on the Default Model "
        f"{DEFAULT_MODEL} while Background Model is Auto: {models}"
    )


@pytest.mark.asyncio
async def test_a_consolidation_session_restarted_after_idle_stays_off_the_default_model(
    tmp_path, monkeypatch, lifecycle
):
    """The idle sweep ends ``_consolidate``; each later start picks its model again."""
    models = (await _observed(lifecycle, tmp_path, monkeypatch))["restarted"]
    assert len(models) == RESTARTS
    assert models.count(DEFAULT_MODEL) == 0, models


@pytest.mark.asyncio
async def test_control_a_background_pin_is_honoured(tmp_path, monkeypatch, lifecycle):
    """The harness can see the other answer: a pinned Background Model reaches the wire."""
    seen = await _observed(lifecycle, tmp_path, monkeypatch)
    assert seen["pinned"] == [BACKGROUND_PIN] * PINNED
