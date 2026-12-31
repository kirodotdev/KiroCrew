"""Per-agent default model: storage, precedence, and normalization.

Stored per Kiro Crew agent (``agents.<name>.model``), not on the spec files under
``~/.kiro/agents``: several agents can bind one spec, and installs regenerate them.

Precedence under test, highest first:
  1. the Kiro Crew agent's own ``model``
  2. the bound kiro agent's pinned ``model`` (not for the built-in "kirocrew")
  3. the global ``agent.model``
  4. the installed agent file / bundled defaults
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest.mock
from pathlib import Path

import pytest

from kiro_crew.config.loader import (
    KiroCrewAgentConfig,
    KiroCrewConfig,
    normalize_agent_model,
    resolve_agent_bindings,
    resolve_effective_model,
)
from kiro_crew.memory_stores import provision_member_memory
from kiro_crew.session import _session_model


def _load_from_dict(data: object) -> KiroCrewConfig:
    """Write *data* to a temp config file and load via KiroCrewConfig.load()."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        tmp = Path(f.name)
    try:
        with unittest.mock.patch(
            "kiro_crew.config.loader.config_path",
            return_value=tmp,
        ):
            return KiroCrewConfig.load()
    finally:
        tmp.unlink(missing_ok=True)


class TestNormalizeAgentModel:
    """ "auto" and "" are the same "inherit" state and must store identically."""

    @pytest.mark.parametrize(
        ("raw", "want"),
        [
            ("", ""),
            (None, ""),
            ("auto", ""),
            ("  auto  ", ""),
            ("claude-opus-5", "claude-opus-5"),
            ("  claude-opus-5  ", "claude-opus-5"),
        ],
    )
    def test_normalization(self, raw: str | None, want: str) -> None:
        assert normalize_agent_model(raw) == want

    def test_auto_never_survives_as_a_pin(self) -> None:
        """A pin of "auto" would shadow the tier below it instead of deferring."""
        assert normalize_agent_model("auto") == ""

    @pytest.mark.parametrize("bad", [123, 1.5, True, [], {}, object()])
    def test_non_string_is_treated_as_no_pin(self, bad: object) -> None:
        """config.json is hand-editable, so a non-string must not reach .strip().

        Otherwise ``model: 123`` raises AttributeError, an HTTP 500 from
        /api/agents/resolved-model.
        """
        assert normalize_agent_model(bad) == ""


class TestNonStringModelInConfig:
    """A malformed model in config.json is dropped at load, not carried."""

    @pytest.mark.parametrize("bad", [123, 1.5, [], {}, None])
    def test_non_string_model_loads_as_inherit(self, bad: object) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "kirocrew", "model": bad}},
                "default_agent": "oncall",
            }
        )
        assert cfg.agents["oncall"].model == ""

    def test_resolution_survives_a_non_string_model(self) -> None:
        """The end-to-end path load -> resolve raises no exception."""
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "kirocrew", "model": 123}},
                "default_agent": "oncall",
            }
        )
        provision_member_memory(cfg, "oncall")
        assert resolve_agent_bindings(cfg, "oncall").model == ""
        # Must not raise; falls through to the tiers below.
        assert isinstance(resolve_effective_model(cfg, "oncall"), str)


class TestApiDoesNotStringifyModels:
    """The CRUD handlers must not coerce a non-string body value into an id.

    A ``str()`` wrapper would turn ``{"model": 123}`` into the id ``"123"``; the raw
    value lets ``normalize_agent_model`` map it to "" (inherit).
    """

    @staticmethod
    def _handler_source() -> str:
        """The agents handlers' source: the facade and every owner it composes.

        The CRUD handlers live in ``dashboard/agent_admin`` and run on the facade's
        globals, so the fence reads the owners as part of ``handlers.agents``.
        """
        import inspect

        from kiro_crew.dashboard import agent_admin
        from kiro_crew.dashboard.handlers import agents as agents_mod

        owners = sorted(Path(agent_admin.__file__).parent.glob("[!_]*.py"))
        return "\n".join(
            [inspect.getsource(agents_mod), *(p.read_text(encoding="utf-8") for p in owners)]
        )

    def test_no_str_coercion_around_the_normalizer(self) -> None:
        """Structural guard: str() must not wrap a normalize_agent_model arg."""
        src = self._handler_source()
        assert src.count("normalize_agent_model(") >= 3
        assert "normalize_agent_model(str(" not in src

    @pytest.mark.parametrize("bad", [123, 1.5, [], {}, None, True])
    def test_non_string_body_value_becomes_inherit(self, bad: object) -> None:
        assert normalize_agent_model(bad) == ""

    def test_a_stringified_number_would_have_been_persisted(self) -> None:
        """Pins the exact failure mode: str() made the bad value survive."""
        assert normalize_agent_model(str(123 or "")) == "123"
        assert normalize_agent_model(123) == ""


