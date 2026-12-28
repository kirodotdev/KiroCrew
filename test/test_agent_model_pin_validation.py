"""An unusable model pin must be caught where a human is looking at it.

A spec's ``model`` is read by kiro-cli when the child starts, so a pin it cannot
serve kills every session and subagent using that agent seconds after spawn --
before any of the entitlement guards, which all sit behind session init, can run.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from model_registry_row_helpers import add_claude_only_row

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.model_registry import acp_id_correction


@pytest.fixture(autouse=True)
def _owner_caller(monkeypatch):
    """Exercise the agent handlers past their independent owner-auth boundary."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


class TestAcpIdCorrection:
    @pytest.mark.parametrize(
        ("pin", "want"),
        [
            # The registry lists each model's prefix-stripped Bedrock id as an
            # alias, so ``claude-opus-4-8`` resolves to a canonical key while being
            # nothing kiro-cli serves, and the registry already knows the id that is.
            pytest.param(
                "claude-opus-4-8",
                "claude-opus-4.5",
                id="test_corrects_a_bedrock_flavoured_spelling",
            ),
            # The id the alias was stripped FROM must correct too. ``_build_indices``
            # puts aliases into every provider's index but each provider's own id
            # only into its own, so an ``acp``-only lookup silently passed these
            # through -- the likelier spelling for someone copying from Bedrock,
            # and the one that actually reaches the child and kills it.
            pytest.param(
                "global.anthropic.claude-opus-4-8",
                "claude-opus-4.5",
                id="test_corrects_a_registered_full_bedrock_id",
            ),
            # The 1M entry is a DISTINCT model, so it must not collapse onto the other.
            pytest.param(
                "global.anthropic.claude-opus-4-8[1m]",
                "claude-opus-4.8",
                id="test_corrects_the_1m_bedrock_variant_to_its_own_kiro_id",
            ),
        ],
    )
    def test_corrects_a_bedrock_id_to_its_kiro_id(self, pin: str, want: str):
        assert acp_id_correction(pin) == want

    def test_every_registered_claude_code_id_is_correctable(self):
        """Class-level guard: every unserved id is either corrected or known to lack a kiro id.

        Pins the rule rather than the three instances above, so a registry entry
        added later cannot reintroduce the bypass silently.
        """
        from kiro_crew.model_registry import (
            available_models,
            from_provider_id,
            lacks_acp_id,
            to_acp_id,
        )

        served = set(available_models("acp"))
        for pid in available_models("claude_code"):
            if pid in served:
                continue
            if not to_acp_id(from_provider_id(pid, "claude_code")):
                assert lacks_acp_id(pid), f"{pid!r} has no kiro id yet is not refused"
                continue
            assert acp_id_correction(pid), f"{pid!r} bypassed the correction"

    @pytest.mark.parametrize("valid", ["claude-opus-4.8", "claude-sonnet-4", "claude-haiku-4.5"])
    def test_a_real_kiro_id_needs_no_correction(self, valid):
        assert acp_id_correction(valid) is None

    @pytest.mark.parametrize("inherit", ["", "auto"])
    def test_inherit_sentinels_pass(self, inherit):
        assert acp_id_correction(inherit) is None

    def test_an_unrecognized_id_is_never_second_guessed(self):
        """A regional profile or a model newer than this registry is legitimate."""
        assert acp_id_correction("us.anthropic.some-future-model-v9") is None
        assert acp_id_correction("not-a-model-at-all") is None
        # Registered nowhere: a partial prefix must not be guessed at either.
        assert acp_id_correction("anthropic.claude-opus-4-8") is None


