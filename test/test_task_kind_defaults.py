"""Per-task-kind default model and reasoning effort (agent.task_kind_models /
agent.task_kind_efforts).

Covers: the opt-in default (empty map changes nothing), coercion of unknown
kinds and levels, the resolution order on the model ladder and the effort chain,
the spawn surface (a caller names only a KIND, never a model or a level), the
Settings write gate, and the sub-agent placement rule (an owner-pinned kind
starts its own process, like any other pin).
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import model_registry
from kiro_crew.config.loader import (
    AgentConfig,
    KiroCrewAgentConfig,
    KiroCrewConfig,
    resolve_effective_model,
)

# Post-split names are not re-exported by the frozen loader facade
# (test_config_module_boundaries pins that import block): reach the module.
from kiro_crew.config.sections import (
    TASK_KINDS,
    coerce_task_kind_efforts,
    coerce_task_kind_models,
)
from kiro_crew.session import _session_model
from kiro_crew.validation import SPAWN_RUN_SCHEMA, ValidationError, validate_tool_args

# Any well-formed ids: the tests pin PRECEDENCE, not a model. Nothing here
# names a real or a preferred model (model-selection.md).
KIND_MODEL = "kind-model"
GLOBAL_MODEL = "global-model"
TEMPLATE_MODEL = "template-model"
CREW_MODEL = "crew-model"
ROLE_MODEL = "role-model"


def _load_from_dict(data: object) -> KiroCrewConfig:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        tmp = Path(f.name)
    try:
        with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=tmp):
            return KiroCrewConfig.load()
    finally:
        tmp.unlink(missing_ok=True)


def _cfg(
    agents: dict,
    global_model: str = "",
    *,
    kind_models: dict | None = None,
    kind_efforts: dict | None = None,
    global_effort: str = "",
) -> KiroCrewConfig:
    cfg = _load_from_dict({"agents": {"seed": {}}, "default_agent": "seed"})
    cfg.agent.model = global_model
    cfg.agent.reasoning_effort = global_effort
    cfg.agent.task_kind_models = coerce_task_kind_models(kind_models or {})
    cfg.agent.task_kind_efforts = coerce_task_kind_efforts(kind_efforts or {})
    cfg.agents = {n: KiroCrewAgentConfig(**a) for n, a in agents.items()}
    cfg.default_agent = next(iter(agents))
    return cfg


@pytest.fixture
def specs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A kiro agent spec dir with one template that pins its own model."""
    d = tmp_path / "agents"
    d.mkdir()
    (d / "pinned.json").write_text(
        json.dumps({"name": "pinned", "model": TEMPLATE_MODEL}), encoding="utf-8"
    )
    (d / "unpinned.json").write_text(json.dumps({"name": "unpinned"}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.kiro_agents_dir", lambda: d)
    return d


# ── coercion and the opt-in default ──────────────────────────────────────────
class TestCoercion:
    def test_default_is_empty(self) -> None:
        """OPT-IN PIN: a fresh config pins nothing for any kind."""
        agent = AgentConfig()
        assert agent.task_kind_models == {}
        assert agent.task_kind_efforts == {}
        for kind in TASK_KINDS:
            assert agent.task_kind_model(kind) == ""
            assert agent.task_kind_effort(kind) == ""

    def test_unknown_kind_is_dropped(self) -> None:
        assert coerce_task_kind_models({"coding": KIND_MODEL, "cooking": KIND_MODEL}) == {
            "coding": KIND_MODEL
        }
        assert coerce_task_kind_efforts({"review": "high", "cooking": "high"}) == {"review": "high"}

    def test_auto_and_junk_mean_unset(self) -> None:
        assert coerce_task_kind_models({"coding": "auto", "research": 7, "writing": ""}) == {}
        assert coerce_task_kind_efforts({"coding": "", "research": None}) == {}

    def test_unknown_effort_level_is_dropped_on_load(self) -> None:
        """The file-load path degrades; the Settings API refuses (below)."""
        assert coerce_task_kind_efforts({"coding": "turbo"}) == {}

    def test_readers_coerce_a_directly_built_config(self) -> None:
        agent = AgentConfig(
            task_kind_models={"coding": KIND_MODEL, "nope": "x", "writing": "auto"},
            task_kind_efforts={"coding": "high", "writing": "turbo"},
        )
        assert agent.task_kind_model("coding") == KIND_MODEL
        assert agent.task_kind_model("nope") == ""
        assert agent.task_kind_model("writing") == ""
        assert agent.task_kind_effort("coding") == "high"
        assert agent.task_kind_effort("writing") == ""

    def test_unknown_or_empty_kind_resolves_unset(self) -> None:
        agent = AgentConfig(task_kind_models={"coding": KIND_MODEL})
        assert agent.task_kind_model("") == ""
        assert agent.task_kind_model(None) == ""
        assert agent.task_kind_model("cooking") == ""

    def test_round_trips_through_the_loader(self) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"seed": {}},
                "default_agent": "seed",
                "agent": {
                    "task_kind_models": {"coding": KIND_MODEL, "bogus": "x"},
                    "task_kind_efforts": {"coding": "low", "writing": "turbo"},
                },
            }
        )
        assert cfg.agent.task_kind_models == {"coding": KIND_MODEL}
        assert cfg.agent.task_kind_efforts == {"coding": "low"}


