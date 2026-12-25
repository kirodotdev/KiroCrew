"""Per-task-kind roles: ``agent.role_models`` / ``agent.role_efforts`` ``subagent_<kind>``.

Covers: each kind is a sub-agent role of its own (the opt-in default changes
nothing, and there is no second map), the kind's role pin outranks the plain and
light sub-agent pins field by field and reaches the provider factory as those pins
do, the spawn surface (a caller names only a KIND, never a model or a level), the
Settings write gate, placement (a kind's pins are placed like any other pin), and
a run started again from its record keeping its kind.
"""

from __future__ import annotations

import inspect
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
    ROLE_MODEL_KEYS,
    TASK_KINDS,
    coerce_role_efforts,
    coerce_role_models,
    task_kind_role,
)
from kiro_crew.validation import SPAWN_RUN_SCHEMA, ValidationError, validate_tool_args

# Any well-formed ids: the tests pin PRECEDENCE, not a model. Nothing here
# names a real or a preferred model (model-selection.md).
KIND_MODEL = "kind-model"
GLOBAL_MODEL = "global-model"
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
    *,
    kind_models: dict | None = None,
    kind_efforts: dict | None = None,
) -> KiroCrewConfig:
    """A config with the plain sub-agent role pinned and the given kinds' roles."""
    cfg = _load_from_dict({"agents": {"seed": {}}, "default_agent": "seed"})
    cfg.agent.model = GLOBAL_MODEL
    cfg.agent.reasoning_effort = "medium"
    cfg.agent.role_models = coerce_role_models(
        {"subagent": ROLE_MODEL, **{f"subagent_{k}": v for k, v in (kind_models or {}).items()}}
    )
    cfg.agent.role_efforts = coerce_role_efforts(
        {"subagent": "low", **{f"subagent_{k}": v for k, v in (kind_efforts or {}).items()}}
    )
    cfg.agents = {"crew": KiroCrewAgentConfig(kiro_agent="kirocrew")}
    cfg.default_agent = "crew"
    return cfg


def _serve(monkeypatch: pytest.MonkeyPatch, cfg: KiroCrewConfig) -> None:
    from kiro_crew.config import load_memo

    monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))


def _manager():
    from kiro_crew.subagent import SubagentManager

    return SubagentManager(
        sessions=unittest.mock.MagicMock(),
        ctx_builder=unittest.mock.MagicMock(),
        is_yolo=lambda: True,
    )


def _plan(cfg: KiroCrewConfig, task_kind: str = "", model: str = "", *, start_backend=...):
    """The sharing plan through the manager, as a spawn reaches it: the plan's body
    runs on ``kiro_crew.subagent``'s globals, so a helper it reads unqualified that
    is not bound there raises ``NameError`` here."""
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(
        id="r1",
        task="t",
        agent="kirocrew",
        model=model,
        parent_session_key="dashboard:slot1",
        task_kind=task_kind,
    )
    backend = cfg.agent.acp_backend if start_backend is ... else start_backend
    return _manager()._sharing_plan(info, cfg=cfg, start_backend=backend)