class TestDoctorFlagsSpecPins:
    def _spec(self, agents_dir: Path, name: str, model: str) -> None:
        agents_dir.mkdir(parents=True, exist_ok=True)
        (agents_dir / f"{name}.json").write_text(
            json.dumps({"name": name, "description": "d", "model": model}),
            encoding="utf-8",
        )

    def test_reports_an_unusable_pin_with_the_right_id(self, tmp_path):
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        self._spec(agents_dir, "code-reviewer", "claude-opus-4-8")

        problems = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir)

        assert ("code-reviewer", "claude-opus-4-8", "claude-opus-4.5") in problems

    def test_silent_when_every_pin_is_usable(self, tmp_path):
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        self._spec(agents_dir, "fine", "claude-opus-4.8")
        self._spec(agents_dir, "inherits", "auto")

        assert cli_doctor._agent_spec_model_problems(agents_dir=agents_dir) == []

    def test_a_project_scoped_spec_is_audited_too(self, tmp_path):
        """A project spec SHADOWS a same-named global one, so it must be scanned.

        Auditing only the global scope reports a clean bill of health for the
        very spec a session in that project actually runs.
        """
        from kiro_crew import cli_doctor

        global_dir = tmp_path / "agents"
        self._spec(global_dir, "fine", "claude-opus-4.8")
        project = tmp_path / "proj"
        self._spec(project / ".kiro" / "agents", "proj-reviewer", "claude-opus-4-8")

        problems = cli_doctor._agent_spec_model_problems(agents_dir=global_dir, project_dir=project)

        assert problems is not None, "the check must have run"
        assert any(
            name == "proj-reviewer" for name, _pin, _fix in problems
        ), f"project-scoped pin was not audited: {problems}"

    def test_the_declared_name_labels_the_problem_in_either_scope(self, tmp_path):
        """A row names the agent its spec declares, not the file that holds it.

        A spec's filename and its ``name`` are not required to agree; a
        ``name`` that is a non-empty string labels the row in the global and
        the project scope alike.
        """
        from kiro_crew import cli_doctor

        global_dir = tmp_path / "agents"
        global_dir.mkdir()
        (global_dir / "global-file.json").write_text(
            json.dumps({"name": "global-reviewer", "model": "claude-opus-4-8"}),
            encoding="utf-8",
        )
        project = tmp_path / "proj"
        project_dir = project / ".kiro" / "agents"
        project_dir.mkdir(parents=True)
        (project_dir / "project-file.json").write_text(
            json.dumps({"name": "proj-reviewer", "model": "claude-opus-4-8"}),
            encoding="utf-8",
        )

        problems = cli_doctor._agent_spec_model_problems(agents_dir=global_dir, project_dir=project)

        assert problems is not None, "the check must have run"
        assert sorted(name for name, _pin, _fix in problems) == ["global-reviewer", "proj-reviewer"]

    @pytest.mark.parametrize("backend", ["", "kas", "claude", "codex"])
    def test_unreadable_specs_report_unchecked_not_clean(self, tmp_path, backend):
        """A diagnostic must not print green for a check it never performed."""
        from kiro_crew import cli_doctor
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = backend
        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "broken.json").write_text("{not json", encoding="utf-8")

        result = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir, cfg=cfg)

        assert result is None, "an unrunnable check must be distinguishable from a clean one"

    def test_claude_code_provider_does_not_audit_its_valid_wire_id(self, tmp_path):
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        self._spec(
            agents_dir,
            "cc-reviewer",
            "global.anthropic.claude-opus-4-8",
        )

        assert (
            cli_doctor._agent_spec_model_problems(agents_dir=agents_dir, provider="claude_code")
            == []
        )

    @pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6"])
    @pytest.mark.parametrize("backend", ["", "kiro", "kas", "claude"])
    def test_only_a_harness_that_reads_kiro_ids_has_its_spelling_audited(
        self, tmp_path, backend, model
    ):
        """On the Claude backend the registry's own Claude id is the right spelling."""
        from kiro_crew import cli_doctor
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = backend

        agents_dir = tmp_path / "agents"
        pin = f"global.anthropic.{model}[1m]"
        self._spec(agents_dir, "reviewer", pin)

        problems = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir, cfg=cfg)

        kiro_id = model.replace("5-6", "5.6")
        assert problems == ([] if backend == "claude" else [("reviewer", pin, kiro_id)])

    @pytest.mark.parametrize(
        "default, bots, flagged",
        [
            ("kas", ["claude"], False),
            ("claude", ["kas"], True),
            ("kas", ["claude", "kas"], True),
        ],
    )
    def test_a_bots_spec_is_judged_on_the_bots_own_harness(self, tmp_path, default, bots, flagged):
        from kiro_crew import cli_doctor
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = default
        for i, backend in enumerate(bots):
            cfg.agents[f"bot-{i}"] = KiroCrewAgentConfig(kiro_agent="reviewer", acp_backend=backend)
        agents_dir = tmp_path / "agents"
        self._spec(agents_dir, "reviewer", "global.anthropic.claude-opus-5-6[1m]")

        problems = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir, cfg=cfg)

        assert bool(problems) is flagged

    def test_a_bot_bound_by_the_specs_file_name_counts(self, tmp_path, monkeypatch):
        """A hand-made Bot row can store ``Pkg-reviewer`` for ``reviewer``."""
        import kiro_crew.config.loader as loader
        from kiro_crew import cli_doctor
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        spec = {"name": "reviewer", "model": "global.anthropic.claude-opus-5-6[1m]"}
        (agents_dir / "Pkg-reviewer.json").write_text(json.dumps(spec), encoding="utf-8")
        monkeypatch.setattr(loader, "kiro_agents_dir", lambda: agents_dir)
        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = "kas"
        cfg.agents["bot"] = KiroCrewAgentConfig(kiro_agent="Pkg-reviewer", acp_backend="claude")

        assert cli_doctor._agent_spec_model_problems(agents_dir=agents_dir, cfg=cfg) == []

    def test_a_bots_harness_does_not_hide_a_project_spec_of_the_same_name(self, tmp_path):
        from kiro_crew import cli_doctor
        from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

        pin = "global.anthropic.claude-opus-5-6[1m]"
        self._spec(tmp_path / "agents", "reviewer", pin)
        self._spec(tmp_path / "proj" / ".kiro" / "agents", "reviewer", pin)
        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = "kas"
        cfg.agents["bot"] = KiroCrewAgentConfig(kiro_agent="reviewer", acp_backend="claude")

        problems = cli_doctor._agent_spec_model_problems(
            agents_dir=tmp_path / "agents", project_dir=tmp_path / "proj", cfg=cfg
        )

        assert problems == [("reviewer", pin, "claude-opus-5.6")], "the project's spec, once"

    def test_appledouble_sidecar_is_not_an_unreadable_spec(self, tmp_path):
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "._finder-copy.json").write_bytes(b"\x00\x05garbage")

        assert cli_doctor._agent_spec_model_problems(agents_dir=agents_dir) == []

    def test_a_plain_markdown_document_is_not_an_unreadable_spec(self, tmp_path):
        """A README without a frontmatter fence is not a spec, so the check still runs."""
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        self._spec(agents_dir, "fine", "claude-opus-4.8")
        (agents_dir / "README.md").write_text("# My agents\n\nNotes.\n", encoding="utf-8")

        result = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir)

        assert result == [], f"a plain README.md made the pin audit report {result!r}"

    def test_a_fenced_markdown_spec_that_fails_to_parse_still_reports_unchecked(self, tmp_path):
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        agents_dir.mkdir()
        (agents_dir / "half.md").write_text("---\nname: half\nmodel: x\n", encoding="utf-8")

        assert cli_doctor._agent_spec_model_problems(agents_dir=agents_dir) is None

    def test_a_markdown_twin_shadowed_by_its_json_spec_is_not_audited(self, tmp_path):
        """The ``.json`` wins over a ``.md`` of the same stem, so only its pin counts."""
        from kiro_crew import cli_doctor

        agents_dir = tmp_path / "agents"
        self._spec(agents_dir, "reviewer", "claude-opus-4.8")
        (agents_dir / "reviewer.md").write_text(
            "---\nname: reviewer\nmodel: claude-opus-4-8\n---\nprompt\n", encoding="utf-8"
        )

        result = cli_doctor._agent_spec_model_problems(agents_dir=agents_dir)

        assert result == [], f"the never-read .md twin was audited: {result!r}"

    def test_unreadable_project_enumeration_reports_unchecked(self, tmp_path, monkeypatch):
        from kiro_crew import cli_doctor
        from kiro_crew.config.paths import project_agents_dir

        project = tmp_path / "project"
        target = project_agents_dir(project)
        original_scan = cli_doctor._strict_agent_json_specs

        def refusing_scan(path):
            if path == target:
                raise PermissionError("project agents unreadable")
            return original_scan(path)

        monkeypatch.setattr(cli_doctor, "_strict_agent_json_specs", refusing_scan)

        assert (
            cli_doctor._agent_spec_model_problems(
                agents_dir=tmp_path / "global", project_dir=project
            )
            is None
        )

    def test_a_hostile_spec_name_cannot_inject_terminal_escapes(self):
        """Spec contents reach a terminal, so control characters must be escaped.

        A planted or packaged spec whose name carries cursor moves, a screen
        clear or an OSC sequence could otherwise rewrite or hide this report.
        """
        from kiro_crew.cli_doctor import _format_model_pin_problem

        hostile = "\x1b[2J\x1b[1Aevil\x1b]52;c;cGFzcw==\x07"
        lines = _format_model_pin_problem(hostile, "claude-opus-4-8", "claude-opus-4.5")
        rendered = "\n".join(lines)

        assert "\x1b" not in rendered, "a raw ESC byte would reach the terminal"
        assert "\x07" not in rendered, "a raw BEL would terminate an OSC sequence"
        assert "evil" in rendered, "the name must still be reported, only escaped"
        assert "claude-opus-4.5" in rendered

    def test_a_hostile_pin_and_correction_are_escaped_too(self):
        """All three fields come from spec contents, so none may pass through raw."""
        from kiro_crew.cli_doctor import _format_model_pin_problem

        rendered = "\n".join(_format_model_pin_problem("ok", "\x1b[2Jpin", "\x1b[2Jfix"))

        assert "\x1b" not in rendered


