"""``knowledge.extraction_backend``: the extraction pool's own harness pick.

Only the pool built with ``backend_key`` (the gateway's extraction pool) reads it;
an absent or empty key leaves every pool on ``agent.acp_backend`` as before.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from config_loader_helpers import _load_from_dict
from llm_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _config_dir_tracks_patched_home,
    _real_client_without_io,
)

from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.dashboard.handlers.agents import _supply_live_enum
from kiro_crew.knowledge import extraction_backend
from kiro_crew.knowledge import llm_pool as llm_pool_mod
from kiro_crew.knowledge.llm_pool import AcpWorker, LLMPool, _get_acp_backend

KIRO = acp_backends.ACP_BACKEND_KIRO
KAS = acp_backends.ACP_BACKEND_KAS
CLAUDE = acp_backends.ACP_BACKEND_CLAUDE
CODEX = acp_backends.ACP_BACKEND_CODEX
OPENCODE = acp_backends.ACP_BACKEND_OPENCODE
KEY = extraction_backend.KEY

# Every agent.acp_backend shape the pool reads today, stored spellings included.
AGENT_VALUES = [None, "", "kiro", KAS, CLAUDE, CODEX, OPENCODE, "no-such-harness", 42]


@pytest.fixture(autouse=True)
def _registry(_floor_monkeypatch):
    for name in ("_baseline", "_selectable"):
        _floor_monkeypatch.setattr(acp_backends, name, {KIRO, KAS, CLAUDE, CODEX, OPENCODE})
    # This host's sandbox verdict is not under test: no harness is refused unless a test says so.
    _floor_monkeypatch.setattr(
        extraction_backend, "configured_harness_sandbox_mode", lambda _b: "auto"
    )
    _floor_monkeypatch.setattr(extraction_backend, "sandbox_floor_refusal", lambda _b, _m: "")
    llm_pool_mod._WARNED_UNSAFE_BACKENDS.clear()


def _sessions(bg_backend: str | None) -> object:
    """A session manager whose background runtime runs *bg_backend* (None: none)."""
    return SimpleNamespace(
        _bg_backend_supports_runtime=lambda: bg_backend is not None,
        _configured_bg_backend=lambda: bg_backend,
    )


def _config(agent: object, pick: object = None, **knowledge: object) -> dict:
    data: dict = {"agent": {} if agent is None else {"acp_backend": agent}}
    data["knowledge"] = dict(knowledge)
    if pick is not None:
        data["knowledge"][KEY] = pick
    return data


class TestNoChoice:
    @pytest.mark.parametrize("bg", [None, KAS])
    @pytest.mark.parametrize("pick", [None, ""], ids=["absent", "empty"])
    @pytest.mark.parametrize("agent", AGENT_VALUES)
    def test_an_absent_or_empty_key_answers_as_before(self, agent, pick, bg):
        sessions = _sessions(bg)
        before = _get_acp_backend(_config(agent), sessions=sessions)
        assert _get_acp_backend(_config(agent, pick), sessions=sessions, pick_key=KEY) == before

    @pytest.mark.parametrize("pick", ["kiro", KAS, CLAUDE, CODEX, OPENCODE, "typo"])
    @pytest.mark.parametrize("agent", AGENT_VALUES)
    def test_a_pool_without_the_key_never_reads_it(self, agent, pick):
        # A pool built without backend_key: the harness and the model stay put.
        sessions = _sessions(KAS)
        assert _get_acp_backend(_config(agent, pick), sessions=sessions) == _get_acp_backend(
            _config(agent), sessions=sessions
        )
        with patch.object(llm_pool_mod, "_knowledge_spec_model", return_value="chat-model"):
            assert extraction_backend.worker_model(None) == "chat-model"


@pytest.mark.parametrize(
    "stored, pick",
    [(" kas ", KAS), ("   ", None), (KAS, KAS), ("", None), (None, None), (7, None)],
    ids=["padded", "blank", "kas", "empty", "absent", "non-string"],
)
def test_the_pool_reads_the_key_as_the_config_view_loads_it(stored, pick):
    doc = _config(None, stored)
    view = _load_from_dict(doc).knowledge.extraction_backend
    assert (view or None) == extraction_backend.stored_pick(doc, KEY) == pick


class TestAPick:
    @pytest.mark.asyncio
    async def test_a_spawnable_tool_less_pick_runs_while_chats_run_kas(self, monkeypatch):
        config = _config(KAS, CLAUDE)
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        built: list[dict] = []

        class _Worker:
            def __init__(self, **kwargs: object) -> None:
                built.append(kwargs)

            async def start(self) -> None:
                return None

        monkeypatch.setattr(llm_pool_mod, "AcpWorker", _Worker)
        pool = LLMPool(pool_size=1, backend_key=KEY, sessions=lambda: _sessions(KAS))
        await pool._create_worker()
        assert built[0]["acp_backend"] == CLAUDE
        assert built[0]["backend_key"] == KEY

    def test_a_pick_that_cannot_run_takes_the_existing_fallback(self):
        # Codex fails the zero-tool question; KAS has no path without a session manager.
        assert _get_acp_backend(_config(KAS, CODEX), pick_key=KEY) == KIRO
        assert _get_acp_backend(_config(CLAUDE, KAS), pick_key=KEY) == KIRO

    def test_a_kas_pick_runs_where_the_background_runtime_runs_kas(self):
        assert _get_acp_backend(_config(KAS, KAS), sessions=_sessions(KAS), pick_key=KEY) == KAS

    @pytest.mark.parametrize("bg", [CLAUDE, None], ids=["chats-on-claude", "no-runtime"])
    def test_a_kas_pick_runs_on_kas_while_chats_run_elsewhere(self, bg):
        # The pool's own KAS process (``llm_pool_runtime``) runs it.
        assert _get_acp_backend(_config(CLAUDE, KAS), sessions=_sessions(bg), pick_key=KEY) == KAS


class TestAKiroCliPick:
    @pytest.mark.parametrize("agent", [None, KAS, CLAUDE, "kiro"])
    def test_an_allowed_kiro_pick_never_reaches_the_fallback(self, monkeypatch, agent):
        monkeypatch.setattr(
            llm_pool_mod, "_kiro_fallback", lambda reason: pytest.fail(f"fallback: {reason}")
        )
        assert _get_acp_backend(_config(agent, "kiro"), pick_key=KEY) == KIRO

    def test_it_runs_on_kas_beside_a_stored_kiro_pick_on_the_relay(self, monkeypatch):
        monkeypatch.setattr(extraction_backend, "kiro_cli_pick_backend", lambda: KAS)
        config = _config("kiro", "kiro")
        assert _get_acp_backend(config, sessions=_sessions(KAS), pick_key=KEY) == KAS

    @pytest.mark.parametrize(
        ("agent", "pick_backend", "bg"),
        [(KAS, KAS, KAS), ("kiro", KIRO, KAS), ("kiro", KAS, None)],
        ids=["chats-chose-kas", "no-v3-verdict", "runtime-not-on-kas"],
    )
    def test_it_keeps_the_kiro_cli_launch_otherwise(self, monkeypatch, agent, pick_backend, bg):
        monkeypatch.setattr(extraction_backend, "kiro_cli_pick_backend", lambda: pick_backend)
        assert _get_acp_backend(_config(agent, "kiro"), sessions=_sessions(bg), pick_key=KEY) == (
            KIRO
        )


class TestTheModel:
    def test_a_pick_with_no_extraction_model_asks_for_no_pin(self, monkeypatch):
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: _config(KAS, CLAUDE))
        with patch("kiro_crew.agent.knowledge_agent_model", return_value="chat-model"):
            assert extraction_backend.worker_model(KEY) is None
            # The shared spec keeps the chat model.
            assert llm_pool_mod._knowledge_spec_model() == "chat-model"

    def test_a_set_extraction_model_still_applies(self, monkeypatch):
        config = _config(KAS, CLAUDE, extraction_model=" small-model ")
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        assert extraction_backend.worker_model(KEY) == "small-model"

    @pytest.mark.asyncio
    async def test_an_adapter_worker_gets_no_pin(self, monkeypatch):
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: _config(KAS, OPENCODE))
        monkeypatch.setattr(llm_pool_mod, "_knowledge_spec_model", lambda: "chat-model")
        with _real_client_without_io():
            worker = AcpWorker(acp_backend=OPENCODE, sandbox_mode="off", backend_key=KEY)
            await worker.start()
        assert worker._client._model == "auto"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pick", "extraction_model", "sent"),
        [("kiro", "", ["auto"]), ("kiro", "small-model", []), (None, "", [])],
        ids=["pick-no-model", "pick-and-model", "no-pick"],
    )
    async def test_a_kiro_cli_worker_switches_off_the_spec_model(
        self, monkeypatch, pick, extraction_model, sent
    ):
        config = _config(KAS, pick, extraction_model=extraction_model)
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        spec_model = extraction_model or "chat-model"
        monkeypatch.setattr(llm_pool_mod, "_knowledge_spec_model", lambda: spec_model)
        client = SimpleNamespace(set_model=AsyncMock(), available_models=lambda: [])
        await extraction_backend.align_spec_model(client, KEY)
        assert [c.args[0] for c in client.set_model.await_args_list] == sent

    @pytest.mark.asyncio
    async def test_an_account_without_auto_switches_to_a_served_model(self, monkeypatch):
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: _config(KAS, "kiro"))
        monkeypatch.setattr(llm_pool_mod, "_knowledge_spec_model", lambda: "chat-model")
        advertised = [{"modelId": "served-model"}, {"modelId": "chat-model"}]
        client = SimpleNamespace(set_model=AsyncMock(), available_models=lambda: advertised)
        await extraction_backend.align_spec_model(client, KEY)
        client.set_model.assert_awaited_once_with("served-model")

    @pytest.mark.asyncio
    async def test_a_refused_switch_keeps_the_running_worker(self, monkeypatch):
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: _config(KAS, "kiro"))
        monkeypatch.setattr(llm_pool_mod, "_knowledge_spec_model", lambda: "chat-model")
        client = SimpleNamespace(
            set_model=AsyncMock(side_effect=RuntimeError("not served")), available_models=lambda: []
        )
        await extraction_backend.align_spec_model(client, KEY)
        client.set_model.assert_awaited_once_with("auto")


class TestAKeyChange:
    """A change reaches a running pool at its next idle boundary, as a width change does."""

    @pytest.fixture
    def pool_env(self, monkeypatch):
        config = _config(KAS, None)
        built: list[str] = []

        class _Worker:
            def __init__(self, **kwargs: object) -> None:
                built.append(str(kwargs["acp_backend"]))
                self.alive = True

            async def start(self) -> None:
                return None

            async def shutdown(self) -> None:
                self.alive = False

            def is_alive(self) -> bool:
                return self.alive

        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        monkeypatch.setattr(llm_pool_mod, "AcpWorker", _Worker)
        return config, built

    @pytest.mark.asyncio
    async def test_without_an_idle_ttl_the_pool_recycles_once_idle(self, pool_env):
        config, built = pool_env
        config["knowledge"]["pool_idle_ttl_secs"] = 0
        pool = LLMPool(pool_size=1, backend_key=KEY)
        try:
            idx, _ = await pool.acquire()
            config["knowledge"][KEY] = CLAUDE
            await pool.reconfigure(config)
            assert pool._started, "an ingest in flight keeps its workers"
            before = set(llm_pool_mod._BACKGROUND_TASKS)
            pool.release(idx)
            # Wait for the recycle task release() scheduled, never another test's.
            await asyncio.gather(*(llm_pool_mod._BACKGROUND_TASKS - before))
            assert not pool._started
            await pool.acquire()
            assert built == [KIRO, CLAUDE]
        finally:
            await pool.shutdown()

    @pytest.mark.asyncio
    async def test_with_an_idle_ttl_the_next_scale_to_zero_applies_it(self, pool_env):
        config, built = pool_env
        config["knowledge"]["pool_idle_ttl_secs"] = 300
        pool = LLMPool(pool_size=1, backend_key=KEY)
        try:
            await pool.start()
            config["knowledge"][KEY] = CLAUDE
            await pool.reconfigure(config)
            assert pool._started and built == [KIRO]
            pool._idle_since = time.monotonic() - 301
            assert await pool._maybe_scale_to_zero()
            await pool.acquire()
            assert built == [KIRO, CLAUDE]
        finally:
            await pool.shutdown()


class TestTheSchemaValues:
    @pytest.mark.parametrize("bg", [None, CLAUDE, KAS], ids=["no-runtime", "claude", "kas"])
    def test_only_harnesses_the_pool_can_run_now(self, bg):
        # In the gateway KAS runs on the background runtime or on the pool's own process.
        assert extraction_backend.choices(_sessions(bg)) == [CLAUDE, KAS, "kiro", OPENCODE]

    def test_without_the_gateway_kas_is_not_offered(self):
        assert extraction_backend.choices(None) == [CLAUDE, "kiro", OPENCODE]

    def test_a_harness_the_sandbox_floor_refuses_is_not_offered(self, monkeypatch):
        monkeypatch.setattr(
            extraction_backend,
            "sandbox_floor_refusal",
            lambda backend, _mode: "refused" if backend == OPENCODE else "",
        )
        assert extraction_backend.choices(None) == [CLAUDE, "kiro"]

    @pytest.mark.parametrize(
        ("agent", "bg", "expected"),
        [
            (CLAUDE, None, "claude"),
            ("kiro", KAS, "kiro"),
            (KAS, KAS, "kas"),
            (CODEX, None, "kiro"),
            (None, None, "kiro"),
        ],
        ids=[
            "claude",
            "kiro-cli-while-chats-run-kas",
            "kas-runtime",
            "codex-falls-back",
            "kas-no-runtime",
        ],
    )
    def test_default_names_the_no_pick_harness_stored(self, monkeypatch, agent, bg, expected):
        # A stored pick does not move it: Default is what runs with the key empty.
        config = _config(agent, OPENCODE)
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        assert extraction_backend.default_choice(_sessions(bg)) == expected

    def test_default_names_nothing_where_the_pool_refuses(self, monkeypatch):
        # LTS: KAS without the background runtime is the named refusal, not Kiro CLI.
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        config = _config(KAS)
        monkeypatch.setattr(llm_pool_mod, "_read_config", lambda: config)
        assert extraction_backend.default_choice(_sessions(None)) is None

    @pytest.mark.parametrize(
        ("default", "carried"), [("kiro", {"defaultChoice": "kiro"}), (None, {})]
    )
    def test_the_schema_entry_gets_default_first(self, default, carried):
        entry = {"path": "knowledge.extraction_backend"}
        _supply_live_enum(entry, ["", CLAUDE], default)
        assert entry == {
            "path": "knowledge.extraction_backend",
            "enumValues": ["", CLAUDE],
            **carried,
        }
        other = {"path": "knowledge.extraction_model"}
        _supply_live_enum(other, ["", CLAUDE], default)
        assert other == {"path": "knowledge.extraction_model"}