class TestPerAgentModelStorage:
    """The field round-trips through config.json and reaches ResolvedBindings."""

    @pytest.mark.parametrize(
        ("stored", "want"),
        [
            pytest.param("claude-opus-5", "claude-opus-5", id="test_model_parsed_from_config"),
            pytest.param(None, "", id="test_null_model_coerces_to_empty_string"),
        ],
    )
    def test_model_loads_from_config(self, stored: str | None, want: str) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "kirocrew", "model": stored}},
                "default_agent": "oncall",
            }
        )
        assert cfg.agents["oncall"].model == want

    def test_model_defaults_to_inherit_when_absent(self) -> None:
        """An agent written before this field exists must inherit, not break."""
        cfg = _load_from_dict(
            {"agents": {"oncall": {"kiro_agent": "kirocrew"}}, "default_agent": "oncall"}
        )
        assert cfg.agents["oncall"].model == ""

    def test_model_survives_save_round_trip(self) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "kirocrew", "model": "claude-opus-5"}},
                "default_agent": "oncall",
            }
        )
        assert cfg.to_dict()["agents"]["oncall"]["model"] == "claude-opus-5"

    @pytest.mark.parametrize(
        ("stored", "want"),
        [
            pytest.param(
                "claude-opus-5", "claude-opus-5", id="test_bindings_expose_the_agent_model"
            ),
            # "auto" stored by an older write must still read as inherit.
            pytest.param("auto", "", id="test_bindings_normalize_an_auto_pin"),
        ],
    )
    def test_bindings_carry_the_agent_model(self, stored: str, want: str) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "kirocrew", "model": stored}},
                "default_agent": "oncall",
            }
        )
        provision_member_memory(cfg, "oncall")
        assert resolve_agent_bindings(cfg, "oncall").model == want

    def test_two_agents_on_one_template_hold_distinct_models(self) -> None:
        """The case a spec-file pin cannot express, and the reason for this field."""
        cfg = _load_from_dict(
            {
                "agents": {
                    "a": {"kiro_agent": "kirocrew", "model": "claude-opus-5"},
                    "b": {"kiro_agent": "kirocrew", "model": "claude-sonnet-4.6"},
                },
                "default_agent": "a",
            }
        )
        provision_member_memory(cfg, "a")
        provision_member_memory(cfg, "b")
        assert resolve_agent_bindings(cfg, "a").model == "claude-opus-5"
        assert resolve_agent_bindings(cfg, "b").model == "claude-sonnet-4.6"