class TestNoRedundantConfigLoad:
    """The validation path must not re-read config to learn what it was told.

    ``KiroCrewConfig.load()`` deep-copies the validated dict even on a cache hit
    and reads/validates files on a miss. The agent handlers run it inside
    ``_get_config_lock()`` on the event loop, so an extra load there stalls the
    loop while the lock is held.
    """

    def _counting_load(self, monkeypatch):
        from kiro_crew.config.loader import KiroCrewConfig

        original = KiroCrewConfig.load
        calls: list[int] = []

        def counting(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(counting))
        return calls

    @staticmethod
    def _canonical_key() -> str:
        from kiro_crew import model_registry

        return next(
            e["model_name"]
            for e in model_registry.display_list("claude_code")
            if model_registry.is_canonical_key(e["model_name"]) and e["model_name"] != "auto"
        )

    def test_supplied_backend_skips_the_load(self, monkeypatch):
        from kiro_crew.dashboard.chat_handlers import _model_rejected_reason

        key = self._canonical_key()
        calls = self._counting_load(monkeypatch)
        _model_rejected_reason(key, "")
        assert calls == []

    def test_omitted_backend_still_resolves_it(self, monkeypatch):
        """A canonical key with no backend supplied resolves the configured one."""
        from kiro_crew.dashboard.chat_handlers import _model_rejected_reason

        key = self._canonical_key()
        calls = self._counting_load(monkeypatch)
        _model_rejected_reason(key)
        assert len(calls) == 1

    def test_a_non_canonical_id_never_loads(self, monkeypatch):
        """Only a canonical key's answer depends on the harness, so only it pays a read."""
        from kiro_crew.dashboard.chat_handlers import _model_rejected_reason

        calls = self._counting_load(monkeypatch)
        assert _model_rejected_reason("claude-opus-4-8") is None
        assert calls == []

    def test_validator_forwards_the_backend(self, monkeypatch):
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        key = self._canonical_key()
        calls = self._counting_load(monkeypatch)
        request = SimpleNamespace(app={})
        _validate_role_model(key, request, provider="acp", backend="")
        assert calls == []

    def test_a_namespace_with_no_id_for_the_key_still_refuses_it(self):
        """A provider namespace passes a canonical key only when the registry gives
        it an id there -- the translation ``_wire_model_id`` would send."""
        from kiro_crew import model_registry
        from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX
        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.dashboard.chat_handlers import _model_rejected_reason

        key = self._canonical_key()
        codex = capabilities_for(ACP_BACKEND_CODEX).model_id_namespace
        assert not (model_registry.get_entry(key) or {}).get("providers", {}).get(codex)

        assert _model_rejected_reason(key, ACP_BACKEND_CLAUDE) is None
        reason = _model_rejected_reason(key, ACP_BACKEND_CODEX)
        # The harness by its readable name, the one the dashboard shows.
        assert reason is not None and "the OpenAI Codex harness does not accept" in reason
        assert _model_rejected_reason(key, "") == (
            # A stored Kiro CLI pick runs on KAS, named as the dashboard names it.
            f"{key!r} is a display-only model identifier the Kiro Agent harness "
            "does not accept; select a listed model or 'auto'."
        )

    def test_live_entitlements_preserve_the_registry_correction(self, monkeypatch):
        """A live advertised set must not replace the actionable spelling hint."""
        from kiro_crew.dashboard.handlers import agents, core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda request: ["claude-opus-4.8"])

        reason = agents._model_pin_rejected(
            "claude-opus-4-8", SimpleNamespace(app={}), provider="acp"
        )

        assert reason is not None
        assert "registry maps that spelling to 'claude-opus-4.5'" in reason

    @pytest.mark.parametrize(
        "spelling, target",
        [("claude-opus-5-5", "claude-opus-5.5"), ("claude-sonnet-5-5", "claude-sonnet-5.5")],
    )
    def test_correction_lists_the_id_it_maps_to(self, spelling, target):
        from kiro_crew.dashboard.handlers import agents

        reason = agents._model_pin_rejected(spelling, SimpleNamespace(app={}), provider="acp")

        assert reason is not None
        assert target in reason.split("pick one of: ", 1)[1].split(", ")

    def test_claude_code_provider_keeps_its_wire_id(self, monkeypatch):
        from kiro_crew.dashboard.handlers import agents, core

        monkeypatch.setattr(core, "_active_advertised_ids", lambda request: ["claude-opus-4-8"])

        reason = agents._model_pin_rejected(
            "global.anthropic.claude-opus-4-8",
            SimpleNamespace(app={}),
            provider="claude_code",
        )

        assert reason is None