# ── model resolution order ───────────────────────────────────────────────────
class TestModelPrecedence:
    def test_no_kind_named_changes_nothing(self, specs_dir: Path) -> None:
        """A pinned kind is inert for a session that names no kind."""
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert resolve_effective_model(cfg, "crew") == GLOBAL_MODEL
        assert _session_model(cfg, "unpinned", crew_agent="") == GLOBAL_MODEL

    def test_unpinned_kind_falls_to_the_global(self, specs_dir: Path) -> None:
        cfg = _cfg({"crew": {"kiro_agent": "unpinned"}}, GLOBAL_MODEL)
        assert resolve_effective_model(cfg, "crew", task_kind="coding") == GLOBAL_MODEL

    def test_kind_outranks_the_global(self, specs_dir: Path) -> None:
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert resolve_effective_model(cfg, "crew", task_kind="coding") == KIND_MODEL
        assert _session_model(cfg, "unpinned", crew_agent="", task_kind="coding") == KIND_MODEL

    def test_other_kind_does_not_apply(self, specs_dir: Path) -> None:
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert resolve_effective_model(cfg, "crew", task_kind="writing") == GLOBAL_MODEL

    def test_kind_outranks_the_template_pin(self, specs_dir: Path) -> None:
        """The kind outranks the sub-agent role pin, which outranks a spec pin."""
        cfg = _cfg(
            {"crew": {"kiro_agent": "pinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert resolve_effective_model(cfg, "crew", task_kind="coding") == KIND_MODEL
        assert resolve_effective_model(cfg, "crew") == TEMPLATE_MODEL

    def test_kind_outranks_the_crew_pin(self, specs_dir: Path) -> None:
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned", "model": CREW_MODEL}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert resolve_effective_model(cfg, "crew", task_kind="coding") == KIND_MODEL
        assert _session_model(cfg, "crew", task_kind="coding") == KIND_MODEL
        assert _session_model(cfg, "crew") == CREW_MODEL

    def test_factory_selection_agrees_with_the_ladder(self, specs_dir: Path) -> None:
        """``acp_effective_model`` is what the factory keys its effort gate on; it
        must place the kind where the ladder does: over a template pin and the
        global, under the caller's own pick."""
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
        )
        assert cfg.acp_effective_model("unpinned", None, task_kind="coding") == KIND_MODEL
        assert cfg.acp_effective_model("pinned", None, task_kind="coding") == KIND_MODEL
        assert cfg.acp_effective_model("pinned", None) == TEMPLATE_MODEL
        assert cfg.acp_effective_model("unpinned", None) == GLOBAL_MODEL
        # An explicit caller pick (the session's own model) outranks every tier.
        assert cfg.acp_effective_model("unpinned", "picked", task_kind="coding") == "picked"


# ── effort resolution order ──────────────────────────────────────────────────
class TestEffortPrecedence:
    def test_no_kind_or_unpinned_kind_inherits_the_chat_default(self) -> None:
        cfg = _cfg({"crew": {"kiro_agent": "kirocrew"}}, global_effort="low")
        assert cfg.resolve_session_effort("crew") == "low"
        assert cfg.resolve_session_effort("crew", task_kind="coding") == "low"

    def test_kind_outranks_the_chat_default(self) -> None:
        cfg = _cfg(
            {"crew": {"kiro_agent": "kirocrew"}},
            global_effort="low",
            kind_efforts={"coding": "high"},
        )
        assert cfg.resolve_session_effort("crew", task_kind="coding") == "high"
        assert cfg.resolve_session_effort("crew", task_kind="review") == "low"
        assert cfg.resolve_session_effort("crew") == "low"

    def test_kind_outranks_the_crew_pin(self) -> None:
        cfg = _cfg(
            {"crew": {"kiro_agent": "kirocrew", "reasoning_effort": "medium"}},
            global_effort="low",
            kind_efforts={"coding": "high"},
        )
        assert cfg.resolve_session_effort("crew", task_kind="coding") == "high"
        assert cfg.resolve_session_effort("crew", task_kind="review") == "medium"

    def test_either_field_may_be_omitted(self, specs_dir: Path) -> None:
        """A kind with only an effort leaves the model to the next tier, and the
        other way round."""
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_efforts={"coding": "high"},
            global_effort="low",
        )
        assert resolve_effective_model(cfg, "crew", task_kind="coding") == GLOBAL_MODEL
        assert cfg.resolve_session_effort("crew", task_kind="coding") == "high"
        cfg2 = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models={"coding": KIND_MODEL},
            global_effort="low",
        )
        assert resolve_effective_model(cfg2, "crew", task_kind="coding") == KIND_MODEL
        assert cfg2.resolve_session_effort("crew", task_kind="coding") == "low"


