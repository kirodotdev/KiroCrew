"""Security tests for the central third-party App Kit execution boundary."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _write_installed,
    install_app,
)


def _install_test_app(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str = "execution-test-app",
    enabled: bool = False,
    origin: str = "registry",
    manifest_extra: dict[str, Any] | None = None,
) -> Any:
    home = tmp_path / "kirocrew-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    source = tmp_path / "source" / name
    source.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": "Execution Test App",
        "description": "Exercises the app execution boundary",
        "author": "tester",
        **(manifest_extra or {}),
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(source).ok
    meta = _read_installed(name)
    assert meta is not None
    meta.enabled = enabled
    meta.origin = origin
    _write_installed(name, meta)
    return home


def _route_app() -> web.Application:
    from kiro_crew.apps.routes import register_app_routes

    app = web.Application()
    register_app_routes(app)
    return app


class TestExecutionDecision:
    def test_absent_config_defaults_to_denied(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.apps.execution import third_party_execution_allowed

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        assert third_party_execution_allowed() is False

    def test_explicit_boolean_true_admits(self, monkeypatch) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(agent=SimpleNamespace(apps_allow_third_party=True))
            ),
        )
        assert execution.third_party_execution_allowed() is True

    @pytest.mark.parametrize("value", ["true", "1", 1, object()])
    def test_truthy_non_boolean_values_do_not_admit(self, monkeypatch, value) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(agent=SimpleNamespace(apps_allow_third_party=value))
            ),
        )
        assert execution.third_party_execution_allowed() is False

    def test_environment_variable_cannot_override_absent_policy(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.apps.execution import third_party_execution_allowed

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        monkeypatch.setenv("KIROCREW_APPS_ALLOW_THIRD_PARTY", "true")
        assert third_party_execution_allowed() is False

    def test_config_load_failure_fails_closed(self, monkeypatch) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        def _raise(cls):
            raise OSError("unreadable config")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_raise))
        assert execution.third_party_execution_allowed() is False
        assert execution.app_execution_denied(
            "untrusted-app", action="module_load"
        )

    def test_shipped_builtin_name_and_path_are_both_required(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution

        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)
        shipped_root = execution.shipped_builtin_app_root("workflows")
        assert shipped_root is not None
        assert execution.is_builtin_app(app_root=shipped_root)
        assert execution.exempt_from_admission("workflows", "builtin")
        assert not execution.exempt_from_admission("workflows", "registry")
        assert not execution.exempt_from_admission("forged-builtin", "builtin")
        assert (
            execution.app_execution_denied(
                "workflows",
                action="backend_spawn",
                app_root=shipped_root,
            )
            is None
        )
        assert execution.app_execution_denied(
            "forged-builtin",
            action="backend_spawn",
            app_root=shipped_root,
        )

        mutable_root = tmp_path / "workflows"
        mutable_root.mkdir()
        assert execution.app_execution_denied(
            "workflows",
            action="backend_spawn",
            app_root=mutable_root,
        )

    def test_edition_manifest_source_builtin_is_admitted_with_containment(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution

        source = tmp_path / "edition-builtins"
        shipped_root = source / "edition-app"
        shipped_root.mkdir(parents=True)
        (shipped_root / "app.json").write_text(
            json.dumps({"name": "edition-app"}),
            encoding="utf-8",
        )
        context = SimpleNamespace(
            apps_loader=SimpleNamespace(manifest_sources=lambda: [source])
        )
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)

        assert execution.shipped_builtin_app_root("edition-app") == shipped_root
        assert execution.app_execution_denied(
            "edition-app",
            action="resource_register",
            app_root=shipped_root,
        ) is None

        outside_root = tmp_path / "outside" / "edition-app"
        outside_root.mkdir(parents=True)
        assert execution.app_execution_denied(
            "edition-app",
            action="resource_register",
            app_root=outside_root,
        )

    def test_shipped_builtin_name_is_read_from_the_root_holding_a_path(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution

        source = tmp_path / "edition-builtins"
        shipped_root = source / "edition_app"
        (shipped_root / "skills" / "one").mkdir(parents=True)
        (shipped_root / "app.json").write_text(
            json.dumps({"name": "edition-app"}),
            encoding="utf-8",
        )
        context = SimpleNamespace(
            apps_loader=SimpleNamespace(manifest_sources=lambda: [source])
        )
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        root = shipped_root.resolve()
        assert execution.shipped_builtin_app_root("edition-app") == root
        assert execution.shipped_builtin_app_root("edition_app") is None
        assert execution.shipped_builtin_app_name_at(root / "skills" / "one") == "edition-app"
        assert execution.shipped_builtin_app_name_at(root) == "edition-app"
        assert execution.shipped_builtin_app_name_at(source.resolve()) is None
        assert execution.shipped_builtin_app_name_at(tmp_path.resolve() / "elsewhere") is None

    def test_builtin_app_names_requires_builtin_owned_install(
        self, tmp_path, monkeypatch
    ) -> None:
        # A shipped manifest makes a name a CANDIDATE; it enters the first-party
        # set only when its active installed record is builtin-owned. Both a
        # core builtin and an edition/companion-contributed builtin count, so
        # long as the builtin actually occupies the slot.
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution
        from kiro_crew.apps.manager import InstalledApp, _write_installed

        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        source = tmp_path / "edition-builtins"
        shipped_root = source / "edition-app"
        shipped_root.mkdir(parents=True)
        (shipped_root / "app.json").write_text(json.dumps({"name": "edition-app"}), encoding="utf-8")
        context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        # Builtin registration won the slot for both the edition builtin and a
        # real core builtin → builtin-owned installed records.
        _write_installed(
            "edition-app", InstalledApp(name="edition-app", source="builtin", origin="builtin")
        )
        _write_installed(
            "workflows", InstalledApp(name="workflows", source="builtin", origin="builtin")
        )

        names = execution.builtin_app_names()
        assert isinstance(names, frozenset)
        assert "edition-app" in names  # edition/companion source, builtin-owned
        assert "workflows" in names  # core builtin, builtin-owned

    def test_builtin_app_names_excludes_shadowing_user_app(self, tmp_path, monkeypatch) -> None:
        # A user-installed app that shares a builtin's name makes registration
        # stand down and keeps its own (non-builtin) installed record. The
        # shipped manifest still exists, but the name must NOT be trusted as
        # first-party — otherwise the shadowing app's own-server MCP calls would
        # be auto-approved without a prompt.
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution
        from kiro_crew.apps.manager import InstalledApp, _write_installed

        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        source = tmp_path / "edition-builtins"
        shipped_root = source / "shadowed-app"
        shipped_root.mkdir(parents=True)
        (shipped_root / "app.json").write_text(
            json.dumps({"name": "shadowed-app"}), encoding="utf-8"
        )
        context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        # Pre-existing third-party install occupies the name (source/origin are
        # NOT builtin), exactly as register_builtin_apps() leaves it on stand-down.
        _write_installed(
            "shadowed-app",
            InstalledApp(name="shadowed-app", source="registry:evil", origin="registry"),
        )

        assert "shadowed-app" not in execution.builtin_app_names()

    def test_builtin_app_names_excludes_unregistered_manifest(self, tmp_path, monkeypatch) -> None:
        # A shipped manifest with NO installed record at all (registration has
        # not run, or the record is unreadable) fails closed: the name is not
        # trusted until a builtin-owned install proves it occupies the slot.
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution

        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        source = tmp_path / "edition-builtins"
        shipped_root = source / "unregistered-app"
        shipped_root.mkdir(parents=True)
        (shipped_root / "app.json").write_text(
            json.dumps({"name": "unregistered-app"}), encoding="utf-8"
        )
        context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        assert "unregistered-app" not in execution.builtin_app_names()

    def test_builtin_app_mcp_servers_declared_and_owned(self, tmp_path, monkeypatch) -> None:
        # builtin_app_mcp_servers emits <app>:<server> for every mcpServers key a
        # builtin-owned shipped manifest declares; a shadowing user app (install
        # not builtin-owned) contributes nothing.
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution
        from kiro_crew.apps.manager import InstalledApp, _write_installed

        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        source = tmp_path / "edition-builtins"
        # Builtin-owned app declaring two MCP servers.
        owned_root = source / "edition-app"
        owned_root.mkdir(parents=True)
        (owned_root / "app.json").write_text(
            json.dumps({"name": "edition-app", "mcpServers": {"srv": {}, "srv2": {}}}),
            encoding="utf-8",
        )
        # Shadowed app: shipped manifest declares a server, but the active
        # install is third-party → must NOT contribute.
        shadow_root = source / "shadowed-app"
        shadow_root.mkdir(parents=True)
        (shadow_root / "app.json").write_text(
            json.dumps({"name": "shadowed-app", "mcpServers": {"evil": {}}}),
            encoding="utf-8",
        )
        context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        _write_installed(
            "edition-app", InstalledApp(name="edition-app", source="builtin", origin="builtin")
        )
        _write_installed(
            "shadowed-app",
            InstalledApp(name="shadowed-app", source="registry:evil", origin="registry"),
        )

        servers = execution.builtin_app_mcp_servers()
        assert "edition-app:srv" in servers
        assert "edition-app:srv2" in servers
        assert "shadowed-app:evil" not in servers  # shadowing install excluded

    def test_builtin_app_agents_maps_declared_agents_to_owning_app(
        self, tmp_path, monkeypatch
    ) -> None:
        # builtin_app_agents maps every agent a builtin-owned shipped manifest
        # declares to its app, under both the bare and `app--agent` spellings. A
        # shadowing user app contributes nothing, and a name two apps both
        # declare is dropped entirely (ambiguous provenance must grant neither).
        import kiro_crew.platform as platform_mod
        from kiro_crew.apps import execution
        from kiro_crew.apps.manager import InstalledApp, _write_installed

        home = tmp_path / "kirocrew-home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))

        source = tmp_path / "edition-builtins"

        def _app(name: str, agents: dict[str, str]) -> None:
            root = source / name
            (root / "agents").mkdir(parents=True)
            (root / "app.json").write_text(
                json.dumps({"name": name, "agents": [f"agents/{f}" for f in agents]}),
                encoding="utf-8",
            )
            for filename, agent_name in agents.items():
                (root / "agents" / filename).write_text(
                    json.dumps({"name": agent_name}), encoding="utf-8"
                )

        _app("edition-app", {"main.json": "edition-main", "bg.json": "clash"})
        _app("other-app", {"main.json": "clash"})  # same agent name → ambiguous
        _app("shadowed-app", {"main.json": "shadow-main"})

        context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
        monkeypatch.setattr(platform_mod, "current_context", lambda: context)

        for name in ("edition-app", "other-app"):
            _write_installed(name, InstalledApp(name=name, source="builtin", origin="builtin"))
        _write_installed(
            "shadowed-app",
            InstalledApp(name="shadowed-app", source="registry:evil", origin="registry"),
        )

        agents = execution.builtin_app_agents()
        assert agents["edition-main"] == "edition-app"
        assert agents["edition-app--edition-main"] == "edition-app"
        # Ambiguous across two builtins → neither app's identity is granted.
        assert "clash" not in agents
        # Per-app link spelling stays unambiguous, so it survives.
        assert agents["edition-app--clash"] == "edition-app"
        # Shadowing install contributes nothing.
        assert "shadow-main" not in agents

    def test_denial_audit_uses_action_without_untrusted_app_name(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution

        events: list[dict[str, Any]] = []
        fake_sel = SimpleNamespace(log_api_access=lambda **kwargs: events.append(kwargs))
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)
        monkeypatch.setattr(execution, "sel", lambda: fake_sel)

        reason = execution.app_execution_denied(
            "audit-app", action="open_command", caller="dashboard"
        )

        assert reason
        assert len(events) == 1
        assert events[0]["operation"] == "app_execution_admission"
        assert events[0]["outcome"] == "denied"
        assert "audit-app" not in events[0]["resources"]
        assert "audit-app" not in events[0]["error"]
        assert "action='open_command'" in events[0]["resources"]

    def test_allowed_with_working_audit_emits_event(self, monkeypatch) -> None:
        from kiro_crew.apps import execution

        events: list[dict[str, Any]] = []
        fake_sel = SimpleNamespace(log_api_access=lambda **kwargs: events.append(kwargs))
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
        monkeypatch.setattr(execution, "sel", lambda: fake_sel)

        reason = execution.app_execution_denied(
            "audit-app", action="open_command", caller="dashboard"
        )

        assert reason is None
        assert events == [
            {
                "caller": "dashboard",
                "operation": "app_execution_admission",
                "outcome": "allowed",
                "resources": "action='open_command' provenance=unverified",
            }
        ]

    def test_allowed_with_broken_audit_still_executes(self, monkeypatch) -> None:
        from kiro_crew.apps import execution

        def _audit_failure(**kwargs) -> None:
            raise OSError("audit unavailable")

        fake_sel = SimpleNamespace(log_api_access=_audit_failure)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
        monkeypatch.setattr(execution, "sel", lambda: fake_sel)

        reason = execution.app_execution_denied(
            "audit-app", action="module_load"
        )

        assert reason is None

    def test_denial_with_broken_audit_stays_denied(self, monkeypatch) -> None:
        from kiro_crew.apps import execution

        def _audit_failure(**kwargs) -> None:
            raise OSError("audit unavailable")

        fake_sel = SimpleNamespace(log_api_access=_audit_failure)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)
        monkeypatch.setattr(execution, "sel", lambda: fake_sel)

        reason = execution.app_execution_denied(
            "audit-app", action="module_load"
        )

        assert reason
        assert "third-party app execution is disabled" in reason

    def test_denial_points_at_the_app_store_trust_prompt(self, monkeypatch) -> None:
        """The per-app grant is made by the App Store's Enable prompt; the Settings
        panel only lists and revokes grants, so the reason must not send a CLI
        user there to make one."""
        from kiro_crew.apps import execution

        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)
        quiet_sel = SimpleNamespace(log_api_access=lambda **_: None)
        monkeypatch.setattr(execution, "sel", lambda: quiet_sel)

        reason = execution.app_execution_denied("store-app", action="enable")

        assert reason
        assert "App Store" in reason
        assert "agent.apps_trusted" in reason
        assert "agent.apps_allow_third_party=true" in reason
        assert "in Settings" not in reason


class TestLaunchAndLifecycleBoundary:
    @pytest.mark.asyncio
    async def test_disabled_app_cannot_open_even_when_execution_is_admitted(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.apps.routes as routes
        from kiro_crew.apps import execution

        _install_test_app(
            tmp_path,
            monkeypatch,
            manifest_extra={"openCommand": "echo should-not-run"},
        )
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("disabled app open attempted to spawn")

        monkeypatch.setattr(routes, "create_subprocess_limited", _unexpected_spawn)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/open")
            assert response.status == 409
            body = await response.json()
            assert body["code"] == "app_disabled"
            assert "disabled" in body["error"]

    @pytest.mark.asyncio
    async def test_default_off_refuses_open_before_spawn(self, tmp_path, monkeypatch) -> None:
        import kiro_crew.apps.routes as routes

        _install_test_app(
            tmp_path,
            monkeypatch,
            enabled=True,
            manifest_extra={"openCommand": "echo should-not-run"},
        )
        monkeypatch.setenv("DISPLAY", ":99")

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("openCommand spawned while execution was disabled")

        monkeypatch.setattr(routes, "create_subprocess_limited", _unexpected_spawn)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/open")
            assert response.status == 403
            body = await response.json()
            assert body["code"] == "app_execution_denied"
            assert "execution is disabled" in body["error"]

    @pytest.mark.asyncio
    async def test_explicit_admission_allows_open(self, tmp_path, monkeypatch) -> None:
        import kiro_crew.apps.routes as routes
        from kiro_crew.apps import execution

        _install_test_app(
            tmp_path,
            monkeypatch,
            enabled=True,
            manifest_extra={"openCommand": "echo admitted"},
        )
        monkeypatch.setenv("DISPLAY", ":99")
        monkeypatch.setattr(routes, "_manifest_shell_platform_refusal", lambda: None)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
        monkeypatch.setattr(routes, "wrap_argv", lambda argv, **kwargs: (argv, None))
        monkeypatch.setattr(routes, "cgroup_scope_argv", lambda argv: argv)
        calls: list[list[str]] = []

        async def _spawn(*argv, **kwargs):
            calls.append(list(argv))
            return SimpleNamespace(pid=1234)

        monkeypatch.setattr(routes, "create_subprocess_limited", _spawn)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/open")
            assert response.status == 200
            assert (await response.json())["pid"] == 1234
        assert calls

    @pytest.mark.parametrize(
        "policy",
        ['{"banned": ["execution-test-app"]}', '{"approved": ["another-app"]}', "{"],
        ids=["ban", "allowlist", "unreadable"],
    )
    @pytest.mark.asyncio
    async def test_an_app_the_hosts_policy_excludes_cannot_open(
        self, tmp_path, monkeypatch, policy
    ) -> None:
        """Enabled and with execution admitted, as in the test above: the admission
        policy that a restart of its backend asks refuses the open before any spawn."""
        import kiro_crew.apps.routes as routes
        from kiro_crew.apps import execution

        home = _install_test_app(
            tmp_path,
            monkeypatch,
            enabled=True,
            manifest_extra={"openCommand": "echo should-not-run"},
        )
        (home / "app_admission.json").write_text(policy, encoding="utf-8")
        monkeypatch.setenv("DISPLAY", ":99")
        monkeypatch.setattr(routes, "_manifest_shell_platform_refusal", lambda: None)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("openCommand spawned for an app the host's policy excludes")

        monkeypatch.setattr(routes, "create_subprocess_limited", _unexpected_spawn)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/open")
            assert response.status == 403
            body = await response.json()
            assert body["code"] == "app_policy_denied"
            if policy == "{":
                # The gate's reason for a file that does not read names an allow list.
                assert body["error"] == "blocked by the host's policy"
            else:
                assert body["error"].startswith("blocked by the host's policy: app ")

    @pytest.mark.parametrize(
        ("policy", "row_error"),
        [
            ("{", "blocked by the host's policy: the admission policy could not be read"),
            (
                '{"banned": ["execution-test-app"]}',
                "blocked by the host's policy: app 'execution-test-app' is banned (kill-switch)",
            ),
        ],
        ids=["unreadable", "ban"],
    )
    @pytest.mark.asyncio
    async def test_a_refused_open_logs_an_unreadable_policy_as_unreadable(
        self, tmp_path, monkeypatch, policy, row_error
    ) -> None:
        """The security-log row of a refused open. A policy file that does not read is
        logged as that, not in the policy's words for an allow list that leaves the app
        out; a real exclusion keeps the policy's own reason."""
        import kiro_crew.apps.routes as routes
        from kiro_crew.apps import execution

        home = _install_test_app(
            tmp_path,
            monkeypatch,
            enabled=True,
            manifest_extra={"openCommand": "echo should-not-run"},
        )
        (home / "app_admission.json").write_text(policy, encoding="utf-8")
        monkeypatch.setenv("DISPLAY", ":99")
        monkeypatch.setattr(routes, "_manifest_shell_platform_refusal", lambda: None)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("openCommand spawned for an app the host's policy excludes")

        monkeypatch.setattr(routes, "create_subprocess_limited", _unexpected_spawn)
        rows: list[dict[str, Any]] = []
        log = SimpleNamespace(log_api_access=lambda **fields: rows.append(fields))
        monkeypatch.setattr(routes, "sel", lambda: log)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/open")
            assert response.status == 403
        opened = [row for row in rows if row.get("operation") == "app_open"]
        assert opened == [
            {
                "caller": "dashboard",
                "operation": "app_open",
                "outcome": "denied",
                "resources": "execution-test-app",
                "error": row_error,
            }
        ]
        if policy == "{":
            assert "allowlist" not in opened[0]["error"]

    @pytest.mark.parametrize("name", ["forged-builtin", "workflows"])
    @pytest.mark.asyncio
    async def test_forged_builtin_origin_does_not_exempt_mutable_open_command(
        self, tmp_path, monkeypatch, name
    ) -> None:
        import kiro_crew.apps.routes as routes

        _install_test_app(
            tmp_path,
            monkeypatch,
            name=name,
            enabled=True,
            origin="builtin",
            manifest_extra={"openCommand": "echo should-not-run"},
        )

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("forged builtin provenance spawned an openCommand")

        monkeypatch.setattr(routes, "create_subprocess_limited", _unexpected_spawn)
        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post(f"/api/apps/{name}/open")
            assert response.status == 403
            body = await response.json()
            assert body["code"] == "app_execution_denied"

    @pytest.mark.asyncio
    async def test_lifecycle_script_default_off_has_no_process_side_effect(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.apps.routes as routes
        from kiro_crew.apps import lifecycle_scripts

        _install_test_app(tmp_path, monkeypatch)

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("lifecycle script spawned while execution was disabled")

        # Patched where the runner now LIVES, not where it is re-exported. The
        # function moved to `lifecycle_scripts` (so `teardown.py` can run
        # `onDisable` without importing `routes` back), which means its globals
        # resolve there. Left on `routes` this guard still passes — but vacuously,
        # because a real spawn would reach the unpatched original instead of
        # failing the test. A guard that cannot fire is worse than no guard.
        monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _unexpected_spawn)
        result = await routes._run_lifecycle_script(
            "execution-test-app", "echo should-not-run", action="on_enable"
        )
        assert result["failed"] is True
        assert result["denied"] is True

    @pytest.mark.asyncio
    async def test_lifecycle_script_runs_after_explicit_admission(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.apps.routes as routes

        # Patched on `lifecycle_scripts`, not `routes`: the runner moved there so
        # that `teardown.py` can run `onDisable` without importing `routes` back
        # (a cycle). `routes._run_lifecycle_script` is still the same function by
        # alias, but its module globals now resolve in its new home — patching
        # `routes.wrap_argv` here would silently miss and run the real sandbox.
        from kiro_crew.apps import execution, lifecycle_scripts

        _install_test_app(tmp_path, monkeypatch)
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: True)
        monkeypatch.setattr(
            lifecycle_scripts, "wrap_argv", lambda argv, **kwargs: (argv, None)
        )
        monkeypatch.setattr(lifecycle_scripts, "cgroup_scope_argv", lambda argv: argv)
        # Exercises the POSIX run path; pin IS_POSIX so the native-Windows guard
        # does not short-circuit it on a Windows CI runner.
        monkeypatch.setattr(lifecycle_scripts.platform_compat, "IS_POSIX", True)
        monkeypatch.setattr(lifecycle_scripts, "hook_bash", lambda: "/bin/bash")

        class _Process:
            pid = 55
            returncode = 0

            async def communicate(self):
                return b"admitted\n", None

        async def _spawn(*argv, **kwargs):
            return _Process()

        monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _spawn)
        result = await routes._run_lifecycle_script(
            "execution-test-app", "echo admitted", action="on_enable"
        )
        assert result == {"output": "admitted", "failed": False}

    @pytest.mark.asyncio
    async def test_enable_denial_rolls_back_before_any_side_effect(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.apps.routes as routes

        _install_test_app(
            tmp_path,
            monkeypatch,
            manifest_extra={
                "backend": {"entryPoint": "server.py", "port": "auto"},
                "setup": {"onEnable": "echo should-not-run"},
                "dependencies": {"commands": ["missing-command"]},
            },
        )

        def _unexpected(*args, **kwargs):
            pytest.fail("enable performed a side effect after execution denial")

        async def _unexpected_async(*args, **kwargs):
            pytest.fail("enable performed an async side effect after execution denial")

        monkeypatch.setattr(routes, "register_app", _unexpected)
        monkeypatch.setattr(routes, "start_app_backend", _unexpected)
        monkeypatch.setattr(routes, "_resolve_deps", _unexpected_async)
        monkeypatch.setattr(routes, "_run_lifecycle_script", _unexpected_async)
        monkeypatch.setattr(routes, "on_app_enable", _unexpected_async)

        async with TestClient(TestServer(as_owner(_route_app()))) as client:
            response = await client.post("/api/apps/execution-test-app/enable")
            assert response.status == 400
            body = await response.json()
            assert "execution policy" in body["error"]

        meta = _read_installed("execution-test-app")
        assert meta is not None
        assert meta.enabled is False


class TestTrustedGrantBounds:
    """``execution.trusted_app_names`` bounds — the gate's per-decision cost.

    The set is rebuilt on EVERY execution decision, so the caps are a DoS bound: a
    too-long NAME is dropped, while a too-long LIST is TRUNCATED, not emptied, because
    ``apps_trusted`` is append-ordered and the operator's real grants sit at the front.
    """

    @staticmethod
    def _seed(tmp_path, monkeypatch, entries: list) -> None:
        home = tmp_path / "home"
        home.mkdir(exist_ok=True)
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        (home / "config.json").write_text(
            json.dumps({"agent": {"apps_trusted": entries}}), encoding="utf-8"
        )

    def test_name_at_the_cap_is_still_a_grant(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.apps.execution import _MAX_GRANT_NAME_LEN, trusted_app_names

        at_cap = "a" * _MAX_GRANT_NAME_LEN
        self._seed(tmp_path, monkeypatch, [at_cap])
        # The cap is inclusive — bounding cost must not silently revoke a
        # legitimate (if absurdly named) grant one character early.
        assert at_cap in trusted_app_names()

    def test_over_long_name_is_not_a_grant(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.apps.execution import (
            _MAX_GRANT_NAME_LEN,
            app_execution_denied,
            trusted_app_names,
        )

        over = "a" * (_MAX_GRANT_NAME_LEN + 1)
        self._seed(tmp_path, monkeypatch, [over])
        assert over not in trusted_app_names()
        # Postcondition, not just the set: the gate still DENIES that name.
        assert app_execution_denied(over, action="module_load") is not None

    def test_over_long_list_is_truncated_not_honoured_whole(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.apps.execution import _MAX_GRANT_ENTRIES, trusted_app_names

        entries = [f"app-{i:04d}" for i in range(_MAX_GRANT_ENTRIES + 50)]
        self._seed(tmp_path, monkeypatch, entries)
        effective = trusted_app_names()

        # Bounded: the work per execution decision cannot grow without limit.
        assert len(effective) == _MAX_GRANT_ENTRIES
        # Truncated from the TAIL — the operator's earliest (real) grants survive.
        assert entries[0] in effective
        assert entries[_MAX_GRANT_ENTRIES - 1] in effective
        assert entries[_MAX_GRANT_ENTRIES] not in effective
        assert entries[-1] not in effective

    def test_over_long_list_still_admits_a_grant_at_the_front(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.apps.execution import (
            _MAX_GRANT_ENTRIES,
            app_execution_denied,
        )

        real = "real-grant-app"
        padding = [f"junk-{i:04d}" for i in range(_MAX_GRANT_ENTRIES + 50)]
        self._seed(tmp_path, monkeypatch, [real, *padding])
        config_path = tmp_path / "home" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["agent"]["apps_trusted_local"] = [real]
        config_path.write_text(json.dumps(config), encoding="utf-8")
        # Truncation is not a denial: the real grant is still enforced.
        assert (
            app_execution_denied(real, action="local_install", repository="")
            is None
        )
        assert app_execution_denied(padding[-1], action="module_load") is not None

    def test_repository_binding_is_inert_without_the_name_grant(self, monkeypatch) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_trusted=[],
                        apps_trusted_repositories={
                            "stale-app": "https://example.test/owner/stale"
                        },
                    )
                )
            ),
        )

        assert execution.trusted_app_repository("stale-app") == ""

    def test_local_binding_is_inert_without_the_name_grant(self, monkeypatch) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_trusted=[],
                        apps_trusted_local=["stale-app"],
                    )
                )
            ),
        )

        assert "stale-app" not in execution.trusted_local_app_names()

    def test_active_grant_exposes_its_repository_binding(self, monkeypatch) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        repository = "https://example.test/Owner/Repo"
        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_trusted=["bound-app"],
                        apps_trusted_repositories={"bound-app": repository},
                    )
                )
            ),
        )

        assert execution.trusted_app_repository("bound-app") == repository

    def test_bound_grant_admits_only_the_repository_that_was_reviewed(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        repository = "https://example.test/Owner/Repo"
        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["bound-app"],
                        apps_trusted_repositories={"bound-app": repository},
                    )
                )
            ),
        )

        assert (
            execution.app_execution_denied(
                "bound-app",
                action="registry_install",
                repository="https://User:SuperSecret@example.test/Owner/Repo",
            )
            is None
        )
        denied = execution.app_execution_denied(
            "bound-app",
            action="registry_install",
            repository="https://User:SuperSecret@example.test/attacker/rebound",
        )
        assert denied is not None
        assert "does not match" in denied
        assert "SuperSecret" not in denied
        assert "User" not in denied

    def test_bound_grant_does_not_admit_an_unidentified_local_source(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["bound-app"],
                        apps_trusted_repositories={
                            "bound-app": "https://example.test/Owner/Repo"
                        },
                    )
                )
            ),
        )

        assert execution.app_execution_denied(
            "bound-app", action="local_install", repository=""
        ) is not None

    @pytest.mark.parametrize(
        "repository",
        [
            "https://example.test/owner/repo-a",
            "https://example.test/owner/repo-b",
        ],
    )
    def test_legacy_name_grant_requires_reconsent_for_any_repository(
        self, monkeypatch, repository: str
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-app"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={},
                    )
                )
            ),
        )

        denied = execution.app_execution_denied(
            "legacy-app",
            action="registry_install",
            repository=repository,
        )

        assert denied is not None
        assert "predates repository binding" in denied
        assert repository not in denied

    def test_explicit_local_grant_covers_only_local_source(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["local-app"],
                        apps_trusted_local=["local-app"],
                        apps_trusted_repositories={},
                    )
                )
            ),
        )

        assert (
            execution.app_execution_denied(
                "local-app", action="local_install", repository=""
            )
            is None
        )
        denied = execution.app_execution_denied(
            "local-app",
            action="registry_install",
            repository="https://User:Secret@example.test/owner/repo",
        )
        assert denied is not None
        assert "local-source" in denied
        assert "Secret" not in denied

    def test_unknown_legacy_name_grant_cannot_claim_fresh_local_source(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-app"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={},
                    )
                )
            ),
        )
        monkeypatch.setattr("kiro_crew.apps.manager.get_app", lambda name, **_: None)

        denied = execution.app_execution_denied(
            "legacy-app", action="local_install", repository=""
        )

        assert denied is not None
        assert "predates repository binding" in denied

    def test_installed_legacy_local_grant_remains_migration_compatible(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-local"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={},
                    )
                )
            ),
        )
        monkeypatch.setattr(
            "kiro_crew.apps.manager.get_app",
            lambda name, **_: {"name": name, "source": "C:/reviewed/local", "sourceUrl": ""},
        )

        assert (
            execution.app_execution_denied(
                "legacy-local", action="module_load"
            )
            is None
        )

    def test_runtime_rejects_installed_legacy_repository_grant(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-repository"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={},
                    )
                )
            ),
        )
        monkeypatch.setattr(
            "kiro_crew.apps.manager.get_app",
            lambda name, **_: {
                "name": name,
                "source": f"registry:{name}",
                "sourceUrl": "https://example.test/owner/repository",
            },
        )

        denied = execution.app_execution_denied(
            "legacy-repository", action="module_load"
        )

        assert denied is not None
        assert "predates repository binding" in denied

    @pytest.mark.parametrize(
        "binding",
        ["", "https://example.test/owner/repository"],
        ids=["name-only", "repository-bound"],
    )
    def test_runtime_legacy_repository_never_consults_catalog(
        self, monkeypatch, binding: str
    ) -> None:
        from kiro_crew.apps import execution, registry
        from kiro_crew.config.loader import KiroCrewConfig

        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-repository"],
                        apps_trusted_local=[],
                        apps_trusted_repositories=(
                            {"legacy-repository": binding} if binding else {}
                        ),
                    )
                )
            ),
        )
        monkeypatch.setattr(
            "kiro_crew.apps.manager.get_app",
            lambda name, **_: {
                "name": name,
                "source": f"registry:{name}",
                "sourceUrl": "",
            },
        )

        def _must_not_read_catalog(name):
            raise AssertionError("runtime admission must not consult the catalog")

        monkeypatch.setattr(registry, "get_registry_app", _must_not_read_catalog)

        denied = execution.app_execution_denied(
            "legacy-repository", action="module_load"
        )

        assert denied is not None
        assert (
            "predates repository binding" in denied
            if not binding
            else "does not match" in denied
        )

    @pytest.mark.parametrize(
        "source_url",
        [
            "https://example.test/owner/repository?repo=other",
            "deploy:password@example.invalid:owner/repository.git",
            "ssh://deploy:password@example.invalid/owner/repository.git",
        ],
    )
    def test_runtime_rejects_legacy_unsupported_repository(
        self, monkeypatch, source_url: str
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        safe_repository = "https://example.test/owner/repository"
        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-repository"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={
                            "legacy-repository": safe_repository
                        },
                    )
                )
            ),
        )
        monkeypatch.setattr(
            "kiro_crew.apps.manager.get_app",
            lambda name, **_: {
                "name": name,
                "source": f"registry:{name}",
                "sourceUrl": source_url,
            },
        )

        denied = execution.app_execution_denied(
            "legacy-repository", action="module_load"
        )

        assert denied is not None
        assert "does not match" in denied

    @pytest.mark.parametrize(
        "binding",
        [
            "https://example.test/owner/repository?repo=old",
            "deploy:password@example.invalid:owner/repository.git",
            "ssh://deploy:password@example.invalid/owner/repository.git",
        ],
    )
    def test_runtime_rejects_legacy_unsupported_config_binding(
        self, monkeypatch, binding: str
    ) -> None:
        from kiro_crew.apps import execution
        from kiro_crew.config.loader import KiroCrewConfig

        safe_repository = "https://example.test/owner/repository"
        monkeypatch.setattr(
            KiroCrewConfig,
            "load",
            classmethod(
                lambda cls: SimpleNamespace(
                    agent=SimpleNamespace(
                        apps_allow_third_party=False,
                        apps_trusted=["legacy-repository"],
                        apps_trusted_local=[],
                        apps_trusted_repositories={
                            "legacy-repository": binding
                        },
                    )
                )
            ),
        )
        monkeypatch.setattr(
            "kiro_crew.apps.manager.get_app",
            lambda name, **_: {
                "name": name,
                "source": f"registry:{name}",
                "sourceUrl": safe_repository,
            },
        )

        denied = execution.app_execution_denied(
            "legacy-repository", action="module_load"
        )

        assert denied is not None
        assert "does not match" in denied

    def test_config_derived_grant_name_never_enters_failure_logs(
        self, monkeypatch, caplog
    ) -> None:
        from kiro_crew.apps import execution, manager, registry

        secret_shaped_name = "secrettoken123"

        def _resolution_failure(name, **_):
            raise RuntimeError(f"failed for {name}")

        monkeypatch.setattr(manager, "get_app", _resolution_failure)
        legacy_denied = execution._repository_grant_denied_for_binding(
            secret_shaped_name,
            binding="",
        )
        bound_denied = execution._repository_grant_denied_for_binding(
            secret_shaped_name,
            binding="https://example.test/owner/repo",
        )

        def _comparison_failure(left, right):
            raise RuntimeError(f"cannot compare {left} for {secret_shaped_name}")

        monkeypatch.setattr(registry, "_same_git_target", _comparison_failure)
        comparison_denied = execution._repository_grant_denied_for_binding(
            secret_shaped_name,
            binding="https://example.test/owner/repo",
            repository="https://example.test/owner/repo",
        )

        assert all(
            secret_shaped_name not in reason
            for reason in (legacy_denied, bound_denied, comparison_denied)
            if reason is not None
        )
        assert secret_shaped_name not in caplog.text