def _crud_app() -> web.Application:
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_update,
        api_kirocrew_agents_create,
    )

    app = web.Application()
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    return app


def _catalog_provider(backend: str, model_id: str) -> SimpleNamespace:
    """A live provider exposing one backend-specific entitlement catalog."""
    return SimpleNamespace(
        client=SimpleNamespace(backend=backend),
        available_models=lambda: [{"modelId": model_id}],
    )


@pytest.fixture()
def seeded_agent():
    """One stored agent, written through the real config API.

    The config home is already redirected per test by the rootdir conftest, so
    this touches no real install.
    """
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig.load()
    cfg.agents["existing"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", workspace="default", memory_store="default"
    )
    cfg.save()
    return "existing"


class TestSavePathRefusesAnUnusablePin:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    @pytest.mark.parametrize(
        "target_backend, live_backend",
        [("kas", "kas"), ("", "kas"), ("kas", ACP_BACKEND_KIRO)],
    )
    @pytest.mark.parametrize(
        "model, status", [("target-backend-model", 200), ("other-backend-model", 400)]
    )
    async def test_mutations_use_the_target_backend_catalog(
        self,
        seeded_agent,
        method: str,
        target_backend: str,
        live_backend: str,
        model: str,
        status: int,
    ) -> None:
        """Another live harness must not decide a regular agent's entitlement."""
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = target_backend
        cfg.save()
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(
                active_providers=lambda: [
                    _catalog_provider("codex", "other-backend-model"),
                    _catalog_provider(live_backend, "target-backend-model"),
                ]
            )
        )
        body = {"model": model}
        if method == "post":
            body.update({"name": "target", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )
            assert response.status == status
            if status == 400:
                assert (await response.json())["code"] == "invalid_model"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    async def test_mutations_fail_open_without_a_target_backend_catalog(
        self, seeded_agent, method: str
    ) -> None:
        """No live catalog at all: entitlement is unknown, not denied."""
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = "codex"
        cfg.agent.member_acp_backend = "kas"
        cfg.save()
        app = _crud_app()
        app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: []))
        body = {"model": "regular-model"}
        if method == "post":
            body.update({"name": "regular", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )

        assert response.status == 200

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    @pytest.mark.parametrize("model, status", [("member-model", 200), ("other-model", 400)])
    async def test_a_member_whose_dm_backend_differs_is_judged_by_that_backend(
        self, seeded_agent, method: str, model: str, status: int
    ) -> None:
        """The member's DM slot runs on `member_acp_backend`, not the default.

        With no shared model namespace, validation uses the member backend's catalog:
        it admits what it advertises and rejects the rest.
        """
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = "codex"
        cfg.agent.member_acp_backend = "kas"
        cfg.save()
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(
                active_providers=lambda: [_catalog_provider("kas", "member-model")]
            )
        )
        body = {"model": model}
        if method == "post":
            body.update({"name": "member", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )
            assert response.status == status
            if status == 400:
                assert (await response.json())["code"] == "invalid_model"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    async def test_divergent_member_backend_ignores_a_wrong_namespace_catalog(
        self, seeded_agent, method: str
    ) -> None:
        """A wrong-namespace live harness must not reject the member's pin.

        The scope is kas and the only live provider is codex, so entitlement is UNKNOWN
        (fail-open) rather than a false rejection by codex's catalog.
        """
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = "codex"
        cfg.agent.member_acp_backend = "kas"
        cfg.save()
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(
                active_providers=lambda: [_catalog_provider("codex", "codex-only-model")]
            )
        )
        body = {"model": "kas-pin-the-codex-catalog-cannot-judge"}
        if method == "post":
            body.update({"name": "divergent", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )

        assert response.status == 200

    @pytest.mark.asyncio
    async def test_create_refuses_and_carries_an_error_code(self, seeded_agent):
        from kiro_crew.config.loader import KiroCrewConfig

        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.post(
                "/api/agents",
                json={
                    "name": "reviewer",
                    "kiro_agent": "kirocrew",
                    "model": "claude-opus-4-8",
                },
            )
            assert resp.status == 400
            body = await resp.json()
            assert body["code"] == "invalid_model"
            assert "claude-opus-4.5" in body["error"]
            # Reports the mapping and the served set; must NOT instruct a swap,
            # since the user's intent for a Bedrock spelling is ambiguous.
            assert "confirm that is the model you want" in body["error"]
            assert "claude-opus-4.8" in body["error"]

        assert "reviewer" not in KiroCrewConfig.load().agents

    @pytest.mark.asyncio
    async def test_update_refuses_and_leaves_the_stored_value_alone(self, seeded_agent):
        from kiro_crew.config.loader import KiroCrewConfig

        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded_agent}", json={"model": "claude-opus-4-8"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"

        assert KiroCrewConfig.load().agents[seeded_agent].model != "claude-opus-4-8"

    @pytest.mark.asyncio
    async def test_update_refuses_a_pin_kiro_has_no_id_for_without_a_catalog(
        self, seeded_agent, monkeypatch
    ):
        from kiro_crew.config.loader import KiroCrewConfig

        pin = add_claude_only_row(monkeypatch)
        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = ACP_BACKEND_KIRO
        cfg.save()
        before = cfg.agents[seeded_agent].model
        app = _crud_app()
        app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: []))

        async with TestClient(TestServer(app)) as client:
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"model": pin})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"

        assert KiroCrewConfig.load().agents[seeded_agent].model == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    async def test_fable_5_1_is_stored_on_kiro_without_a_catalog(
        self, seeded_agent, method: str
    ) -> None:
        """kiro-cli serves claude-fable-5.1, so no live catalog is no reason to refuse it."""
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = ACP_BACKEND_KIRO
        cfg.save()
        app = _crud_app()
        app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: []))
        name = "fable" if method == "post" else seeded_agent
        body = {"model": "claude-fable-5.1"}
        if method == "post":
            body.update({"name": name, "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{name}",
                json=body,
            )
            assert response.status == 200, await response.text()

        assert KiroCrewConfig.load().agents[name].model == "claude-fable-5.1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pin", ["claude-opus-5.6", "claude-sonnet-5.6"])
    @pytest.mark.parametrize("harness", ["", ACP_BACKEND_KAS, "claude"])
    async def test_a_5_6_pin_is_stored_on_every_harness_that_serves_it(
        self, harness: str, pin: str
    ) -> None:
        """With no live catalog, the row's kiro id is what lets a kiro or KAS Bot store it."""
        from kiro_crew.config.loader import KiroCrewConfig

        name = _bot(harness)
        app = _crud_app()
        app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: []))

        async with TestClient(TestServer(app)) as client:
            response = await client.put(f"/api/agents/{name}", json={"model": pin})
            assert response.status == 200, await response.text()

        assert KiroCrewConfig.load().agents[name].model == pin

    @pytest.mark.asyncio
    async def test_a_usable_pin_is_accepted(self, seeded_agent):
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.post(
                "/api/agents",
                json={
                    "name": "good",
                    "kiro_agent": "kirocrew",
                    "model": "claude-opus-4.8",
                },
            )
            assert resp.status == 200

    @pytest.mark.asyncio
    async def test_auto_is_accepted(self, seeded_agent):
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.post(
                "/api/agents",
                json={"name": "inherits", "kiro_agent": "kirocrew", "model": "auto"},
            )
            assert resp.status == 200

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    async def test_a_stale_snapshot_is_revalidated_before_the_pin_is_judged(
        self, seeded_agent, method: str
    ) -> None:
        """The crew save path heals the live snapshot before the locked check."""
        rows = [{"modelId": "auto"}]
        asked: list[list[str]] = []

        async def _heal(catalog_ids: list[str]) -> list[dict[str, str]]:
            asked.append(catalog_ids)
            rows.append({"modelId": "healed-model"})
            return list(rows)

        provider = SimpleNamespace(
            client=SimpleNamespace(backend=ACP_BACKEND_KIRO),
            available_models=lambda: list(rows),
            maybe_refresh_available_models=_heal,
        )
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(active_providers=lambda: [provider])
        )
        body = {"model": "healed-model"}
        if method == "post":
            body.update({"name": "healed", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )

        assert response.status == 200
        assert asked and asked[0][0] == "healed-model"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pin", ["claude-opus-5-6[1m]", "claude-sonnet-5-6[1m]"])
    async def test_a_claude_bots_stale_snapshot_is_revalidated_for_a_pin_kiro_spells_otherwise(
        self, pin: str
    ) -> None:
        """Kiro's own spelling of the model decides nothing on a Claude Bot, so it still heals."""
        rows = [{"modelId": "claude-opus-5-5[1m]"}]

        healed: list[bool] = []

        async def _heal(_catalog_ids: list[str]) -> list[dict[str, str]]:
            healed.append(True)
            rows.append({"modelId": pin})
            return list(rows)

        provider = SimpleNamespace(
            client=SimpleNamespace(backend="claude"),
            available_models=lambda: list(rows),
            maybe_refresh_available_models=_heal,
        )
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(active_providers=lambda: [provider])
        )

        async with TestClient(TestServer(app)) as client:
            response = await client.put(f"/api/agents/{_bot('claude')}", json={"model": pin})
            assert response.status == 200, await response.text()
        assert healed, "the save judged the old list without refreshing it"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    async def test_an_in_flight_revalidation_refuses_the_save(
        self, seeded_agent, method: str
    ) -> None:
        from kiro_crew.agent_sdk.drivers.acp import EntitlementRevalidating
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.handlers.core import _ROLE_PIN_REVALIDATING

        async def _pending(_catalog_ids: list[str]) -> list[dict[str, str]]:
            raise EntitlementRevalidating

        provider = SimpleNamespace(
            client=SimpleNamespace(backend=ACP_BACKEND_KIRO),
            available_models=lambda: [{"modelId": "auto"}],
            maybe_refresh_available_models=_pending,
        )
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(active_providers=lambda: [provider])
        )
        body = {"model": "pending-model"}
        if method == "post":
            body.update({"name": "pending", "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(app)) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{seeded_agent}",
                json=body,
            )
            assert response.status == 400
            payload = await response.json()
            assert payload == {"error": _ROLE_PIN_REVALIDATING, "code": "invalid_model"}

        cfg = KiroCrewConfig.load()
        assert "pending" not in cfg.agents
        assert cfg.agents[seeded_agent].model != "pending-model"


def _kas_session(backend: str = ACP_BACKEND_KAS) -> SimpleNamespace:
    """A live session shaped like the registered provider, advertising no ``models`` list."""
    return SimpleNamespace(client=SimpleNamespace(backend=backend), available_models=lambda: [])


@pytest.fixture()
def kas_account(monkeypatch):
    """Record a KAS select for account ``acct-a`` and sign the vault in as *who*.

    Goes through the real ``record_catalog`` so the rows are the ones a KAS
    ``session/new`` records; the module's recording is restored afterwards.
    """
    from kiro_crew.agent_sdk import kas_model_catalog

    monkeypatch.setattr(kas_model_catalog, "_recorded", None)
    monkeypatch.setattr(kas_model_catalog, "_recorded_identity", "")
    select = {
        "type": "select",
        "id": "model",
        "currentValue": "auto",
        "options": [{"value": i, "name": i} for i in ("auto", "claude-sonnet-4.5")],
    }
    assert kas_model_catalog.record_catalog(
        {"configOptions": [select]}, ACP_BACKEND_KAS, identity="acct-a"
    )

    def _sign_in(who: str) -> None:
        monkeypatch.setattr(kas_model_catalog, "vault_identity", lambda: who)

    _sign_in("acct-a")
    return _sign_in


def _app_with(*providers: object) -> web.Application:
    app = _crud_app()
    app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: providers))
    return app