# ── the kind outranks the sub-agent role pin ─────────────────────────────────
@pytest.mark.usefixtures("close_subagent_managers")
class TestKindOutranksTheRolePin:
    """Every ``spawn_run`` child is a sub-agent, so the role pin
    (``agent.role_models.subagent`` / ``role_efforts.subagent``) covers them all; a
    kind is the narrower choice and wins. Only the caller's own pick outranks it."""

    @staticmethod
    def _role_and_kind_cfg(
        *, kind_models: dict | None = None, kind_efforts: dict | None = None
    ) -> KiroCrewConfig:
        cfg = _cfg(
            {"crew": {"kiro_agent": "unpinned"}},
            GLOBAL_MODEL,
            kind_models=kind_models,
            kind_efforts=kind_efforts,
            global_effort="medium",
        )
        cfg.agent.role_models = {"subagent": ROLE_MODEL}
        cfg.agent.role_efforts = {"subagent": "low"}
        return cfg

    @staticmethod
    def _serve(monkeypatch: pytest.MonkeyPatch, cfg: KiroCrewConfig) -> None:
        from kiro_crew.config import load_memo

        monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))

    @staticmethod
    def _plan(cfg: KiroCrewConfig, task_kind: str = "", model: str = ""):
        from kiro_crew.subagent import SubagentInfo

        manager = TestSubagentPlacement._manager()
        info = SubagentInfo(
            id="r1",
            task="t",
            agent="kirocrew",
            model=model,
            parent_session_key="dashboard:slot1",
            task_kind=task_kind,
        )
        return manager._sharing_plan(info, cfg=cfg, start_backend=cfg.agent.acp_backend)

    def test_the_receipt_serves_the_kind_over_the_role_pin(
        self, specs_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.subagent_parts.model_choice import _spawn_effective_model

        cfg = self._role_and_kind_cfg(kind_models={"coding": KIND_MODEL})
        self._serve(monkeypatch, cfg)
        assert _spawn_effective_model("", "", task_kind="coding") == KIND_MODEL
        # The role pin still serves a spawn with no kind, or a kind left unpinned.
        assert _spawn_effective_model("", "") == ROLE_MODEL
        assert _spawn_effective_model("", "", task_kind="review") == ROLE_MODEL
        # The caller's own pick outranks both.
        assert _spawn_effective_model("picked", "", task_kind="coding") == "picked"

    def test_the_plan_drops_the_role_pins_a_kind_displaces(self) -> None:
        cfg = self._role_and_kind_cfg(
            kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"}
        )
        plan = self._plan(cfg, task_kind="coding")
        assert (plan.eff_model, plan.eff_effort) == ("", "")
        assert cfg.resolve_session_effort("kirocrew", task_kind="coding") == "high"
        unkinded = self._plan(cfg)
        assert (unkinded.eff_model, unkinded.eff_effort) == (ROLE_MODEL, "low")
        assert self._plan(cfg, task_kind="coding", model="picked").eff_model == "picked"

    def test_each_field_displaces_only_its_own_role_pin(self) -> None:
        effort_only = self._plan(self._role_and_kind_cfg(kind_efforts={"coding": "high"}), "coding")
        assert (effort_only.eff_model, effort_only.eff_effort) == (ROLE_MODEL, "")
        model_only = self._plan(
            self._role_and_kind_cfg(kind_models={"coding": KIND_MODEL}), "coding"
        )
        assert (model_only.eff_model, model_only.eff_effort) == ("", "low")

    def test_a_kind_model_the_backend_cannot_serve_leaves_the_role_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.subagent_parts.model_choice import _kind_displaces_role_pins

        cfg = self._role_and_kind_cfg(kind_models={"coding": KIND_MODEL})
        monkeypatch.setattr(
            "kiro_crew.config.loader._model_scope_filter",
            lambda _cfg, _backend=None: lambda pin: "" if pin == KIND_MODEL else pin,
        )
        assert _kind_displaces_role_pins(cfg, "coding") == (False, False)
        assert self._plan(cfg, task_kind="coding").eff_model == ROLE_MODEL

    @pytest.mark.asyncio
    async def test_the_plan_judges_the_kind_on_the_admitted_workers_backend(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
        from kiro_crew.mate_worker import MATE_WORKER_AGENT
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = self._role_and_kind_cfg(kind_models={"coding": KIND_MODEL})
        cfg.agent.acp_backend = "kas"
        monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)
        loop_thread = threading.get_ident()
        execution_context = ExecutionContext(
            "alpha",
            MemoryStoreRef("member-alpha", "alpha"),
            "template",
            MATE_WORKER_AGENT,
        )

        def _start_backend(config, execution, backend):
            assert threading.get_ident() != loop_thread
            assert (config, execution, backend) == (cfg, execution_context, None)
            return "claude"

        monkeypatch.setattr("kiro_crew.mate_worker.subagent_start_backend", _start_backend)
        monkeypatch.setattr(
            "kiro_crew.config.loader._model_scope_filter",
            lambda _cfg, backend=None: lambda pin: (
                pin if pin != KIND_MODEL or backend == "claude" else ""
            ),
        )
        info = SubagentInfo(
            id="actual-backend",
            task="t",
            parent_session_key="dashboard:slot1",
            execution_context=execution_context,
            task_kind="coding",
        )
        _, plan = await start_kwargs(
            TestSubagentPlacement._manager()._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert plan.eff_model == ""

    @pytest.mark.asyncio
    async def test_light_role_defaults_stay_below_each_applicable_kind_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.messaging_api.spawn import _light_tier_pins
        from kiro_crew.execution_context import execution_for_store

        cfg = self._role_and_kind_cfg(
            kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"}
        )
        cfg.agent.subagent_light_tier = True
        cfg.agent.role_models["subagent_light"] = "light-model"
        cfg.agent.role_efforts["subagent_light"] = "low"
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
        execution = execution_for_store("")

        selected = await _light_tier_pins(
            {"light": True, "task_kind": "coding"},
            "",
            "",
            named_elsewhere=False,
            execution=execution,
            backend=None,
        )
        assert selected[:4] == ("", "", "", "")
        explicit = await _light_tier_pins(
            {"light": True, "task_kind": "coding"},
            "caller-model",
            "max",
            named_elsewhere=False,
            execution=execution,
            backend=None,
        )
        assert explicit[:2] == ("caller-model", "max")

    @pytest.mark.asyncio
    async def test_an_applicable_kind_model_is_requested_model_provenance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import execution_for_store
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = self._role_and_kind_cfg(kind_models={"coding": KIND_MODEL})
        monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)
        info = SubagentInfo(
            id="kind-provenance",
            task="t",
            parent_session_key="dashboard:slot1",
            execution_context=execution_for_store(""),
            task_kind="coding",
        )
        extra, _ = await start_kwargs(
            TestSubagentPlacement._manager()._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert info.requested_model == KIND_MODEL
        assert "model" not in extra
        info.resolved_model = "served-default"
        assert info.served_model_downgrade == (f"model served-default (asked for {KIND_MODEL})")


# ── the spawn surface: a caller names a KIND, never a model ──────────────────
class TestSpawnSurface:
    def test_known_kinds_are_accepted(self) -> None:
        for kind in TASK_KINDS:
            got = validate_tool_args({"task": "x", "task_kind": kind}, SPAWN_RUN_SCHEMA)
            assert got["task_kind"] == kind

    def test_a_model_id_or_a_level_is_refused_as_a_kind(self) -> None:
        for bad in (KIND_MODEL, "high", "auto", "Coding"):
            with pytest.raises(ValidationError):
                validate_tool_args({"task": "x", "task_kind": bad}, SPAWN_RUN_SCHEMA)

    def test_per_task_override_takes_only_a_known_kind(self) -> None:
        got = validate_tool_args(
            {"tasks": [{"task": "x", "task_kind": "review"}]}, SPAWN_RUN_SCHEMA
        )
        assert got["tasks"][0]["task_kind"] == "review"
        with pytest.raises(ValidationError):
            validate_tool_args({"tasks": [{"task": "x", "task_kind": "x"}]}, SPAWN_RUN_SCHEMA)

    def test_spawn_run_forwards_the_kind_and_a_per_task_override(self, monkeypatch) -> None:
        from kiro_crew import mcp_core
        from kiro_crew.mcp_shared_calls import DeferredTool, drive_deferred
        from kiro_crew.mcp_tools.spawn import spawn_run

        posted: list[dict] = []

        def fake_post(path, body, **_kw):
            posted.append(body)
            return {"id": f"a{len(posted)}", "status": "spawned", "parent_work_supported": False}

        monkeypatch.setattr(mcp_core, "_post", fake_post)
        out = spawn_run(
            "spawn_run",
            {
                "tasks": ["one", {"task": "two", "task_kind": "review"}],
                "task_kind": "coding",
            },
        )
        if isinstance(out, DeferredTool):
            drive_deferred(out)
        assert [b.get("task_kind") for b in posted] == ["coding", "review"], posted
        # Nothing on the wire carries a model or a level the caller did not name.
        assert all("model" not in b and "reasoning_effort" not in b for b in posted)


# ── the Settings write gate ──────────────────────────────────────────────────
def _make_patch_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    @web.middleware
    async def _owner(request, handler):
        request["user"] = "local-app"
        request["app"] = ""
        state = request.app.get("state")
        if state is not None:
            state.owner_id = ""
        return await handler(request)

    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    return app


@pytest.fixture
def tmp_config(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "agents": {"kirocrew": {"kiro_agent": "kirocrew"}},
                "default_agent": "kirocrew",
                "agent": {"approval_mode": "auto"},
                "auto_update": False,
            }
        ),
        encoding="utf-8",
    )
    with unittest.mock.patch("kiro_crew.config.loader.config_path", return_value=cfg_path):
        yield cfg_path