@pytest.fixture
def specs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A kiro agent spec dir with one template that pins its own model."""
    d = tmp_path / "agents"
    d.mkdir()
    (d / "pinned.json").write_text(
        json.dumps({"name": "pinned", "model": "claude-sonnet-4.6"}),
        encoding="utf-8",
    )
    (d / "unpinned.json").write_text(json.dumps({"name": "unpinned"}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.kiro_agents_dir", lambda: d)
    return d


def _cfg(agents: dict, global_model: str) -> KiroCrewConfig:
    cfg = _load_from_dict({"agents": {"seed": {}}, "default_agent": "seed"})
    cfg.agent.model = global_model
    cfg.agents = {n: KiroCrewAgentConfig(**a) for n, a in agents.items()}
    cfg.default_agent = next(iter(agents))
    return cfg


class TestEffectiveModelPrecedence:
    """One resolver owns the chain, so display and execution cannot diverge."""

    @pytest.mark.parametrize(
        ("kiro_agent", "model", "global_model", "want"),
        [
            pytest.param(
                "kirocrew",
                "claude-opus-5",
                "claude-haiku-4.5",
                "claude-opus-5",
                id="test_agent_model_outranks_the_global",
            ),
            pytest.param(
                "pinned",
                "claude-opus-5",
                "",
                "claude-opus-5",
                id="test_agent_model_outranks_a_template_pin",
            ),
            pytest.param(
                "pinned",
                "",
                "claude-haiku-4.5",
                "claude-sonnet-4.6",
                id="test_template_pin_applies_when_the_agent_defers",
            ),
            pytest.param(
                "kirocrew",
                "",
                "claude-haiku-4.5",
                "claude-haiku-4.5",
                id="test_global_is_the_fallback_when_nothing_pins",
            ),
            # The global default is a real fallback: it applies to a named
            # template that pins nothing, not only to kirocrew templates.
            pytest.param(
                "unpinned",
                "",
                "claude-haiku-4.5",
                "claude-haiku-4.5",
                id="test_global_reaches_a_named_template_that_pins_nothing",
            ),
        ],
    )
    def test_precedence(
        self, specs_dir: Path, kiro_agent: str, model: str, global_model: str, want: str
    ) -> None:
        cfg = _cfg({"crew": {"kiro_agent": kiro_agent, "model": model}}, global_model)
        assert resolve_effective_model(cfg, "crew") == want

    def test_auto_global_is_never_returned_verbatim(self, specs_dir: Path) -> None:
        """ "auto" is the inherit spelling; returning it would pin the chip to a
        value no tier actually chose."""
        cfg = _cfg({"crew": {"kiro_agent": "kirocrew", "model": ""}}, "auto")
        assert resolve_effective_model(cfg, "crew") != "auto"

    @pytest.mark.parametrize(
        "agent",
        [
            # Not a crewmate: a template session, which carries no crew pin.
            # The global decides; the default crewmate's own pin is not consulted.
            pytest.param(
                "no-such-agent", id="test_unknown_agent_never_takes_the_default_crewmates_pin"
            ),
            # A plain session is the default template, never the default crewmate:
            # its pin must not leak into every chat that picked nobody.
            pytest.param(None, id="test_blank_agent_is_the_default_template_on_the_global"),
        ],
    )
    def test_a_session_that_names_no_crewmate_runs_the_global(
        self, specs_dir: Path, agent: str | None
    ) -> None:
        cfg = _cfg({"crew": {"kiro_agent": "kirocrew", "model": "claude-opus-5"}}, "")
        assert resolve_effective_model(cfg, agent) != "claude-opus-5"
        cfg.agent.model = "claude-haiku-4.5"
        assert resolve_effective_model(cfg, agent) == "claude-haiku-4.5"


class TestResolvedModelSaysWhenTheAgentSetIt:
    """``agent_model`` on GET /api/agents/resolved-model: the composer chip marks
    a model the agent set, which the crew-only ``pinned`` cannot say."""

    async def _get(self, cfg: KiroCrewConfig, agent: str) -> dict:
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import api_kirocrew_agent_resolved_model

        app = web.Application()
        app.router.add_get("/api/agents/resolved-model", api_kirocrew_agent_resolved_model)
        with unittest.mock.patch.object(KiroCrewConfig, "load", return_value=cfg):
            async with TestClient(TestServer(app)) as client:
                resp = await client.get("/api/agents/resolved-model", params={"agent": agent})
                return await resp.json()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("agents", "agent", "want_model", "want_agent_model", "want_pinned"),
        [
            pytest.param(
                {"crew": {"kiro_agent": "kirocrew", "model": ""}},
                "pinned",
                "claude-sonnet-4.6",
                True,
                False,
                id="test_a_template_files_own_model_is_the_agents",
            ),
            pytest.param(
                {"crew": {"kiro_agent": "kirocrew", "model": ""}},
                "unpinned",
                "claude-haiku-4.5",
                False,
                False,
                id="test_the_default_model_alone_is_not_the_agents",
            ),
            pytest.param(
                {"crew": {"kiro_agent": "kirocrew", "model": "claude-opus-5"}},
                "crew",
                "claude-opus-5",
                True,
                True,
                id="test_a_crew_pin_is_the_agents",
            ),
        ],
    )
    async def test_agent_model(
        self,
        specs_dir: Path,
        agents: dict,
        agent: str,
        want_model: str,
        want_agent_model: bool,
        want_pinned: bool,
    ) -> None:
        body = await self._get(_cfg(agents, "claude-haiku-4.5"), agent)
        assert body["model"] == want_model
        assert body.get("agent_model") is want_agent_model
        assert body["pinned"] is want_pinned


#: A codex id: another harness's pin, which the configured backend skips once it has advertised.
_FOREIGN_PIN = "openai.gpt-5.6-sol[xhigh]"


class TestRosterRowCarriesTheModelTheAgentSets:
    """``own_model`` on GET /api/agents rows: the Bots list says Inherited only for
    a Bot that follows the Default Model. ``model`` stays the crew pin alone."""

    async def _body(self, cfg: KiroCrewConfig) -> dict:
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import api_kirocrew_agents

        app = web.Application()
        app.router.add_get("/api/agents", api_kirocrew_agents)
        with unittest.mock.patch.object(KiroCrewConfig, "load", return_value=cfg):
            async with TestClient(TestServer(app)) as client:
                resp = await client.get("/api/agents")
                assert resp.status == 200
                return await resp.json()

    async def _rows(self, cfg: KiroCrewConfig) -> dict[str, dict]:
        return {row["name"]: row for row in (await self._body(cfg))["agents"]}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("crew", "want_model", "want_own_model"),
        [
            pytest.param(
                {"kiro_agent": "pinned", "model": ""},
                "",
                "claude-sonnet-4.6",
                id="test_a_template_files_model_is_the_rows_own_model",
            ),
            pytest.param(
                {"kiro_agent": "unpinned", "model": ""},
                "",
                "",
                id="test_a_bot_that_sets_nothing_has_no_own_model",
            ),
            pytest.param(
                {"kiro_agent": "unpinned", "model": "claude-opus-5"},
                "claude-opus-5",
                "claude-opus-5",
                id="test_a_crew_pin_is_the_rows_own_model",
            ),
        ],
    )
    async def test_own_model(
        self, specs_dir: Path, crew: dict, want_model: str, want_own_model: str
    ) -> None:
        rows = await self._rows(_cfg({"crew": crew}, "claude-haiku-4.5"))
        assert rows["crew"]["model"] == want_model
        assert rows["crew"].get("own_model") == want_own_model

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("template", "global_model", "want"),
        [
            pytest.param(
                "pinned", "auto", "claude-sonnet-4.6", id="test_a_pinned_default_template"
            ),
            # Nothing pins: the bundled defaults.json ``auto`` reads "", the backend picks.
            pytest.param("unpinned", "auto", "", id="test_a_default_template_that_sets_none"),
            pytest.param("unpinned", _FOREIGN_PIN, "", id="test_a_pin_the_backend_cannot_claim"),
        ],
    )
    async def test_the_reply_carries_the_model_settings_a_crew_shows(
        self,
        specs_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        template: str,
        global_model: str,
        want: str,
    ) -> None:
        """``default_model`` is what a session with no agent and no model starts on,
        as startup resolves it; ``fallback_model`` is ``agent.fallback_model``."""
        from kiro_crew import model_registry, model_scope
        from kiro_crew.agent_sdk.capabilities import capabilities_for

        cfg = _cfg({"crew": {"kiro_agent": "unpinned"}}, global_model)
        cfg.agent.fallback_model = "m2"
        cfg.agent.default_agent = template
        # Both harnesses have advertised, so codex owns the pin and this backend does not.
        namespace = capabilities_for(cfg.agent.acp_backend).model_id_namespace
        warm = {namespace: ["claude-sonnet-4.6"], "codex": ["openai.gpt-5.6-sol[low]"]}
        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", warm)
        assert model_scope.scoped_pin(_FOREIGN_PIN, namespace) == ""
        body = await self._body(cfg)
        assert body.get("default_model") == want
        assert want == await asyncio.to_thread(resolve_effective_model, cfg)
        assert body.get("fallback_model") == "m2"
        assert "default_template_model" not in body

    @pytest.mark.asyncio
    async def test_an_unreadable_default_spec_costs_only_the_default_model(
        self, specs_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An installed ``kirocrew.json`` the crew cannot stat leaves ``default_model``
        unread; the roster and the fallback still answer."""
        cfg = _cfg({"crew": {"kiro_agent": "unpinned"}}, "auto")
        cfg.agent.fallback_model = "m2"
        cfg.agent.default_agent = "unpinned"
        real_is_file = Path.is_file

        def denied_is_file(self: Path, *args: object, **kwargs: object) -> bool:
            if self.name == "kirocrew.json":
                raise PermissionError(13, "Permission denied", str(self))
            return real_is_file(self, *args, **kwargs)

        monkeypatch.setattr(Path, "is_file", denied_is_file)
        # Under ``auto`` with no pin, the default is the installed spec's model.
        with pytest.raises(PermissionError):
            await asyncio.to_thread(resolve_effective_model, cfg)
        body = await self._body(cfg)
        assert [row["name"] for row in body["agents"]] == ["crew"]
        assert body.get("default_model", "absent") is None
        assert body.get("fallback_model") == "m2"

    @pytest.mark.asyncio
    async def test_a_setting_over_the_id_bound_is_left_out_not_cut(self, specs_dir: Path) -> None:
        """A default (the installed ``kirocrew.json`` under ``auto``) and a fallback over
        ``ADVERTISED_MODEL_ID_MAX_CHARS`` are ``None``, so the reply stays small."""
        long_default, long_fallback = "d" * 300, "f" * 300
        (specs_dir / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "model": long_default}), encoding="utf-8"
        )
        cfg = _cfg({"crew": {"kiro_agent": "unpinned"}}, "auto")
        cfg.agent.fallback_model = long_fallback
        cfg.agent.default_agent = "unpinned"
        assert await asyncio.to_thread(resolve_effective_model, cfg) == long_default
        body = await self._body(cfg)
        assert [row["name"] for row in body["agents"]] == ["crew"]
        assert body.get("default_model", "absent") is None
        assert body.get("fallback_model", "absent") is None