class TestKasSelectJudgesASavedPin:
    """KAS lists its models only in the select, so the select judges a saved pin."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["post", "put"])
    @pytest.mark.parametrize("model, status", [("claude-sonnet-4.5", 200), ("gpt-x", 400)])
    async def test_the_kas_select_decides(
        self, seeded_agent, kas_account, method: str, model: str, status: int
    ) -> None:
        from kiro_crew.config.loader import KiroCrewConfig

        name = "kaspin" if method == "post" else seeded_agent
        body = {"model": model}
        if method == "post":
            body.update({"name": name, "kiro_agent": "kirocrew"})

        async with TestClient(TestServer(_app_with(_kas_session()))) as client:
            response = await getattr(client, method)(
                "/api/agents" if method == "post" else f"/api/agents/{name}",
                json=body,
            )
            assert response.status == status, await response.text()
            if status == 400:
                payload = await response.json()
                assert payload["code"] == "invalid_model"
                assert "claude-sonnet-4.5" in payload["error"]

        agents = KiroCrewConfig.load().agents
        stored = agents[name].model if name in agents else None
        assert (stored == model) is (status == 200)

    @pytest.mark.asyncio
    async def test_another_accounts_select_is_no_evidence(self, seeded_agent, kas_account) -> None:
        """After a sign-in switch the retained select belongs to the old account."""
        kas_account("acct-b")

        async with TestClient(TestServer(_app_with(_kas_session()))) as client:
            response = await client.put(f"/api/agents/{seeded_agent}", json={"model": "gpt-x"})
            assert response.status == 200, await response.text()

    @pytest.mark.asyncio
    async def test_the_registered_acp_provider_wrapper_is_read_through(
        self, seeded_agent, kas_account
    ) -> None:
        """The session registry holds ``AcpProvider``, whose backend is on its client."""
        from kiro_crew.providers.acp import AcpProvider

        provider = object.__new__(AcpProvider)
        provider._client = _kas_session().client
        provider._client.available_models = lambda: []

        async with TestClient(TestServer(_app_with(provider))) as client:
            response = await client.put(f"/api/agents/{seeded_agent}", json={"model": "gpt-x"})
            assert response.status == 400, await response.text()
            assert (await response.json())["code"] == "invalid_model"

    @pytest.mark.asyncio
    async def test_another_harness_session_reads_no_kas_select(
        self, seeded_agent, kas_account
    ) -> None:
        """Only a live KAS session lets the KAS select judge; kiro's empty list stays unknown."""
        async with TestClient(TestServer(_app_with(_kas_session(ACP_BACKEND_KIRO)))) as client:
            response = await client.put(f"/api/agents/{seeded_agent}", json={"model": "gpt-x"})

        assert response.status == 200