async def _patch(client, path, value):
    return await client.patch("/api/config/kirocrew", json={"path": path, "value": value})


class TestSettingsWriteGate:
    @pytest.mark.asyncio
    async def test_every_kind_is_an_editable_key(self) -> None:
        from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

        for kind in TASK_KINDS:
            assert f"agent.task_kind_models.{kind}" in _EDITABLE_CONFIG
            assert f"agent.task_kind_efforts.{kind}" in _EDITABLE_CONFIG
        # A kind outside the vocabulary has no key, so nothing can write it.
        assert "agent.task_kind_models.cooking" not in _EDITABLE_CONFIG

    @pytest.mark.asyncio
    async def test_kind_model_nests_under_the_agent_section(self, tmp_config, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda req, **_kw: None)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda m, provider=None, **_kw: None,
        )
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.task_kind_models.coding", KIND_MODEL)
            assert resp.status == 200, await resp.text()
            resp = await _patch(c, "agent.task_kind_efforts.coding", "high")
            assert resp.status == 200, await resp.text()
        data = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert data["agent"]["task_kind_models"] == {"coding": KIND_MODEL}
        assert data["agent"]["task_kind_efforts"] == {"coding": "high"}
        assert data["agent"]["approval_mode"] == "auto"

    @pytest.mark.asyncio
    async def test_kind_model_accepts_an_advertised_bedrock_id_over_64_chars(
        self, tmp_config, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core

        model_id = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/" + "model" * 20
        assert 64 < len(model_id) <= model_registry.ADVERTISED_MODEL_ID_MAX_CHARS
        monkeypatch.setattr(core, "_active_advertised_ids", lambda req, **_kw: [model_id])
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda m, provider=None, **_kw: None,
        )
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.task_kind_models.coding", model_id)
            assert resp.status == 200, await resp.text()
        data = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert data["agent"]["task_kind_models"] == {"coding": model_id}

    @pytest.mark.asyncio
    async def test_unknown_effort_level_is_refused(self, tmp_config) -> None:
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.task_kind_efforts.coding", "turbo")
            assert resp.status == 400
            assert "turbo" in await resp.text() or "must be one of" in await resp.text()

    @pytest.mark.asyncio
    async def test_unknown_model_is_refused_the_way_a_role_pin_is(
        self, tmp_config, monkeypatch
    ) -> None:
        """Same validator as ``agent.role_models.*``: a well-formed id the account
        is not served fails visibly at write time."""
        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda req, **_kw: ["served-model"])
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda m, provider=None, **_kw: None,
        )
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.task_kind_models.coding", "unserved-model")
            assert resp.status == 400
            assert "not available" in await resp.text()
            resp = await _patch(c, "agent.task_kind_models.coding", "bad; rm -rf /")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unknown_kind_is_not_editable(self, tmp_config) -> None:
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.task_kind_models.cooking", KIND_MODEL)
            assert resp.status == 400

    def test_a_card_cannot_widen_through_a_kind(self) -> None:
        """Every editable path is classified for the change card; a kind's
        model or effort changes which model runs, never what an agent may do."""
        from kiro_crew.change_card_catalog_kinds import _CANNOT_WIDEN_SETTINGS

        for kind in TASK_KINDS:
            assert f"agent.task_kind_models.{kind}" in _CANNOT_WIDEN_SETTINGS
            assert f"agent.task_kind_efforts.{kind}" in _CANNOT_WIDEN_SETTINGS