class TestSessionModelCoversEverySurface:
    """The crew tier must apply to Slack / cron / spawn, not just dashboard chat.

    They reach ``SessionManager.get_or_create`` directly, whose ``_session_model`` gets a
    kiro template name from the dashboard and a Kiro Crew agent name from Slack and
    cron, so both namespaces must work.
    """

    @pytest.mark.parametrize(
        ("kiro_agent", "model", "global_model", "name", "want"),
        [
            pytest.param(
                "kirocrew",
                "claude-opus-5",
                "claude-haiku-4.5",
                "oncall",
                "claude-opus-5",
                id="test_crew_name_resolves_its_own_model",
            ),
            pytest.param(
                "pinned",
                "claude-opus-5",
                "",
                "oncall",
                "claude-opus-5",
                id="test_crew_pin_outranks_the_bound_template_pin",
            ),
            # An unpinned crew must not shadow the template it binds: the
            # template's own pin outranks the global.
            pytest.param(
                "pinned",
                "",
                "claude-haiku-4.5",
                "oncall",
                "claude-sonnet-4.6",
                id="test_crew_deferring_falls_through_to_its_template",
            ),
            pytest.param(
                "unpinned",
                "",
                "claude-haiku-4.5",
                "oncall",
                "claude-haiku-4.5",
                id="test_crew_deferring_with_unpinned_template_reaches_the_global",
            ),
            # Callers passing a kiro template name (the dashboard) get that
            # template's pin, the answer the model chip shows.
            pytest.param(
                "kirocrew",
                "claude-opus-5",
                "",
                "pinned",
                "claude-sonnet-4.6",
                id="test_template_name_resolves_its_own_pin",
            ),
            pytest.param(
                "kirocrew",
                "claude-opus-5",
                "claude-haiku-4.5",
                "no-such-thing",
                "claude-haiku-4.5",
                id="test_unknown_name_falls_back_to_the_global",
            ),
        ],
    )
    def test_session_model(
        self,
        specs_dir: Path,
        kiro_agent: str,
        model: str,
        global_model: str,
        name: str,
        want: str,
    ) -> None:
        cfg = _cfg({"oncall": {"kiro_agent": kiro_agent, "model": model}}, global_model)
        assert _session_model(cfg, name) == want

    @pytest.mark.parametrize(
        "template,global_model,expected",
        [
            ("unpinned", "global-model", "global-model"),
            ("unpinned", "auto", None),
            ("pinned", "global-model", "claude-sonnet-4.6"),
            ("kirocrew", "global-model", "global-model"),
        ],
    )
    def test_explicit_template_excludes_same_named_member_model(
        self, specs_dir: Path, template: str, global_model: str, expected: str | None
    ) -> None:
        cfg = _cfg({template: {"kiro_agent": "kirocrew", "model": "member-model"}}, global_model)
        assert _session_model(cfg, template, crew_agent="") == expected
        assert _session_model(cfg, template) == "member-model"

    def test_explicit_member_claim_selects_its_model(self, specs_dir: Path) -> None:
        cfg = _cfg({"oncall": {"kiro_agent": "unpinned", "model": "member-model"}}, "global-model")
        assert _session_model(cfg, "unpinned", crew_agent="oncall") == "member-model"

    def test_auto_global_yields_none_so_kiro_resolves(self, specs_dir: Path) -> None:
        cfg = _cfg({"oncall": {"kiro_agent": "unpinned", "model": ""}}, "auto")
        assert _session_model(cfg, "oncall") is None

    def test_non_string_crew_model_does_not_crash_the_session_path(self, specs_dir: Path) -> None:
        cfg = _load_from_dict(
            {
                "agents": {"oncall": {"kiro_agent": "unpinned", "model": 123}},
                "default_agent": "oncall",
            }
        )
        cfg.agent.model = "claude-haiku-4.5"
        assert _session_model(cfg, "oncall") == "claude-haiku-4.5"