class TestNoCatalogRefusesAPinKiroHasNoIdFor:
    def test_names_the_spelling_and_suggests_no_other_id(self, monkeypatch):
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        pin = add_claude_only_row(monkeypatch)
        reason = _validate_role_model(pin, SimpleNamespace(app={}), backend="")

        assert reason is not None and f"'{pin}'" in reason
        assert "claude-" not in reason.replace(f"'{pin}'", "")

    def test_a_live_kiro_catalog_that_serves_it_is_asked_first(self, monkeypatch):
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        pin = add_claude_only_row(monkeypatch)
        provider = _catalog_provider(ACP_BACKEND_KIRO, pin)
        request = SimpleNamespace(
            app={
                "state": SimpleNamespace(
                    sessions=SimpleNamespace(active_providers=lambda: [provider])
                )
            }
        )

        assert _validate_role_model(pin, request, backend=ACP_BACKEND_KIRO) is None

    def test_the_claude_backend_serves_it_without_a_catalog(self, monkeypatch):
        from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        pin = add_claude_only_row(monkeypatch)
        reason = _validate_role_model(pin, SimpleNamespace(app={}), backend=ACP_BACKEND_CLAUDE)

        assert reason is None

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
    def test_fable_5_1_is_not_refused_without_a_catalog(self, backend):
        # kiro-cli advertises claude-fable-5.1, so the registry row carries it as its acp id.
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        reason = _validate_role_model("claude-fable-5.1", SimpleNamespace(app={}), backend=backend)

        assert reason is None

    @pytest.mark.parametrize("pin", ["claude-opus-5-6", "claude-sonnet-5.6"])
    def test_a_5_6_pin_is_served_by_the_claude_backend(self, pin):
        from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        reason = _validate_role_model(pin, SimpleNamespace(app={}), backend=ACP_BACKEND_CLAUDE)

        assert reason is None

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
    @pytest.mark.parametrize("pin", ["claude-opus-5-6", "claude-sonnet-5.6"])
    def test_a_5_6_pin_is_not_refused_without_a_catalog(self, backend, pin):
        # Kiro lists both 5.6 models, so each registry row carries its acp id.
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        reason = _validate_role_model(pin, SimpleNamespace(app={}), backend=backend)

        assert reason is None

    @pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
    @pytest.mark.parametrize("pin", ["claude-opus-5.6", "claude-sonnet-5.6"])
    def test_a_live_catalog_without_the_5_6_pin_still_refuses_it(self, backend, pin):
        """Kiro turns 5.6 on account by account: the live list, not the row, decides."""
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        provider = _catalog_provider(backend, "claude-opus-5.5")
        request = SimpleNamespace(
            app={
                "state": SimpleNamespace(
                    sessions=SimpleNamespace(active_providers=lambda: [provider])
                )
            }
        )

        reason = _validate_role_model(pin, request, backend=backend)

        assert reason is not None and "is not available on your account" in reason