# ── sub-agent placement: an owner-pinned kind is a pin ───────────────────────
class TestSubagentPlacement:
    @staticmethod
    def _manager():
        from kiro_crew.subagent import SubagentManager

        return SubagentManager(
            sessions=unittest.mock.MagicMock(),
            ctx_builder=unittest.mock.MagicMock(),
            is_yolo=lambda: True,
        )

    @pytest.mark.usefixtures("close_subagent_managers")
    def test_pinned_kind_rules_out_the_shared_runtime(self) -> None:
        pinned = self._manager()._run_events._task_kind_pinned
        cfg = KiroCrewConfig(agent=AgentConfig(task_kind_efforts={"coding": "high"}))
        assert pinned("coding", cfg) is True
        assert pinned("writing", cfg) is False
        cfg2 = KiroCrewConfig(agent=AgentConfig(task_kind_models={"review": KIND_MODEL}))
        assert pinned("review", cfg2) is True
        assert pinned("review", KiroCrewConfig(agent=AgentConfig())) is False

    @pytest.mark.usefixtures("close_subagent_managers")
    def test_a_spawn_naming_a_pinned_kind_plans_a_dedicated_start(self) -> None:
        """Through the manager's ``_sharing_plan``, as a spawn reaches it: the plan's body
        runs on ``kiro_crew.subagent``'s globals, so a helper it reads unqualified that
        is not bound there raises ``NameError`` here."""
        from kiro_crew.subagent import SubagentInfo

        cfg = KiroCrewConfig(agent=AgentConfig(task_kind_models={"coding": KIND_MODEL}))
        info = SubagentInfo(
            id="k1",
            task="t",
            agent="kirocrew",
            parent_session_key="dashboard:slot1",
            task_kind="coding",
        )
        plan = self._manager()._sharing_plan(info, cfg=cfg)
        assert (plan.shared, plan.reason) == (False, "the owner's default for 'coding' work")

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("close_subagent_managers")
    async def test_start_kwargs_passes_an_off_loop_config_snapshot(self, monkeypatch) -> None:
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import execution_for_store
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = KiroCrewConfig(agent=AgentConfig(task_kind_models={"coding": KIND_MODEL}))
        manager = self._manager()
        execution_context = execution_for_store("")
        monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)

        def _blocking_load(_cls):
            raise AssertionError("the sharing helper loaded config on the event loop")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_blocking_load))
        info = SubagentInfo(
            id="k2",
            task="t",
            model="caller-model",
            reasoning_effort="high",
            parent_session_key="dashboard:slot1",
            execution_context=execution_context,
            task_kind="coding",
        )
        extra, plan = await start_kwargs(
            manager._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert plan.eff_model == "caller-model"
        assert plan.eff_effort == "high"
        assert extra["task_kind"] == "coding"

    def test_the_run_record_carries_the_kind(self) -> None:
        from kiro_crew.subagent import SubagentInfo

        assert SubagentInfo(id="a1", task="x", task_kind="coding").task_kind == "coding"
        assert SubagentInfo(id="a1", task="x").task_kind == ""


# ── a run started again from a record keeps its kind ─────────────────────────
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
class TestRestartedRunKeepsItsKind:
    """A path that starts a run again from an existing run's record carries the kind,
    as it carries the model, the effort and the backend: otherwise the second start
    loses the owner's per-kind defaults and may share the parent's runtime."""

    @staticmethod
    def _manager():
        from kiro_crew.subagent import SubagentManager

        sessions = unittest.mock.MagicMock()
        sessions.get_pid.return_value = None
        sessions.get_approval_policy.return_value = "auto"
        sessions.get_agent.return_value = ""
        sessions.get_agent_selection.return_value = ("template", "")
        sessions.has_session.return_value = True
        sessions.reset = unittest.mock.AsyncMock()
        ctx = unittest.mock.MagicMock()
        ctx.hooks.auto_approve_subagent_spawn = True
        return SubagentManager(sessions=sessions, ctx_builder=ctx)

    async def _retry(self, **fields):
        """Retry a failed run built with *fields*: the spawn's kwargs and the new run."""
        from kiro_crew.dashboard.handlers.messaging import api_spawn_retry
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
        from kiro_crew.subagent import SubagentInfo

        mgr = self._manager()
        mgr._run = unittest.mock.AsyncMock()  # type: ignore[method-assign]
        mgr._agents["a1"] = SubagentInfo(
            id="a1",
            task="t",
            _raw_task="t",
            parent_session_key="dash:1",
            done=True,
            error="boom",
            execution_context=ExecutionContext(None, MemoryStoreRef("default"), "template", "k"),
            **fields,
        )
        seen: list[dict] = []
        real = mgr.spawn_async

        async def spy(task, **kwargs):
            seen.append(kwargs)
            return await real(task, **kwargs)

        mgr.spawn_async = spy  # type: ignore[method-assign]
        request = unittest.mock.MagicMock()
        request.app = {"state": SimpleNamespace(subagents=mgr)}
        request.headers = {}
        request.match_info = {"agent_id": "a1"}
        resp = await api_spawn_retry(request)
        assert resp.status == 200, resp.text
        return seen[0], mgr.get(json.loads(resp.text)["id"])

    @pytest.mark.asyncio
    async def test_a_dashboard_retry_of_a_failed_run_keeps_its_kind(self) -> None:
        kwargs, retried = await self._retry(task_kind="coding")
        assert kwargs["task_kind"] == "coding"
        assert retried.id != "a1" and retried.task_kind == "coding"

    @pytest.mark.asyncio
    async def test_the_control_a_retry_of_a_run_with_no_kind_names_none(self) -> None:
        kwargs, retried = await self._retry()
        assert "task_kind" not in kwargs
        assert retried.task_kind == ""

    def test_a_queued_spawn_drains_as_its_kind(self) -> None:
        mgr = self._manager()
        mgr._should_stagger_queue = unittest.mock.MagicMock(  # type: ignore[method-assign]
            return_value=(True, False)
        )
        info = mgr.spawn("fix the bug", task_kind="coding")
        assert info is not None and info.queued is True
        assert mgr._queue[0]["task_kind"] == "coding"
        captured: dict[str, object] = {}
        mgr.spawn = lambda **kwargs: captured.update(kwargs)  # type: ignore[method-assign]
        mgr._max_concurrent = 4
        mgr._running_count = 0
        mgr._spawn_stagger_secs = 0.0
        mgr._drain_queue()
        assert captured["task_kind"] == "coding"