# ── each kind is a sub-agent role ────────────────────────────────────────────
class TestTheKindRoles:
    def test_every_kind_is_a_role_key(self) -> None:
        for kind in TASK_KINDS:
            assert task_kind_role(kind) == f"subagent_{kind}"
            assert task_kind_role(kind) in ROLE_MODEL_KEYS

    def test_no_kind_or_an_unknown_one_names_no_role(self) -> None:
        for kind in ("", None, "cooking", "Coding", "light"):
            assert task_kind_role(kind) == ""

    def test_the_kinds_have_no_map_of_their_own(self) -> None:
        """One mechanism maps a kind of work to a model and an effort: the role
        maps. Neither the config nor the session ladder carries a second one."""
        agent = AgentConfig()
        assert not hasattr(agent, "task_kind_models")
        assert not hasattr(agent, "task_kind_efforts")
        assert "task_kind" not in inspect.signature(resolve_effective_model).parameters
        assert "task_kind" not in inspect.signature(KiroCrewConfig.acp_effective_model).parameters

    def test_the_default_pins_nothing(self) -> None:
        from kiro_crew.subagent_parts.model_choice import _kind_role_pins

        cfg = KiroCrewConfig(agent=AgentConfig())
        for kind in TASK_KINDS:
            assert _kind_role_pins(cfg, kind) == ("", "")

    def test_role_coercion_keeps_the_kind_roles_and_drops_the_rest(self) -> None:
        assert coerce_role_models({"subagent_coding": KIND_MODEL, "subagent_cooking": "x"}) == {
            "subagent_coding": KIND_MODEL
        }
        assert coerce_role_efforts({"subagent_review": "high", "subagent_writing": "turbo"}) == {
            "subagent_review": "high"
        }
        assert coerce_role_models({"subagent_research": "auto"}) == {}

    def test_round_trips_through_the_loader(self) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"seed": {}},
                "default_agent": "seed",
                "agent": {
                    "role_models": {"subagent_coding": KIND_MODEL, "subagent_bogus": "x"},
                    "role_efforts": {"subagent_coding": "low", "subagent_writing": "turbo"},
                },
            }
        )
        assert cfg.agent.role_models == {"subagent_coding": KIND_MODEL}
        assert cfg.agent.role_efforts == {"subagent_coding": "low"}