class TestCrewmateCreateCardModelPin:
    """A ``crewmate.create`` card with a ``model`` makes a Bot already pinned to it.

    The card's first apply step is posted to the real create route, so the pin is
    judged by the same check a Bot create runs and lands on the stored record.
    """

    @staticmethod
    async def _apply_create_step(params: dict) -> tuple[int, dict]:
        from kiro_crew import change_card_catalog as catalog
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = ACP_BACKEND_KAS
        cfg.save()
        p = catalog.validate_params("crewmate.create", params)
        create = catalog.build_preview("crewmate.create", p, {"exists": False}, {})["apply"][0]
        assert (create["method"], create["path"]) == ("POST", "/api/agents")
        app = _crud_app()
        app["state"] = SimpleNamespace(
            sessions=SimpleNamespace(
                active_providers=lambda: [_catalog_provider(ACP_BACKEND_KAS, "served-model")]
            )
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(create["path"], json=create["body"])
            return resp.status, await resp.json()

    @pytest.mark.asyncio
    async def test_a_served_model_is_pinned_at_creation(self):
        from kiro_crew.config.loader import KiroCrewConfig

        status, _ = await self._apply_create_step(
            {"name": "pinned", "goal": "g", "model": "served-model"}
        )
        assert status == 200
        assert KiroCrewConfig.load().agents["pinned"].model == "served-model"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra", [{}, {"model": ""}, {"model": "auto"}])
    async def test_no_pin_creates_the_bot_as_before(self, extra):
        from kiro_crew.config.loader import KiroCrewConfig

        status, _ = await self._apply_create_step({"name": "plain", "goal": "g", **extra})
        assert status == 200
        assert KiroCrewConfig.load().agents["plain"].model == ""

    @pytest.mark.asyncio
    async def test_an_unserved_model_fails_the_step_and_makes_no_bot(self):
        from kiro_crew.config.loader import KiroCrewConfig

        status, body = await self._apply_create_step(
            {"name": "broken", "goal": "g", "model": "not-a-served-model"}
        )
        assert status == 400 and body["code"] == "invalid_model"
        assert "broken" not in KiroCrewConfig.load().agents


# Neutral ids the registry does not know, so only the spelling fold judges them.
_PAIR_ROWS = ("pairtest-model-7[low]", "pairtest-model-7[max]")
_DASHED_ROWS = ("pairtest-model-5-5", "global.pairtest.pairtest-model-5-5[1m]")
_BARE_ROWS = ("pairtest-vendor/pairtest-model-3",)


def _refused(rows: tuple[str, ...]) -> str:
    return (
        f"'pairtest-model-9' is not available on your account; choose one of: "
        f"{', '.join(rows)}, or 'auto'."
    )


def _rows_provider(backend: str, rows: tuple[str, ...]) -> SimpleNamespace:
    """A live provider on *backend* advertising *rows*."""
    return SimpleNamespace(
        client=SimpleNamespace(backend=backend),
        available_models=lambda: [{"modelId": m} for m in rows],
    )


def _bot(harness: str, **fields: str) -> str:
    """One stored Bot whose harness pin is *harness* ("" inherits the Bot route)."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

    cfg = KiroCrewConfig.load()
    cfg.agent.member_acp_backend = ACP_BACKEND_KAS
    cfg.agents["bot"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew",
        workspace="default",
        memory_store="default",
        acp_backend=harness,
        **fields,
    )
    cfg.save()
    return "bot"


async def _put(backend: str, rows: tuple[str, ...], body: dict) -> tuple[int, dict]:
    app = _crud_app()
    app["state"] = SimpleNamespace(
        sessions=SimpleNamespace(active_providers=lambda: [_rows_provider(backend, rows)])
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/api/agents/bot", json=body)
        return resp.status, await resp.json()


class TestCrewSaveAcceptsWhatTheSessionStartRuns:
    """A crew pin save refuses only what the session start's spelling fold cannot place.

    The session start (``apply_configured_model``) retries a literal miss through
    ``resolve_pin_spelling_on`` and runs what it places, and the crew editor's
    ``pin_served_as`` readout answers through the same fold.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("harness", "rows", "field", "pin"),
        [
            # A pair-id harness advertises one row per model x effort while its
            # ``model`` option takes the bare id.
            pytest.param("codex", _PAIR_ROWS, "model", "pairtest-model-7", id="codex-bare-model"),
            pytest.param(
                "codex", _PAIR_ROWS, "worker_model", "pairtest-model-7", id="codex-bare-worker"
            ),
            # Another harness's dotted spelling of a model this one lists dashed.
            pytest.param(
                "claude", _DASHED_ROWS, "model", "pairtest-model-5.5", id="claude-dotted-spelling"
            ),
            # A stale provider qualifier on a model the Bot route lists bare.
            pytest.param(
                "",
                _BARE_ROWS,
                "model",
                "openrouter::pairtest-vendor/pairtest-model-3",
                id="kas-provider-prefixed",
            ),
        ],
    )
    async def test_a_pin_the_fold_places_is_saved(self, harness, rows, field, pin):
        from kiro_crew.agent_sdk.drivers.acp import model_is_unusable, resolve_pin_spelling_on
        from kiro_crew.config.loader import KiroCrewConfig

        backend = harness or ACP_BACKEND_KAS
        # Precondition: the literal check misses and the session start's fold places it.
        assert model_is_unusable(pin, list(rows))
        assert resolve_pin_spelling_on(pin, list(rows), backend)
        _bot(harness)

        status, body = await _put(backend, rows, {field: pin})

        assert status == 200, body
        assert getattr(KiroCrewConfig.load().agents["bot"], field) == pin

    @pytest.mark.asyncio
    async def test_a_harness_move_keeps_a_pin_the_new_harness_folds(self):
        # The move target is a harness the host's sandbox floor never refuses.
        from kiro_crew.config.loader import KiroCrewConfig

        _bot("", model="pairtest-model-5.5", worker_model="pairtest-model-5.5")

        status, body = await _put("claude", _DASHED_ROWS, {"acp_backend": "claude"})

        assert status == 200, body
        assert KiroCrewConfig.load().agents["bot"].acp_backend == "claude"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("harness", "rows", "stored", "body", "code"),
        [
            pytest.param(
                "codex", _PAIR_ROWS, {}, {"model": "pairtest-model-9"}, "invalid_model", id="model"
            ),
            pytest.param(
                "codex",
                _PAIR_ROWS,
                {},
                {"worker_model": "pairtest-model-9"},
                "invalid_worker_model",
                id="worker",
            ),
            pytest.param(
                "claude",
                _DASHED_ROWS,
                {"model": "pairtest-model-9"},
                {"acp_backend": "claude"},
                "invalid_model",
                id="harness-move",
            ),
        ],
    )
    async def test_a_pin_no_spelling_places_is_still_refused(
        self, harness, rows, stored, body, code
    ):
        _bot("" if "acp_backend" in body else harness, **stored)

        status, reply = await _put(harness, rows, body)

        assert status == 400
        assert reply == {"error": _refused(rows), "code": code}

    def test_a_config_role_pin_keeps_the_literal_check(self):
        """``agent.refusal_fallback_model``'s swap sends the stored id through an
        explicit ``set_model``, which refuses a literal miss on kiro-cli with no fold,
        so the config PATCH validator still judges the literal id."""
        from kiro_crew.dashboard.handlers.core import _validate_role_model

        provider = _rows_provider(ACP_BACKEND_KIRO, _BARE_ROWS)
        request = SimpleNamespace(
            app={
                "state": SimpleNamespace(
                    sessions=SimpleNamespace(active_providers=lambda: [provider])
                )
            }
        )

        reason = _validate_role_model(
            "openrouter::pairtest-vendor/pairtest-model-3", request, backend=ACP_BACKEND_KIRO
        )

        assert reason is not None and "is not available on your account" in reason