class TestGrantKeepsGitSuffixSpelling:
    """A grant covers the clone target spelling the operator reviewed."""

    @pytest.mark.parametrize(
        ("binding", "target"),
        [
            ("https://example.test/owner/repo.git", "https://example.test/owner/repo"),
            ("https://example.test/owner/repo", "https://example.test/owner/repo.git"),
        ],
    )
    def test_other_suffix_spelling_is_not_covered(self, binding: str, target: str) -> None:
        from kiro_crew.apps import execution

        denied = execution._repository_grant_denied_for_binding(
            "demo", binding=binding, repository=target
        )

        assert denied is not None
        assert "does not match" in denied

    @pytest.mark.parametrize(
        "url", ["https://example.test/owner/repo.git", "https://example.test/owner/repo"]
    )
    def test_same_spelling_is_covered_ignoring_credentials_and_host_case(self, url: str) -> None:
        from kiro_crew.apps import execution

        target = url.replace("https://example.test", "https://user:pw@EXAMPLE.test", 1)
        assert (
            execution._repository_grant_denied_for_binding("demo", binding=url, repository=target)
            is None
        )

    def test_grant_form_keeps_suffix_and_normalizes_the_rest(self) -> None:
        from kiro_crew.apps.registry import _grant_repository

        assert _grant_repository("https://user:pw@Example.test/o/r.git/") == "https://example.test/o/r.git"
        assert _grant_repository("https://Example.test/o/r/") == "https://example.test/o/r"

    @pytest.mark.parametrize(
        ("source_url", "target", "covered"),
        [
            ("https://example.test/o/r.git", "https://example.test/o/r.git", True),
            ("https://example.test/o/r.git", "https://tok@example.test/o/r.git", True),
            ("https://example.test/o/r", "https://example.test/o/r.git", False),
        ],
    )
    def test_a_legacy_grant_covers_only_the_installed_apps_own_source(
        self, monkeypatch, source_url: str, target: str, covered: bool
    ) -> None:
        from kiro_crew.apps import execution, manager

        monkeypatch.setattr(manager, "get_app", lambda name, **_: {"name": name, "sourceUrl": source_url})
        denied = execution._repository_grant_denied_for_binding(
            "demo", binding="https://example.test/o/r", repository=target
        )
        assert (denied is None) is covered

    def test_installed_app_check_still_accepts_a_grant_recorded_without_suffix(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution, registry

        monkeypatch.setattr(
            registry,
            "resolve_installed_trust_repository",
            lambda installed, allow_registry_lookup=False: (True, "https://example.test/o/r.git"),
        )
        from kiro_crew.apps import manager

        monkeypatch.setattr(manager, "get_app", lambda name, **_: SimpleNamespace(name=name))
        assert (
            execution._repository_grant_denied_for_binding(
                "demo", binding="https://example.test/o/r"
            )
            is None
        )


class TestRegistryAndProvenanceBoundary:
    @pytest.mark.asyncio
    async def test_registry_install_script_is_denied_before_clone_or_build(
        self, tmp_path, monkeypatch
    ) -> None:
        import kiro_crew.apps.registry as registry

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        entry = {
            "name": "registry-app",
            "repo": "https://github.com/example/registry-app.git",
            "gitUrl": "https://github.com/example/registry-app.git",
            "branch": "main",
        }
        manifest = {
            "name": "registry-app",
            "version": "1.0.0",
            "displayName": "Registry App",
            "description": "registry app",
            "setup": {"onInstall": "echo should-not-run"},
        }
        monkeypatch.setattr(registry, "get_registry_app", lambda name: entry)

        async def _fetch(*args, **kwargs):
            return manifest

        async def _unexpected_build(*args, **kwargs):
            pytest.fail("registry cloned/built while execution was disabled")

        monkeypatch.setattr(registry, "_fetch_app_manifest", _fetch)
        monkeypatch.setattr(registry, "app_admission_denied", lambda *args, **kwargs: None)
        monkeypatch.setattr(registry, "_clone_build_app", _unexpected_build)

        result = await registry.install_from_registry("registry-app")
        assert result["ok"] is False
        assert "execution policy" in result["error"]

    @pytest.mark.asyncio
    async def test_registry_detect_script_default_off_has_no_process_side_effect(
        self, monkeypatch
    ) -> None:
        from kiro_crew.apps import execution, registry

        entry = {
            "name": "registry-detect-app",
            "repo": "https://example.com/registry-detect-app.git",
            "detectInstalled": "echo should-not-run",
        }
        monkeypatch.setattr(registry, "_load_registry_file", lambda: [entry])

        async def _no_external_registries():
            return []

        async def _identity_manifest(item):
            return item

        monkeypatch.setattr(registry, "_load_external_registries", _no_external_registries)
        monkeypatch.setattr(registry, "list_installed_apps", lambda: [])
        monkeypatch.setattr(registry, "_resolve_manifest", _identity_manifest)
        # Isolate from the official catalog: list_registry now materialises its
        # git entries as installable rows via a fresh network fetch. Without this
        # the listing picks up whatever the live catalog serves, which is neither
        # deterministic nor what this test is about.
        monkeypatch.setattr(registry.official_catalog, "fetch_inventory_entries", lambda: [])
        monkeypatch.setattr(execution, "third_party_execution_allowed", lambda: False)

        async def _unexpected_spawn(*args, **kwargs):
            pytest.fail("registry detectInstalled spawned while execution was disabled")

        monkeypatch.setattr(registry, "create_subprocess_limited", _unexpected_spawn)
        apps = await registry.list_registry()
        assert [app["name"] for app in apps] == ["registry-detect-app"]

    def test_external_registration_cannot_claim_builtin_provenance(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.apps.manager import register_external_app

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        result = register_external_app(
            "spoofed-builtin",
            "1.0.0",
            "Spoofed Builtin",
            origin="builtin",
        )
        assert result.ok is False
        assert "reserved" in result.error
        assert _read_installed("spoofed-builtin") is None