# ── the kind's role outranks the plain and light sub-agent roles ─────────────
@pytest.mark.usefixtures("close_subagent_managers")
class TestKindOutranksTheRolePin:
    """Every ``spawn_run`` child is a sub-agent, so the plain role pin
    (``subagent``) covers them all; a kind's role is the narrower one and wins, field
    by field. Only the caller's own pick outranks it."""

    def test_the_receipt_serves_the_kind_over_the_role_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.subagent_parts.model_choice import _spawn_effective_model

        _serve(monkeypatch, _cfg(kind_models={"coding": KIND_MODEL}))
        assert _spawn_effective_model("", "", task_kind="coding") == KIND_MODEL
        # The plain role pin still serves a spawn with no kind, or a kind left unpinned.
        assert _spawn_effective_model("", "") == ROLE_MODEL
        assert _spawn_effective_model("", "", task_kind="review") == ROLE_MODEL
        # The caller's own pick outranks both.
        assert _spawn_effective_model("picked", "", task_kind="coding") == "picked"

    def test_the_plan_takes_the_kind_pins_over_the_role_pins(self) -> None:
        cfg = _cfg(kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"})
        plan = _plan(cfg, task_kind="coding")
        assert (plan.eff_model, plan.eff_effort) == (KIND_MODEL, "high")
        unkinded = _plan(cfg)
        assert (unkinded.eff_model, unkinded.eff_effort) == (ROLE_MODEL, "low")
        assert _plan(cfg, task_kind="coding", model="picked").eff_model == "picked"

    def test_each_field_displaces_only_its_own_role_pin(self) -> None:
        effort_only = _plan(_cfg(kind_efforts={"coding": "high"}), "coding")
        assert (effort_only.eff_model, effort_only.eff_effort) == (ROLE_MODEL, "high")
        model_only = _plan(_cfg(kind_models={"coding": KIND_MODEL}), "coding")
        assert (model_only.eff_model, model_only.eff_effort) == (KIND_MODEL, "low")

    def test_a_kind_model_the_backend_cannot_serve_leaves_the_role_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.subagent_parts.model_choice import _kind_role_pins

        cfg = _cfg(kind_models={"coding": KIND_MODEL})
        monkeypatch.setattr(
            "kiro_crew.config.loader._model_scope_filter",
            lambda _cfg, _backend=None: lambda pin: "" if pin == KIND_MODEL else pin,
        )
        assert _kind_role_pins(cfg, "coding") == ("", "")
        assert _plan(cfg, task_kind="coding").eff_model == ROLE_MODEL

    def test_the_admission_probe_keeps_the_role_model(self) -> None:
        """With no resolved start backend there is nothing to judge the kind's
        model on, so the probe prices the plain role model; the kind's effort needs
        no backend and is taken."""
        cfg = _cfg(kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"})
        plan = _plan(cfg, task_kind="coding", start_backend=None)
        assert (plan.eff_model, plan.eff_effort) == (ROLE_MODEL, "high")

    @pytest.mark.asyncio
    async def test_the_plan_judges_the_kind_on_the_admitted_workers_backend(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
        from kiro_crew.mate_worker import MATE_WORKER_AGENT
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = _cfg(kind_models={"coding": KIND_MODEL})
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
        # The kind's model is served only on the worker's own backend.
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
        extra, plan = await start_kwargs(
            _manager()._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert plan.eff_model == KIND_MODEL
        assert extra["model"] == KIND_MODEL

    @pytest.mark.asyncio
    async def test_light_role_defaults_stay_below_each_applicable_kind_pin(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.dashboard.messaging_api.spawn import _light_tier_pins
        from kiro_crew.execution_context import execution_for_store

        cfg = _cfg(kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"})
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
        # A kind left unpinned leaves the light role to fill both.
        unpinned = await _light_tier_pins(
            {"light": True, "task_kind": "review"},
            "",
            "",
            named_elsewhere=False,
            execution=execution,
            backend=None,
        )
        assert unpinned[:2] == ("light-model", "low")

    @pytest.mark.asyncio
    async def test_the_kind_pins_reach_the_factory_as_the_spawns_own(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Like the plain role pin, the kind's pins are passed as the spawn's model
        and effort, so the factory, the session ladder and a session successor carry
        them without a kind of their own. The model is the requested side of the
        downgrade comparison."""
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import execution_for_store
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = _cfg(kind_models={"coding": KIND_MODEL}, kind_efforts={"coding": "high"})
        monkeypatch.setattr(load_memo, "memoized", lambda *_args, **_kwargs: cfg)
        info = SubagentInfo(
            id="kind-provenance",
            task="t",
            parent_session_key="dashboard:slot1",
            execution_context=execution_for_store(""),
            task_kind="coding",
        )
        extra, _ = await start_kwargs(
            _manager()._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert extra["model"] == KIND_MODEL
        assert extra["reasoning_effort_override"] == "high"
        assert "task_kind" not in extra
        assert info.requested_model == KIND_MODEL
        info.resolved_model = "served-default"
        assert info.served_model_downgrade == (f"model served-default (asked for {KIND_MODEL})")


# ── the spawn surface: a caller names a KIND, never a model ──────────────────
class TestSpawnSurface:
    def test_known_kinds_are_accepted(self) -> None:
        for kind in TASK_KINDS:
            got = validate_tool_args({"task": "x", "task_kind": kind}, SPAWN_RUN_SCHEMA)
            assert got["task_kind"] == kind

    def test_a_model_id_a_level_or_a_role_is_refused_as_a_kind(self) -> None:
        for bad in (KIND_MODEL, "high", "auto", "Coding", "subagent_coding", "light"):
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
    async def test_every_kind_role_is_an_editable_key(self) -> None:
        from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

        for kind in TASK_KINDS:
            assert f"agent.role_models.subagent_{kind}" in _EDITABLE_CONFIG
            assert f"agent.role_efforts.subagent_{kind}" in _EDITABLE_CONFIG
        # A kind outside the vocabulary has no key, so nothing can write it.
        assert "agent.role_models.subagent_cooking" not in _EDITABLE_CONFIG

    @pytest.mark.asyncio
    async def test_a_kind_role_nests_under_the_agent_role_maps(
        self, tmp_config, monkeypatch
    ) -> None:
        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda req, **_kw: None)
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda m, provider=None, **_kw: None,
        )
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.role_models.subagent_coding", KIND_MODEL)
            assert resp.status == 200, await resp.text()
            resp = await _patch(c, "agent.role_efforts.subagent_coding", "high")
            assert resp.status == 200, await resp.text()
        data = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert data["agent"]["role_models"] == {"subagent_coding": KIND_MODEL}
        assert data["agent"]["role_efforts"] == {"subagent_coding": "high"}
        assert data["agent"]["approval_mode"] == "auto"

    @pytest.mark.asyncio
    async def test_a_kind_role_accepts_an_advertised_bedrock_id_over_64_chars(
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
            resp = await _patch(c, "agent.role_models.subagent_coding", model_id)
            assert resp.status == 200, await resp.text()
        data = json.loads(tmp_config.read_text(encoding="utf-8"))
        assert data["agent"]["role_models"] == {"subagent_coding": model_id}

    @pytest.mark.asyncio
    async def test_unknown_effort_level_is_refused(self, tmp_config) -> None:
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.role_efforts.subagent_coding", "turbo")
            assert resp.status == 400
            assert "turbo" in await resp.text() or "must be one of" in await resp.text()

    @pytest.mark.asyncio
    async def test_unknown_model_is_refused_the_way_a_role_pin_is(
        self, tmp_config, monkeypatch
    ) -> None:
        """Same validator as the other role models: a well-formed id the account is
        not served fails visibly at write time."""
        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda req, **_kw: ["served-model"])
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_handlers._model_rejected_reason",
            lambda m, provider=None, **_kw: None,
        )
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.role_models.subagent_coding", "unserved-model")
            assert resp.status == 400
            assert "not available" in await resp.text()
            resp = await _patch(c, "agent.role_models.subagent_coding", "bad; rm -rf /")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unknown_kind_role_is_not_editable(self, tmp_config) -> None:
        async with TestClient(TestServer(_make_patch_app())) as c:
            resp = await _patch(c, "agent.role_models.subagent_cooking", KIND_MODEL)
            assert resp.status == 400

    def test_a_card_cannot_widen_through_a_kind_role(self) -> None:
        """Every editable path is classified for the change card; a kind's model or
        effort changes which model runs, never what an agent may do."""
        from kiro_crew.change_card_catalog_kinds import _CANNOT_WIDEN_SETTINGS

        for kind in TASK_KINDS:
            assert f"agent.role_models.subagent_{kind}" in _CANNOT_WIDEN_SETTINGS
            assert f"agent.role_efforts.subagent_{kind}" in _CANNOT_WIDEN_SETTINGS


# ── sub-agent placement: a kind's pins are placed like any pin ───────────────
@pytest.mark.usefixtures("close_subagent_managers")
class TestSubagentPlacement:
    def test_a_kind_effort_plans_a_dedicated_start(self) -> None:
        plan = _plan(_cfg(kind_efforts={"coding": "high"}), task_kind="coding")
        assert (plan.shared, plan.reason) == (False, "a reasoning-effort pin")

    @pytest.mark.asyncio
    async def test_start_kwargs_passes_an_off_loop_config_snapshot(self, monkeypatch) -> None:
        from kiro_crew.config import load_memo
        from kiro_crew.execution_context import execution_for_store
        from kiro_crew.subagent import SubagentInfo
        from kiro_crew.subagent_manager.turn_session import start_kwargs

        cfg = _cfg(kind_models={"coding": KIND_MODEL})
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
            _manager()._run_events,
            info,
            "template",
            SimpleNamespace(selection_name=""),
        )
        assert (plan.eff_model, plan.eff_effort) == ("caller-model", "high")
        assert extra["model"] == "caller-model"

    def test_the_run_record_carries_the_kind(self) -> None:
        from kiro_crew.subagent import SubagentInfo

        assert SubagentInfo(id="a1", task="x", task_kind="coding").task_kind == "coding"
        assert SubagentInfo(id="a1", task="x").task_kind == ""


# ── a run started again from a record keeps its kind ─────────────────────────
@pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")
class TestRestartedRunKeepsItsKind:
    """A path that starts a run again from an existing run's record carries the kind,
    as it carries the model, the effort and the backend: otherwise the second start
    loses the owner's pins for that kind's role."""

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
