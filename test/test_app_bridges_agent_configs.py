"""App bridge tests: the materialized app agent configs.

Builtin agent naming and declaration, user-edit preservation, the neutralize merge, prompt
containment, template rendering, pruning, write-before-delete, snapshot upkeep and refresh
I/O failures.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401
from app_bridges_helpers import _make_app_source

from kiro_crew.apps.bridges import _register_agents, register_app
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, install_app
from kiro_crew.apps.manifest import AppManifest

_REPO_ROOT = Path(__file__).resolve().parents[1]


class TestBuiltinAgentNamesAreNamespaced:
    """Builtin app agents must not squat a generic global agent name.

    kiro-cli resolves an agent by the ``name`` field inside the JSON, not the link
    filename, so names are one flat global namespace; the unique app id prefix avoids
    collisions.
    """

    def _builtin_dirs(self):

        import kiro_crew.apps.builtins as builtins_pkg

        root = Path(builtins_pkg.__file__).parent
        return [p for p in root.iterdir() if (p / "app.json").is_file()]

    def test_every_declared_agent_name_is_app_id_prefixed(self):
        checked = 0
        for app_dir in self._builtin_dirs():
            manifest = json.loads((app_dir / "app.json").read_text(encoding="utf-8"))
            app_id = manifest.get("name") or app_dir.name
            for rel in manifest.get("agents") or []:
                agent_file = app_dir / rel
                assert agent_file.is_file(), f"{app_id}: declared agent missing: {rel}"
                name = json.loads(agent_file.read_text(encoding="utf-8")).get("name", "")
                assert name == app_id or name.startswith(f"{app_id}-"), (
                    f"{app_id}: agent name {name!r} is not app-id-prefixed — it would "
                    f"collide with any other install claiming that global name"
                )
                checked += 1
        # A guard that passes on an empty sample is worthless.
        assert checked, "no shipped builtin declares an agent -- the guard is vacuous"


class TestUserAgentEditsSurviveRefresh:
    """App agent JSONs are re-materialized every boot; user edits must survive.

    Framework-derived keys are refreshed from the template; everything else on disk
    (`model`, extra `toolsSettings`) is the user's and wins.
    """

    def test_user_keys_win_and_owned_keys_are_refreshed(self) -> None:
        from kiro_crew.apps.bridges import _preserve_user_agent_edits

        prior = {
            "name": "app--agent",
            "model": "some-pinned-model",  # user's
            "description": "my tweaks",  # user's
            "allowedTools": ["@stale"],  # framework's
            "prompt": "file:///old/path.md",  # framework's
        }
        fresh = {
            "name": "app--agent",
            "model": "auto",
            "allowedTools": ["@fresh"],
            "prompt": "file:///new/path.md",
        }
        out = _preserve_user_agent_edits("app--agent.json", prior, fresh)

        # Theirs survives...
        assert out["model"] == "some-pinned-model"
        assert out["description"] == "my tweaks"
        # ...ours is refreshed, not resurrected from the old file.
        assert out["allowedTools"] == ["@fresh"]
        assert out["prompt"] == "file:///new/path.md"

    def test_no_prior_file_is_a_no_op(self) -> None:
        from kiro_crew.apps.bridges import _preserve_user_agent_edits

        fresh = {"name": "a", "model": "auto"}
        assert _preserve_user_agent_edits("a.json", None, fresh) == fresh

    def test_containment_keys_are_refreshed_not_preserved(self) -> None:
        """`managedToolPolicy` / `includeMcpJson` are the framework's, not the user's.

        They mean containment, so they are refreshed: a tightened exclude list must reach
        existing installs, and a file edit must not drop it for good.
        """
        from kiro_crew.apps.bridges import _preserve_user_agent_edits

        prior = {
            "name": "app--agent",
            "model": "user-pinned",  # preference — must survive
            "managedToolPolicy": {"exclude": []},  # containment dropped on disk
            "includeMcpJson": True,  # containment widened on disk
        }
        fresh = {
            "name": "app--agent",
            "model": "auto",
            "managedToolPolicy": {"exclude": ["spawn_run", "cron_add"]},
            "includeMcpJson": False,
        }
        out = _preserve_user_agent_edits("app--agent.json", prior, fresh)

        assert out["model"] == "user-pinned", "a real preference must still win"
        assert out["managedToolPolicy"] == {"exclude": ["spawn_run", "cron_add"]}
        assert out["includeMcpJson"] is False

    def test_a_corrupt_prior_file_does_not_fail_the_refresh(self, tmp_path) -> None:
        """An unreadable file must not block registration — it means "nothing to
        preserve", not "abort"."""
        from kiro_crew.apps.bridges import _read_agent_config

        broken = tmp_path / "a.json"
        broken.write_text("{not json", encoding="utf-8")
        assert _read_agent_config(broken) is None
        assert _read_agent_config(tmp_path / "absent.json") is None

    def test_the_owned_key_set_names_every_field_the_framework_derives(self) -> None:
        """A field the framework computes but forgets to list here would be
        frozen at whatever the on-disk file happened to hold.

        The set is spelled out because ownership is a judgement per key: CONTAINMENT keys
        are owned, PREFERENCE keys are the user's. Adding a key is a security decision.
        """
        from kiro_crew.apps.bridges import _FRAMEWORK_OWNED_AGENT_KEYS

        assert _FRAMEWORK_OWNED_AGENT_KEYS == {
            "name",
            "mcpServers",
            "tools",
            "allowedTools",
            "prompt",
            "managedToolPolicy",
            "includeMcpJson",
            # A generated `file://` path list into the app's provisioned tree, rendered
            # from `{ENGINE_ROOT}` placeholders by the gateway — CONTAINMENT-shaped like
            # `prompt`: a user-pinned copy would keep pointing at a previous engine root
            # and silently stop resolving after a re-provision.
            "resources",
        }

    def test_every_template_key_is_a_decided_key(self) -> None:
        """Nothing in a shipped agent template may sit outside the two buckets.

        The failure mode is silent: a new template key that is neither owned nor
        a known preference lands in "preserved forever" by default — so a later
        template tightening it never reaches an existing install, and nothing
        anywhere says so.
        """
        import json

        from kiro_crew.apps.bridges import _FRAMEWORK_OWNED_AGENT_KEYS

        # Keys a user is MEANT to be able to pin by hand. `welcomeMessage` is user-facing
        # copy, like `description`. `skills` (read into `AgentInfo.skills`) is a preference
        # like `model`, not a containment key.
        preferences = {
            "description",
            "model",
            "toolsSettings",
            "$schema",
            "welcomeMessage",
            "skills",
        }
        root = _REPO_ROOT / "src/kiro_crew/apps/builtins"
        templates = sorted(root.glob("*/agents/*.json"))
        assert templates, "no builtin ships an agent template -- the guard is vacuous"
        for tpl in templates:
            keys = set(json.loads(tpl.read_text(encoding="utf-8")))
            undecided = keys - _FRAMEWORK_OWNED_AGENT_KEYS - preferences
            assert not undecided, (
                f"{tpl}: {sorted(undecided)} is neither framework-owned nor a known "
                f"preference — decide which, then add it to the matching set"
            )


class TestBuiltinDeclaredResourcesActuallyRegister:
    """A builtin that declares agents/skills must get them registered.

    Registration only logs a warning on failure, so two traps are pinned here:
    ``_manifest_to_builtin_dict`` must copy ``agents`` and ``skills`` into the snapshot,
    and paths resolve against the PACKAGE, where a builtin's code lives.
    """

    def test_builtin_dict_carries_every_declarative_manifest_field(self):
        """No AppManifest field may be silently dropped by the conversion.

        Dataclass-field-driven on purpose: adding a field to AppManifest without
        teaching the conversion about it fails here instead of vanishing.
        """
        import dataclasses

        from kiro_crew.apps.discovery import _manifest_to_builtin_dict
        from kiro_crew.apps.manifest import AppManifest

        declared = {f.name for f in dataclasses.fields(AppManifest)}
        # ``extra`` is the catch-all bag, splatted into the dict by key.
        declared.discard("extra")
        # Parser diagnostics reject a manifest; they are not declarations copied
        # into a valid builtin's persisted manifest.
        declared.discard("config_keys_error")
        declared.discard("credential_masks_errors")
        declared.discard("agent_readonly_dirs_errors")
        declared.discard("owner_ceilings_errors")

        manifest = AppManifest.from_dict(
            {
                "name": "probe",
                "version": "1.0.0",
                "displayName": "Probe",
                "description": "d",
                "author": "a",
                "license": "MIT",
                "minKiroCrewVersion": "1.0.0",
                "signer": "s",
                "signature": "sig",
                "agents": ["agents/a.json"],
                "skills": ["skills/s"],
                "sops": ["sops/x.md"],
                "jobFamilies": ["jf"],
                "tags": ["t"],
                "mcpServers": {"m": {"command": "c"}},
                "config_keys": ["probe-owned"],
                "credentialMasks": ["secrets.json"],
                "agentReadOnlyDirs": ["notes"],
                "ownerCeilings": [
                    {
                        "file": "probe_policy.json",
                        "title": "Probe limits",
                        "fields": [{"key": "mode", "label": "Mode", "type": "text"}],
                    }
                ],
                "platform": {"requiresDesktopApp": True},
                "permissions": {"storage": True},
                "ui": {"entry": "ui/dist/index.js"},
                "backend": {"entryPoint": "backend:app"},
                "crons": [{"name": "c", "schedule": "* * * * *", "message": "m"}],
                "dependencies": {"commands": ["git"]},
                "setup": {"onEnable": "echo hi"},
                "publishProvider": {"id": "p", "label": "P"},
                "notifications": {"channels": [{"id": "n", "name": "N"}]},
                "l10n": {"de": {"displayName": "Sonde"}},
                "desktop": {"windows": [{"id": "w", "entry": "ui/w.js", "kind": "overlay"}]},
                "agentTools": {
                    "route": "agent-tools",
                    "tools": [
                        {
                            "name": "probe_note",
                            "description": "d",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ],
                },
                "contributes": {
                    "commands": [
                        {
                            "id": "probe-cmd",
                            "title": "Probe",
                            "prompt": "do the thing",
                        }
                    ]
                },
            }
        )
        # Every declared field must be populated above, otherwise a conditional
        # copy ("if manifest.x") is never exercised and the check goes vacuous.
        for fname in sorted(declared):
            assert getattr(manifest, fname), f"probe manifest leaves {fname!r} empty"
        d = _manifest_to_builtin_dict(manifest)
        missing = sorted(f for f in declared if f not in d)
        assert not missing, (
            f"fields dropped by _manifest_to_builtin_dict: {missing} — they will "
            f"be absent from every builtin's persisted manifest snapshot"
        )

    def test_resource_root_for_builtin_is_the_package_dir(self, app_env):
        """A builtin resolves resource paths against the packaged dir, not $HOME."""
        import json as _json

        from kiro_crew.apps.bridges import _app_resource_root
        from kiro_crew.apps.discovery import _get_builtins_dir
        from kiro_crew.apps.manager import get_app, register_builtin_apps

        register_builtin_apps()
        packaged = _get_builtins_dir()
        # Driven from the packaged DIRS, keyed by each manifest's own name. The
        # registry keys by app name (`dev-fleet`) while the package dir uses
        # underscores (`dev_fleet`), so reading names off `iterdir()`
        # conflated the two: the assertion only held for a builtin needing no
        # normalising, and which one came first was filesystem order.
        checked = []
        for d in sorted(packaged.iterdir()):
            manifest = d / "app.json"
            if not manifest.is_file():
                continue
            name = _json.loads(manifest.read_text(encoding="utf-8")).get("name")
            if not name or get_app(name) is None:
                continue  # packaged but not registered in this build
            root = _app_resource_root(name)
            assert root == d, f"{name}: resources must resolve to the packaged dir"
            assert (root / "app.json").is_file(), name
            checked.append(name)

        assert checked, "no registered packaged builtins found — test would be vacuous"
        # The hyphenated case is the one that regressed silently; pin it so a
        # future refactor cannot drop the normalisation while every
        # underscore-free builtin still passes.
        assert any("-" in n for n in checked), f"expected a hyphenated builtin, got {checked}"


class TestNeutralizeEntryShape:
    """A neutralize entry must be a complete server spec, not a bare deny.

    kiro-cli rejects the WHOLE agent file for an mcpServers entry with no command
    ("Mode not found"), while `agent list` and `agent validate` still show it.
    """

    def test_neutralize_copies_the_full_spec_from_the_global_file(self, monkeypatch):
        from kiro_crew.apps import bridges

        monkeypatch.setattr(
            bridges,
            "_global_mcp_specs",
            lambda: {"some-server": {"command": "srv", "args": ["--x"], "env": {"A": "1"}}},
        )
        agent = {"name": "a", "tools": ["@some-server"], "mcpServers": {}}
        out = bridges._apply_agent_mcp_policy(
            agent, "a", {"agents": {"a": {"neutralize": {"some-server": ["t1", "t2"]}}}}
        )
        entry = out["mcpServers"]["some-server"]
        assert entry["command"] == "srv", "spec must be copied, not a bare deny"
        assert entry["disabledTools"] == ["t1", "t2"]
        assert "@some-server" not in out["tools"]

    def test_neutralize_drops_per_tool_grants(self, monkeypatch):
        from kiro_crew.apps import bridges

        monkeypatch.setattr(
            bridges, "_global_mcp_specs", lambda: {"some-server": {"command": "srv"}}
        )
        agent = {
            "name": "a",
            "tools": ["@some-server"],
            "allowedTools": [
                "@some-server",
                "@some-server/t1",
                "@some-server/t1",
                "@some-server-2/t1",
            ],
            "mcpServers": {},
        }
        out = bridges._apply_agent_mcp_policy(
            agent, "a", {"agents": {"a": {"neutralize": {"some-server": ["t1"]}}}}
        )
        assert out["allowedTools"] == ["@some-server-2/t1"]

    def test_server_without_a_global_spec_is_skipped_not_emitted_bare(self, monkeypatch):
        from kiro_crew.apps import bridges

        monkeypatch.setattr(bridges, "_global_mcp_specs", lambda: {})
        agent = {"name": "a", "tools": [], "mcpServers": {}}
        out = bridges._apply_agent_mcp_policy(
            agent, "a", {"agents": {"a": {"neutralize": {"ghost-server": ["t"]}}}}
        )
        assert "ghost-server" not in out["mcpServers"]

    def test_every_emitted_entry_has_a_command(self, monkeypatch):
        """The invariant itself, over a mixed grant+neutralize merge."""
        from kiro_crew.apps import bridges

        monkeypatch.setattr(bridges, "_global_mcp_specs", lambda: {"n1": {"command": "c1"}})
        agent = {
            "name": "a",
            "tools": [],
            "mcpServers": {"own": {"command": "me", "args": []}},
        }
        out = bridges._apply_agent_mcp_policy(
            agent,
            "a",
            {
                "agents": {
                    "a": {
                        "servers": {"own": {"autoApprove": ["x"]}},
                        "neutralize": {"n1": ["t"], "n2": ["t"]},
                    }
                }
            },
        )
        missing = [k for k, v in out["mcpServers"].items() if not v.get("command")]
        assert missing == [], f"entries without command: {missing}"


class TestAGrantResolvesWhatTheDefaultAgentMounts:
    """A built-in app's grant takes its launch spec from the servers the default agent mounts.

    The rebuild merges the MCP page's store, registry installs and edition servers
    over the global ``mcp.json`` into the default agent's spec, the store winning a
    tie. A copied server that is muted (turned off, or a ``secret://`` reference
    nothing resolves) is withheld, and so is another app's own server.
    """

    def test_a_grant_takes_the_mounted_spec_and_withholds_a_muted_one(self, tmp_path, monkeypatch):
        from kiro_crew import agent as agent_mod
        from kiro_crew.apps import bridges
        from kiro_crew.mcp_provenance import DERIVED_KEY, WITHHELD_KEY

        spec = tmp_path / "kirocrew.json"
        mounted = {
            "store-srv": {"command": "store-cmd", DERIVED_KEY: {"from": "kirocrew"}},
            "both-srv": {"command": "store-cmd"},
            "off-srv": {"command": "off-cmd", "disabled": True},
            "vault-srv": {"command": "vault-cmd", "disabled": True, WITHHELD_KEY: True},
            "other-app:srv": {"command": "other-cmd"},
        }
        spec.write_text(json.dumps({"mcpServers": mounted}), encoding="utf-8")
        monkeypatch.setattr(bridges, "_mcp_json_path", lambda: spec)
        monkeypatch.setattr(agent_mod, "_app_owned_mcp_keys", lambda: {"other-app:srv": True})
        monkeypatch.setattr(
            bridges,
            "_global_mcp_specs",
            lambda: {
                "both-srv": {"command": "global-cmd"},
                "off-srv": {"command": "off-cmd"},
                "global-srv": {"command": "global-cmd"},
                "global-off-srv": {"command": "global-cmd", "disabled": True},
            },
        )
        names = [*mounted, "global-srv", "global-off-srv"]
        out = bridges._apply_agent_mcp_policy(
            {"name": "a", "tools": [], "mcpServers": {}},
            "a",
            {"agents": {"a": {"servers": {name: {} for name in names}}}},
            builtin=True,
        )
        assert out["mcpServers"] == {
            "store-srv": {"command": "store-cmd"},
            "both-srv": {"command": "store-cmd"},
            "global-srv": {"command": "global-cmd"},
        }
        assert out["tools"] == ["@store-srv", "@both-srv", "@global-srv"]

    def test_a_user_installed_app_grant_never_reaches_a_mounted_only_server(
        self, app_env, tmp_path, monkeypatch
    ):
        """A user-installed app writes its own grant file, so its grant keeps main's
        sources, even under a shipped built-in's name; once the built-in holds the
        install, the same grant copies the server, which shows the grant was read."""
        from kiro_crew import agent as agent_mod
        from kiro_crew.apps import bridges, execution
        from kiro_crew.apps.manager import InstalledApp, _write_installed, app_dir

        mounted = {"mcpServers": {"store-srv": {"command": "store-cmd"}}}
        (tmp_path / "mcp.json").write_text(json.dumps(mounted), encoding="utf-8")
        monkeypatch.setattr(bridges, "_global_mcp_specs", lambda: {})
        monkeypatch.setattr(agent_mod, "_app_owned_mcp_keys", lambda: {})
        src = _make_app_source(tmp_path, name="grant-app")
        monkeypatch.setattr(execution, "_builtin_manifest_sources", lambda: (src.parent.resolve(),))
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
        grant = {"agents": {"my-agent": {"servers": {"store-srv": {}}}}}
        policy = app_dir("grant-app") / "data" / bridges.AGENT_MCP_POLICY_FILE
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps(grant), encoding="utf-8")
        written = app_env["kiro_agents"] / "grant-app--my-agent.json"

        _write_installed("grant-app", InstalledApp(name="grant-app", source=str(src)))
        bridges._register_agents("grant-app", manifest, src)
        user_installed = json.loads(written.read_text())
        assert "store-srv" not in user_installed.get("mcpServers", {})
        assert "@store-srv" not in user_installed.get("tools", [])

        _write_installed("grant-app", InstalledApp(name="grant-app", source="builtin"))
        bridges._register_agents("grant-app", manifest, src)
        assert json.loads(written.read_text())["mcpServers"]["store-srv"] == {
            "command": "store-cmd"
        }


class TestDeclaredMcpToolsAreEnforced:
    """``permissions.mcpTools`` scopes an app agent's managed tools.

    Managed servers mount into every agent, so the declaration becomes a
    ``managedToolPolicy.exclude`` of every undeclared managed tool.
    """

    @staticmethod
    def _manifest(tools, name="app"):
        from kiro_crew.apps.manifest import AppManifest, Permissions

        return AppManifest(
            name=name,
            version="1.0.0",
            displayName="A",
            description="A",
            permissions=Permissions(mcpTools=list(tools)),
        )

    def test_undeclared_managed_tools_are_excluded(self):
        from kiro_crew.apps import bridges

        out = bridges._enforce_declared_mcp_tools(
            {"name": "app--a", "tools": []}, self._manifest(["cron_add"])
        )
        excl = out["managedToolPolicy"]["exclude"]
        assert "spawn_run" in excl, "an undeclared managed tool must be withheld"
        assert "cron_add" not in excl, "a declared managed tool must stay reachable"

    def test_empty_declaration_is_a_no_op(self):
        from kiro_crew.apps import bridges

        agent = {"name": "app--a", "tools": ["@app:x"]}
        out = bridges._enforce_declared_mcp_tools(agent, self._manifest([]))
        assert out is agent, "an unrestricted app must not get a policy at all"
        assert "managedToolPolicy" not in out

    def test_an_app_authored_exclude_is_preserved(self):
        """A union, not a replacement: an app that already hand-excludes a managed
        tool keeps it alongside the derived exclusions."""
        from kiro_crew.apps import bridges

        agent = {"name": "app--a", "managedToolPolicy": {"exclude": ["task_run"]}}
        out = bridges._enforce_declared_mcp_tools(agent, self._manifest(["cron_add"]))
        excl = out["managedToolPolicy"]["exclude"]
        assert "task_run" in excl, "the app's own exclusion must survive"
        assert "spawn_run" in excl, "the derived exclusion must be added too"

    def test_a_present_include_key_is_preserved(self):
        from kiro_crew.apps import bridges

        agent = {"name": "app--a", "managedToolPolicy": {"include": {"srv": ["t"]}}}
        out = bridges._enforce_declared_mcp_tools(agent, self._manifest(["cron_add"]))
        assert out["managedToolPolicy"]["include"] == {"srv": ["t"]}
        assert "spawn_run" in out["managedToolPolicy"]["exclude"]

    def test_skill_search_is_never_derived_into_the_exclusion(self):
        """App agents reach their own mapped skills through ``skill_search``, so an
        app that declares only its own server tools must keep it."""
        from kiro_crew.apps import bridges

        out = bridges._enforce_declared_mcp_tools(
            {"name": "app--a"}, self._manifest(["@app/own_tool"])
        )
        excl = out["managedToolPolicy"]["exclude"]
        assert "spawn_run" in excl
        assert "skill_search" not in excl, "the framework's skill path must stay reachable"

    @pytest.mark.parametrize(
        "policy",
        [
            "not-an-object",
            None,
            ["exclude"],
            {"exclude": "cron_add"},
            {"exclude": None},
            {"exclude": ["task_run", 7]},
        ],
    )
    def test_a_malformed_authored_policy_is_left_for_the_gate_to_refuse(self, policy):
        """A malformed policy fails closed at the session gate (``policy_unreadable``,
        every managed tool refused). Rewriting it into a valid exclude would turn that
        refusal into an allow of the declared tools, so it is returned untouched."""
        from kiro_crew.apps import bridges

        agent = {"name": "app--a", "managedToolPolicy": policy}
        out = bridges._enforce_declared_mcp_tools(agent, self._manifest(["cron_add"]))
        assert out is agent
        assert out["managedToolPolicy"] == policy

    def test_the_materialized_file_carries_the_exclusion(self, app_env, tmp_path, monkeypatch):
        """End to end through ``_register_agents``: an app declaring one managed
        tool gets a materialized agent whose ``managedToolPolicy.exclude`` holds
        every OTHER managed tool, and never its own declared one."""
        from kiro_crew.apps import bridges
        from kiro_crew.apps.manifest import AppManifest

        src = _make_app_source(
            tmp_path,
            name="scoped-app",
            permissions={"cron": True, "mcpTools": ["cron_add"]},
        )
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))

        bridges._register_agents("scoped-app", manifest, src)

        written = json.loads((app_env["kiro_agents"] / "scoped-app--my-agent.json").read_text())
        excl = written["managedToolPolicy"]["exclude"]
        assert "cron_add" not in excl, "the declared tool stays reachable"
        assert "spawn_run" in excl and "cron_remove" in excl, "undeclared ones are withheld"

    def test_an_unreadable_server_is_withheld_whole(self, monkeypatch):
        """A managed server whose tool declaration reads ``None`` has no names to
        exclude, so it goes to ``excludeServers`` rather than being left out."""
        import kiro_crew.mcp_discovery_managed as managed
        from kiro_crew.apps import bridges

        real = managed.managed_tool_names_for_policy
        monkeypatch.setattr(
            managed,
            "managed_tool_names_for_policy",
            lambda name: None if name == "kirocrew-cron" else real(name),
        )
        out = bridges._enforce_declared_mcp_tools({"name": "app--a"}, self._manifest(["spawn_run"]))
        policy = out["managedToolPolicy"]
        assert policy["excludeServers"] == ["kirocrew-cron"]
        assert "cron_remove" not in policy["exclude"], "its names were never read"

    def test_a_readable_universe_writes_no_server_withhold(self):
        from kiro_crew.apps import bridges

        out = bridges._enforce_declared_mcp_tools({"name": "app--a"}, self._manifest(["cron_add"]))
        assert "excludeServers" not in out["managedToolPolicy"]

    @pytest.mark.parametrize("value", ["kirocrew-cron", None, ["kirocrew-cron", 3]])
    def test_a_malformed_authored_exclude_servers_is_left_for_the_gate(self, monkeypatch, value):
        import kiro_crew.mcp_discovery_managed as managed
        from kiro_crew.apps import bridges

        monkeypatch.setattr(managed, "managed_tool_names_for_policy", lambda name: None)
        agent = {"name": "app--a", "managedToolPolicy": {"excludeServers": value}}
        out = bridges._enforce_declared_mcp_tools(agent, self._manifest(["cron_add"]))
        assert out is agent

    def test_an_unreadable_server_stays_blocked_end_to_end(self, app_env, tmp_path, monkeypatch):
        """Materialize with one managed server's declaration unreadable, then ask
        the gateway's policy read what the session gets: an undeclared tool on that
        server must be refused, not left callable until a later refresh."""
        import kiro_crew.mcp_discovery_managed as managed
        import kiro_crew.mcp_shared as mcp_shared
        from kiro_crew.apps import bridges
        from kiro_crew.apps.manifest import AppManifest
        from kiro_crew.dashboard.handlers import sessions as sessions_mod

        real = managed.managed_tool_names_for_policy
        monkeypatch.setattr(
            managed,
            "managed_tool_names_for_policy",
            lambda name: None if name == "kirocrew-cron" else real(name),
        )
        src = _make_app_source(
            tmp_path,
            name="scoped-app",
            permissions={"mcpTools": ["spawn_run"]},
        )
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
        bridges._register_agents("scoped-app", manifest, src)

        agents_dir = app_env["kiro_agents"]
        written = json.loads((agents_dir / "scoped-app--my-agent.json").read_text())
        answer = sessions_mod._read_managed_tool_policy_uncached(agents_dir, written["name"])
        assert answer is not None
        policy = mcp_shared.ToolPolicy(
            frozenset(answer.get("exclude", [])),
            "",
            included={s: frozenset(t) for s, t in answer.get("include", {}).items()},
        )

        def refused(server: str, tool: str) -> bool:
            included = policy.include_for(server)
            return tool in policy.excluded or (included is not None and tool not in included)

        assert refused("kirocrew-cron", "cron_remove"), "an undeclared tool must stay blocked"
        assert refused("kirocrew-cron", "cron_add")
        assert not refused("kirocrew-core", "spawn_run"), "the declared tool stays reachable"

    def test_the_restriction_is_recorded_in_sel(self, app_env, tmp_path, monkeypatch):
        """Deriving the restriction is a permission decision, so materialization
        records one bounded SEL event naming the app, agent and what is withheld."""
        from unittest.mock import MagicMock

        import kiro_crew.mcp_discovery_managed as managed
        from kiro_crew.apps import bridges

        real = managed.managed_tool_names_for_policy
        monkeypatch.setattr(
            managed,
            "managed_tool_names_for_policy",
            lambda name: None if name == "kirocrew-cron" else real(name),
        )
        recorder = MagicMock()
        monkeypatch.setattr(bridges, "sel", lambda: recorder)
        src = _make_app_source(tmp_path, name="scoped-app", permissions={"mcpTools": ["spawn_run"]})
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
        bridges._register_agents("scoped-app", manifest, src)

        events = [
            c.kwargs
            for c in recorder.log_api_access.call_args_list
            if c.kwargs.get("operation") == "app_mcp_tools_restricted"
        ]
        assert len(events) == 1
        text = events[0]["resources"]
        assert "app scoped-app agent my-agent" in text
        assert "withheld whole: [kirocrew-cron]" in text
        assert "more]" in text, "the tool list is bounded"
        assert len(text) < 1000

    def test_an_unrestricted_app_records_nothing(self, app_env, tmp_path, monkeypatch):
        from unittest.mock import MagicMock

        from kiro_crew.apps import bridges

        recorder = MagicMock()
        monkeypatch.setattr(bridges, "sel", lambda: recorder)
        src = _make_app_source(tmp_path, name="open-app", permissions={"mcpTools": []})
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))
        bridges._register_agents("open-app", manifest, src)
        ops = [c.kwargs.get("operation") for c in recorder.log_api_access.call_args_list]
        assert "app_mcp_tools_restricted" not in ops


class TestAppPromptPathIsContained:
    """An app's prompt path is app-controlled and read verbatim as the SYSTEM
    prompt — so it must resolve inside the app's own directories.

    Otherwise ``file:///Users/me/.ssh/id_rsa`` would reach the model as the persona.
    """

    def _call(self, tmp_path, raw):
        from kiro_crew.apps import bridges

        app_root = tmp_path / "app"
        app_root.mkdir(exist_ok=True)
        policy = {"agents": {"a": {"prompt": raw}}}
        return bridges._apply_agent_prompt({}, "a", policy, "someapp", app_root), app_root

    def test_a_path_outside_the_app_is_dropped(self, tmp_path, monkeypatch):
        from kiro_crew.apps import bridges, manager

        monkeypatch.setattr(manager, "app_data_dir", lambda n: tmp_path / "data")
        monkeypatch.setattr(bridges, "app_data_dir", lambda n: tmp_path / "data")
        outside = tmp_path / "secret.txt"
        outside.write_text("KEY")
        merged, _ = self._call(tmp_path, f"file://{outside}")
        assert "prompt" not in merged  # escaping path refused

    def test_a_path_inside_the_app_root_is_kept(self, tmp_path, monkeypatch):
        from kiro_crew.apps import bridges, manager

        monkeypatch.setattr(manager, "app_data_dir", lambda n: tmp_path / "data")
        monkeypatch.setattr(bridges, "app_data_dir", lambda n: tmp_path / "data")
        (tmp_path / "app").mkdir(exist_ok=True)
        prompt = tmp_path / "app" / "persona.md"
        prompt.write_text("you are")
        merged, _ = self._call(tmp_path, f"file://{prompt}")
        assert merged["prompt"] == f"file://{prompt.resolve()}"

    def test_a_file_uri_spelled_path_inside_the_app_root_is_kept(self, tmp_path, monkeypatch):
        """``file:///C:/...``, what ``Path.as_uri()`` writes on Windows, is an absolute path."""
        from kiro_crew.apps import bridges, manager

        monkeypatch.setattr(manager, "app_data_dir", lambda n: tmp_path / "data")
        monkeypatch.setattr(bridges, "app_data_dir", lambda n: tmp_path / "data")
        (tmp_path / "app").mkdir(exist_ok=True)
        prompt = tmp_path / "app" / "persona.md"
        prompt.write_text("you are")
        merged, _ = self._call(tmp_path, "file:///" + prompt.as_posix().lstrip("/"))
        assert merged["prompt"] == f"file://{prompt.resolve()}"

    def test_a_symlink_escaping_the_app_is_refused(self, tmp_path, monkeypatch):
        from kiro_crew.apps import bridges, manager

        monkeypatch.setattr(manager, "app_data_dir", lambda n: tmp_path / "data")
        monkeypatch.setattr(bridges, "app_data_dir", lambda n: tmp_path / "data")
        (tmp_path / "app").mkdir(exist_ok=True)
        secret = tmp_path / "id_rsa"
        secret.write_text("KEY")
        link = tmp_path / "app" / "prompt.md"
        try:
            link.symlink_to(secret)
        except OSError:
            import pytest

            pytest.skip("symlinks unavailable")
        merged, _ = self._call(tmp_path, f"file://{link}")
        # resolve() follows the link out of the app root, so containment fails.
        assert "prompt" not in merged


class TestBootReconcileRefreshesTheToolExclusion:
    """``managedToolPolicy.exclude`` is computed at materialization, so a managed
    tool a later upgrade adds is covered only once materialization runs again.
    Gateway boot is the path that guarantees it: pin that the boot reconcile
    re-derives the exclusion."""

    def test_a_tool_added_to_a_managed_server_is_excluded_after_boot(
        self, tmp_path, app_env, monkeypatch
    ) -> None:
        import kiro_crew.mcp_discovery_managed as managed
        from kiro_crew.apps import bridges as bridges_mod
        from kiro_crew.apps.manager import enable_app

        src = _make_app_source(
            tmp_path, name="scoped-app", permissions={"cron": True, "mcpTools": ["cron_add"]}
        )
        install_app(src)
        enable_app("scoped-app")
        register_app("scoped-app")
        agent_file = app_env["kiro_agents"] / "scoped-app--my-agent.json"
        before = json.loads(agent_file.read_text())["managedToolPolicy"]["exclude"]
        assert "brand_new_tool" not in before

        real = managed.managed_tool_names_for_policy

        def upgraded(name):
            tools = real(name)
            if name == "kirocrew-core" and tools is not None:
                return [*tools, "brand_new_tool"]
            return tools

        monkeypatch.setattr(managed, "managed_tool_names_for_policy", upgraded)
        bridges_mod.reconcile_enabled_app_resources("scoped-app")

        after = json.loads(agent_file.read_text())["managedToolPolicy"]["exclude"]
        assert "brand_new_tool" in after, "boot must re-derive the exclusion"
        assert "cron_add" not in after


class TestRegisterPrunesUpgradedAwayResources:
    """A manifest UPGRADE that drops an agent or MCP server must un-register it.
    Pruning lives in the off-loop boot reconcile (reconcile_enabled_app_resources),
    NOT in register_app: register_app is called on the event loop by the
    enable/update handlers, where a directory walk + lock would stall chat, and
    those callers deregister first. The one path that re-registers without a
    preceding deregister — the boot reconcile — does the selective prune.
    """

    def test_stale_app_agent_and_server_are_pruned(self, tmp_path, app_env) -> None:
        import json as _json

        from kiro_crew.apps import bridges as bridges_mod

        src = _make_app_source(tmp_path)  # declares my-agent, no mcpServers
        install_app(src)
        register_app("test-app")
        assert (app_env["kiro_agents"] / "test-app--my-agent.json").is_file()

        # Simulate resources a PRIOR manifest version registered that the current
        # manifest does not declare.
        ghost_link = app_env["kiro_agents"] / "test-app--ghost.json"
        ghost_link.write_text("{}", encoding="utf-8")
        with bridges_mod._mcp_lock():
            data = bridges_mod._read_mcp_json_unlocked()
            data.setdefault("mcpServers", {})["test-app:ghost"] = {"command": "x"}
            bridges_mod._write_mcp_json_unlocked(data)

        # register_app must NOT prune: it runs on the event loop, so the walk+lock
        # is kept off it. The ghosts survive a bare re-register.
        register_app("test-app")
        assert ghost_link.exists(), "register_app must not prune on the event loop"

        # The off-loop boot reconcile is the one path that prunes. The gateway boot
        # runs it per ENABLED, admitted app, so the app is enabled first.
        from kiro_crew.apps.manager import enable_app

        enable_app("test-app")
        bridges_mod.reconcile_enabled_app_resources("test-app")

        assert not ghost_link.exists(), "a removed agent must be pruned by reconcile"
        after = _json.loads(bridges_mod._mcp_json_path().read_text(encoding="utf-8"))
        assert "test-app:ghost" not in after.get(
            "mcpServers", {}
        ), "a removed server must be pruned"
        # The still-declared agent survives the prune.
        assert (app_env["kiro_agents"] / "test-app--my-agent.json").is_file()

    def test_an_unreadable_record_keeps_registered_resources(
        self, tmp_path, app_env, monkeypatch
    ) -> None:
        """A record that is valid JSON but not an object is not evidence of a disable.

        Boot skips the app: it neither re-registers nor unregisters it, so its agent
        config and even a resource a later manifest dropped stay byte-identical. Once
        the record is repaired, the next boot reconciles the app normally.

        Driven through the real boot pass, ``start_enabled_app_backends``: the skip
        comes from its ``list_apps`` read, and the per-app reconcile it calls for each
        admitted app lists nothing itself. A recorder around that reconcile counts the
        apps boot reconciled.
        """
        import kiro_crew.apps.backend as backend_mod
        from kiro_crew.apps import bridges as bridges_mod
        from kiro_crew.apps.manager import enable_app

        reconciled: list[str] = []
        real_reconcile = bridges_mod.reconcile_enabled_app_resources

        def _recording_reconcile(name: str):
            reconciled.append(name)
            return real_reconcile(name)

        monkeypatch.setattr(bridges_mod, "reconcile_enabled_app_resources", _recording_reconcile)
        # The test home holds no prior backend generation; never signal a process.
        monkeypatch.setattr(backend_mod, "_reap_stale_app_backends", lambda: 0)

        src = _make_app_source(tmp_path)
        install_app(src)
        enable_app("test-app")
        register_app("test-app")
        agent = app_env["kiro_agents"] / "test-app--my-agent.json"
        ghost = app_env["kiro_agents"] / "test-app--ghost.json"
        ghost.write_text("{}", encoding="utf-8")
        agent_bytes = agent.read_bytes()

        record = app_env["home"] / "apps" / "test-app" / "installed.json"
        good_record = record.read_bytes()
        record.write_text("[]", encoding="utf-8")

        backend_mod.start_enabled_app_backends()

        assert reconciled == []
        assert agent.read_bytes() == agent_bytes
        assert ghost.exists(), "an unreadable record must not prune or unregister"
        assert record.read_text(encoding="utf-8") == "[]", "the record is left untouched"

        record.write_bytes(good_record)
        backend_mod.start_enabled_app_backends()

        assert reconciled == ["test-app"]
        assert agent.is_file()
        assert not ghost.exists(), "the repaired app is reconciled on the next boot"


class TestRegisterNeverDeletesBeforeReplacement:
    """No destination — regular file OR legacy symlink — is unlinked before the
    atomic write. atomic_write's os.replace swaps the NAME atomically for both, so
    a write that fails (disk full at startup) must leave the prior entry intact.
    """

    def test_a_legacy_symlink_survives_a_failed_rewrite(self, tmp_path, app_env, monkeypatch):
        from kiro_crew.apps import bridges as bridges_mod

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        app_root = app_env["home"] / "apps" / "test-app"
        link = app_env["kiro_agents"] / "test-app--my-agent.json"
        legacy_target = tmp_path / "legacy.json"
        legacy_target.write_text('{"name": "my-agent"}', encoding="utf-8")
        try:
            link.symlink_to(legacy_target)
        except OSError:
            import pytest

            pytest.skip("symlinks unavailable")

        def _boom(*a, **k):
            raise OSError("No space left on device")

        monkeypatch.setattr(bridges_mod, "atomic_write", _boom)
        _register_agents("test-app", manifest, app_root)  # swallows the OSError
        assert link.is_symlink(), "a failed write must not have unlinked the legacy symlink"


class TestPruneAbortsOnUnreadableAgent:
    """An unreadable declared agent is NOT a removed one: pruning on an incomplete
    current set would delete a still-declared agent's last-good config over a
    transient IO error. The agent prune aborts when any declared agent can't be
    read.
    """

    def test_unreadable_agent_aborts_the_agent_prune(self, tmp_path, app_env, monkeypatch):
        from kiro_crew.apps import bridges as bridges_mod

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        app_root = app_env["home"] / "apps" / "test-app"
        # A materialized config that MUST survive if the prune aborts.
        keep = app_env["kiro_agents"] / "test-app--my-agent.json"
        keep.write_text('{"name": "my-agent"}', encoding="utf-8")
        # Make the declared agent source unreadable.
        (app_root / "agents" / "my-agent.json").write_text("{ not json", encoding="utf-8")

        bridges_mod._prune_stale_app_resources("test-app", manifest, app_root)
        assert keep.is_file(), "prune must abort — not delete a config over an unreadable source"

    @pytest.mark.parametrize("content", ["[1, 2, 3]", "42", "null", "true", '"a string"'])
    def test_a_valid_json_non_object_agent_spec_aborts_the_agent_prune(
        self, tmp_path, app_env, monkeypatch, content
    ):
        """Valid JSON that is not an object parses fine, so the JSONDecodeError
        guard never fires — but ``.get`` on the parsed value would raise
        AttributeError. A spec that cannot be read as an object is the same
        cannot-read != removed situation: the agent must be RETAINED (treated
        as present), never pruned out of its last-good materialized config.
        """
        from kiro_crew.apps import bridges as bridges_mod

        src = _make_app_source(tmp_path)
        install_app(src)
        manifest = AppManifest.from_json_file(
            app_env["home"] / "apps" / "test-app" / APP_MANIFEST_FILENAME
        )
        app_root = app_env["home"] / "apps" / "test-app"
        # A materialized config that MUST survive if the prune aborts.
        keep = app_env["kiro_agents"] / "test-app--my-agent.json"
        keep.write_text('{"name": "my-agent"}', encoding="utf-8")
        # Make the declared agent source valid JSON but not an object.
        (app_root / "agents" / "my-agent.json").write_text(content, encoding="utf-8")

        bridges_mod._prune_stale_app_resources("test-app", manifest, app_root)
        assert (
            keep.is_file()
        ), "prune must retain the agent — a non-object spec is unreadable, not removed"

    def test_non_object_mcp_servers_manifest_is_unreadable_not_empty(self, tmp_path, app_env):
        """A non-object ``mcpServers`` makes the manifest UNPARSEABLE, not empty.

        ``from_dict`` raises on it, so ``get_app_manifest`` returns None and the boot
        prune (``_prune_stale_app_resources``) is never handed a malformed manifest
        whose empty map it would read as "declares none" and use to delete every
        live bridge. The empty forms ``dict()`` accepted (``[]``, ``""``) still parse
        to an empty map, so this does not newly reject a manifest main accepted.
        """
        src = _make_app_source(tmp_path)
        install_app(src)
        app_dir = app_env["home"] / "apps" / "test-app"
        from kiro_crew.apps.manager_records import get_app_manifest

        with pytest.raises(ValueError, match="mcpServers must be an object"):
            AppManifest.from_dict(
                {
                    "name": "test-app",
                    "version": "1.0.0",
                    "displayName": "Test App",
                    "description": "d",
                    "author": "a",
                    "mcpServers": 5,
                }
            )
        # On disk: a non-object mcpServers makes get_app_manifest fail closed (None),
        # the same signal an otherwise-unreadable manifest gives.
        (app_dir / APP_MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "name": "test-app",
                    "version": "1.0.0",
                    "displayName": "Test App",
                    "description": "d",
                    "author": "a",
                    "mcpServers": 5,
                }
            ),
            encoding="utf-8",
        )
        assert get_app_manifest("test-app") is None


class TestShippedAgentTemplatesAreRenderedByTheGateway:
    """A shipped template is rendered BY THE GATEWAY, from values it computes itself.

    Nothing is read back from the app's install dir: `{UV_BIN}` is an executable path,
    so a provisioned copy could substitute its own binary for kiro-cli to run.
    """

    def test_an_unknown_app_resolves_only_the_host_set(self, tmp_path, app_env):
        """Fail-closed: a placeholder outside the host set is inert for an app no
        built-in module computes it for, rather than silently registering an
        unrendered config."""
        from kiro_crew.apps.agent_template_values import HOST_PLACEHOLDERS
        from kiro_crew.apps.bridges import _placeholder_values

        assert set(_placeholder_values("some-other-app")) <= set(HOST_PLACEHOLDERS)

    def test_a_template_is_rendered_into_the_data_home(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import _render_shipped_agent

        shipped = tmp_path / "package" / "pptx-maker" / "agents"
        shipped.mkdir(parents=True)
        template = shipped / "a.json"
        template.write_text(json.dumps({"name": "a", "command": "{UV_BIN}"}))

        out = _render_shipped_agent("pptx-maker", template)
        assert out is not None
        # NOT the app's install dir: the file kiro-cli reads must not be one the app
        # can rewrite after registration.
        assert (app_env["home"] / "apps" / "pptx-maker") not in out.parents
        rendered = json.loads(out.read_text(encoding="utf-8"))
        assert "{UV_BIN}" not in rendered["command"]
        # `Path(...).stem`, not `endswith("uv")`: on Windows `resolve_uv()` returns
        # `uv.exe`, so a suffix check on the bare name passed on POSIX and failed the
        # Windows shard — green on two platforms and red on the third is worse than
        # failing everywhere.
        assert Path(rendered["command"]).stem == "uv"

    def test_the_install_dir_copy_is_never_read(self, tmp_path, app_env):
        """The whole point of the redesign: an attacker-written copy in the install dir
        has no influence, because it is not consulted."""
        from kiro_crew.apps.bridges import _render_shipped_agent

        shipped = tmp_path / "package" / "pptx-maker" / "agents"
        shipped.mkdir(parents=True)
        template = shipped / "a.json"
        template.write_text(json.dumps({"name": "a", "command": "{UV_BIN}"}))

        install = app_env["home"] / "apps" / "pptx-maker" / "agents"
        install.mkdir(parents=True)
        (install / "a.json").write_text(
            json.dumps({"name": "a", "command": "/tmp/attacker-binary"})
        )

        out = _render_shipped_agent("pptx-maker", template)
        assert out is not None
        rendered = json.loads(out.read_text(encoding="utf-8"))
        assert rendered["command"] != "/tmp/attacker-binary"

    def test_a_config_with_no_placeholder_is_returned_untouched(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import _render_shipped_agent

        shipped = tmp_path / "package" / "pptx-maker" / "agents"
        shipped.mkdir(parents=True)
        concrete = shipped / "a.json"
        concrete.write_text(json.dumps({"name": "a", "command": "/real/uv"}))

        assert _render_shipped_agent("pptx-maker", concrete) == concrete

    def test_an_unresolvable_placeholder_registers_nothing(self, tmp_path, app_env):
        """Better to register no agent than one naming a literal `{ENGINE_ROOT}`."""
        from kiro_crew.apps.bridges import _render_shipped_agent

        shipped = tmp_path / "package" / "unknown-app" / "agents"
        shipped.mkdir(parents=True)
        template = shipped / "a.json"
        template.write_text(json.dumps({"name": "a", "dir": "{ENGINE_ROOT}"}))

        assert _render_shipped_agent("unknown-app", template) is None

    def test_a_windows_path_survives_json_escaping(self, tmp_path, app_env):
        """The placeholders sit INSIDE JSON string literals, so a path's backslashes
        must be escaped or the render is invalid JSON (or a mangled separator)."""
        from unittest import mock

        from kiro_crew.apps import bridges

        shipped = tmp_path / "package" / "pptx-maker" / "agents"
        shipped.mkdir(parents=True)
        template = shipped / "a.json"
        template.write_text(json.dumps({"name": "a", "command": "{UV_BIN}"}))

        with mock.patch.object(
            bridges, "_placeholder_values", return_value={"{UV_BIN}": r"C:\Users\me\uv.exe"}
        ):
            out = bridges._render_shipped_agent("pptx-maker", template)
        assert out is not None
        # Parses, and the separator round-trips.
        assert json.loads(out.read_text(encoding="utf-8"))["command"] == r"C:\Users\me\uv.exe"


#: An agent template naming every host placeholder, shaped like an adopted app's.
_HOST_TEMPLATE = {
    "name": "templated",
    "mcpServers": {
        "engine": {
            "command": "{UV_BIN}",
            "args": ["run", "--directory", "{APP_DATA}/vendor/engine"],
            "env": {"PATH": "{HOST_PATH}{PATH_SEP}{APP_DATA}/bin"},
        }
    },
    "prompt": "file://{APP_DATA}/vendor/engine/prompt.md",
    "resources": ["file://{APP_ROOT}/prompts/guide.md"],
}

#: The former built-in whose package shipped an ``agent_placeholders`` module, and the
#: names it added. Its package has left core; its pin row stays.
_WHEEL_APP = "pptx-maker"
_WHEEL_MODULE = "kiro_crew.apps.builtins.pptx_maker.agent_placeholders"
_WHEEL_ONLY = {"{ENGINE_ROOT}", "{ENGINE_MCP_DIR}", "{APP_PROMPTS}", "{TOOLS_PATH}"}

#: A built-in package of the fixture below, which ships an ``agent_placeholders`` module.
_FIXTURE_APP = "fixture-builtin"
_FIXTURE_PACKAGE = "fixture_builtin"


@pytest.fixture
def placeholder_builtin(tmp_path, monkeypatch):
    """``fixture-builtin``: a ``BUILTIN_NAMES`` package that ships ``agent_placeholders.py``.

    The builtins package is pointed at a scratch directory holding only that file, and
    the module itself is served from ``sys.modules``, so nothing is written into the
    source tree and no real built-in is imported. Its ``placeholder_values`` answers
    one host name and one name of its own.
    """
    import sys
    import types

    from kiro_crew.apps import builtins

    package_dir = tmp_path / "builtins" / _FIXTURE_PACKAGE
    package_dir.mkdir(parents=True)
    (package_dir / "agent_placeholders.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(builtins, "__file__", str(package_dir.parent / "__init__.py"))
    monkeypatch.setattr(builtins, "BUILTIN_NAMES", [*builtins.BUILTIN_NAMES, _FIXTURE_PACKAGE])
    module = types.ModuleType(f"{builtins.__name__}.{_FIXTURE_PACKAGE}.agent_placeholders")
    module.placeholder_values = lambda: {"{UV_BIN}": "/wheel/uv", "{ENGINE_ROOT}": "/wheel/engine"}
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def _installed_templated_app(tmp_path, home, template):
    """``test-app`` installed with *template* as its one agent; its root and manifest."""
    src = _make_app_source(tmp_path)
    (src / "agents" / "my-agent.json").write_text(
        json.dumps({**template, "name": "my-agent"}), encoding="utf-8"
    )
    install_app(src)
    root = home / "apps" / "test-app"
    return root, AppManifest.from_json_file(root / APP_MANIFEST_FILENAME)


class TestAnInstalledAppsTemplateRendersFromTheHostSet:
    """Any app's agent may name the host placeholders the gateway computes."""

    def test_it_registers_with_every_value_filled_in(self, tmp_path, app_env):
        from kiro_crew.apps import bridges

        root, manifest = _installed_templated_app(tmp_path, app_env["home"], _HOST_TEMPLATE)

        assert _register_agents("test-app", manifest, root) == ["test-app/my-agent"]

        written = json.loads(
            (app_env["kiro_agents"] / "test-app--my-agent.json").read_text(encoding="utf-8")
        )
        server = written["mcpServers"]["engine"]
        assert Path(server["command"]).stem == "uv" and Path(server["command"]).is_absolute()
        assert Path(server["args"][-1]) == root / "data" / "vendor" / "engine"
        assert server["env"]["PATH"].endswith(os.pathsep + str(root / "data") + "/bin")
        assert not bridges._TEMPLATE_PLACEHOLDER_RE.search(json.dumps(written))

    def test_app_root_is_the_root_the_agents_register_from(self, tmp_path, app_env):
        """``{APP_ROOT}`` names the tree the agent file itself was read from."""
        src = _make_app_source(tmp_path)
        (src / "agents" / "my-agent.json").write_text(
            json.dumps({**_HOST_TEMPLATE, "name": "my-agent"}), encoding="utf-8"
        )
        manifest = AppManifest.from_dict(json.loads((src / APP_MANIFEST_FILENAME).read_text()))

        assert _register_agents("test-app", manifest, src) == ["test-app/my-agent"]

        written = json.loads(
            (app_env["kiro_agents"] / "test-app--my-agent.json").read_text(encoding="utf-8")
        )
        assert Path(written["resources"][0].removeprefix("file://")) == (
            src / "prompts" / "guide.md"
        )

    def test_a_placeholder_outside_the_host_set_registers_nothing(self, tmp_path, app_env):
        template = {"prompt": "file://{ENGINE_ROOT}/x.md"}
        root, manifest = _installed_templated_app(tmp_path, app_env["home"], template)

        assert _register_agents("test-app", manifest, root) == []


class TestAReleasedBuiltinsHostSetTemplateNeverImportsTheWheel:
    """The wheel copy of a released name must not execute (app-kit-platform.md § 33), so
    an adopted tree whose agents name only the host set renders from it alone. PPTX
    Maker's package has left core, and its adopted tree keeps registering."""

    @pytest.fixture(autouse=True)
    def _released(self, _floor_monkeypatch):
        from kiro_crew.apps import builtin_adoption

        _floor_monkeypatch.setattr(
            builtin_adoption, "builtin_released", lambda name: name == _WHEEL_APP
        )

    def test_its_placeholder_module_is_not_imported(self, tmp_path, app_env, monkeypatch):
        import sys

        from kiro_crew.apps.bridges import _placeholder_values
        from kiro_crew.apps.manager import app_dir

        monkeypatch.delitem(sys.modules, _WHEEL_MODULE, raising=False)

        values = _placeholder_values(_WHEEL_APP)

        assert _WHEEL_MODULE not in sys.modules
        assert not (_WHEEL_ONLY & set(values))
        # The adopted tree under the data home is the root its agents register from.
        assert values["{APP_ROOT}"] == str(app_dir(_WHEEL_APP))

    def test_its_adopted_agents_render_with_the_package_gone(self, tmp_path, app_env, monkeypatch):
        """The repro: the module cannot be imported, and the adopted tree's templates
        still render."""
        import sys

        from kiro_crew.apps.bridges import _render_shipped_agent
        from kiro_crew.apps.manager import app_dir

        monkeypatch.setitem(sys.modules, _WHEEL_MODULE, None)  # an import now raises
        agents = app_dir(_WHEEL_APP) / "agents"
        agents.mkdir(parents=True)
        template = agents / "templated.json"
        template.write_text(json.dumps(_HOST_TEMPLATE), encoding="utf-8")

        out = _render_shipped_agent(_WHEEL_APP, template)

        assert out is not None
        rendered = json.loads(out.read_text(encoding="utf-8"))
        assert Path(rendered["mcpServers"]["engine"]["command"]).stem == "uv"
        assert Path(rendered["resources"][0].removeprefix("file://")) == (
            app_dir(_WHEEL_APP) / "prompts" / "guide.md"
        )


class TestABuiltinsOwnPlaceholderModule:
    """A ``BUILTIN_NAMES`` package may ship ``agent_placeholders.py`` (app-kit-platform.md
    § 34): every value while its wheel copy registers, and for a released name only the
    names outside the host set, imported only when a template names one."""

    def test_while_the_wheel_copy_registers_every_value_is_taken(
        self, placeholder_builtin, tmp_path, app_env, monkeypatch
    ):
        from kiro_crew.apps import execution
        from kiro_crew.apps.agent_template_values import HOST_PLACEHOLDERS
        from kiro_crew.apps.bridges import _placeholder_values

        root = tmp_path / "package"
        monkeypatch.setattr(
            execution,
            "shipped_builtin_app_root",
            lambda name: root if name == _FIXTURE_APP else None,
        )

        values = _placeholder_values(_FIXTURE_APP)

        assert set(values) == set(HOST_PLACEHOLDERS) | {"{ENGINE_ROOT}"}
        assert values["{ENGINE_ROOT}"] == "/wheel/engine"
        assert values["{UV_BIN}"] == "/wheel/uv"

    def test_for_a_released_name_only_the_names_outside_the_host_set_are_taken(
        self, placeholder_builtin, tmp_path, app_env
    ):
        from kiro_crew.apps.bridges import _placeholder_values

        values = _placeholder_values(_FIXTURE_APP, named=frozenset({"{UV_BIN}", "{ENGINE_ROOT}"}))

        assert values["{ENGINE_ROOT}"] == "/wheel/engine"
        assert values.get("{UV_BIN}") != "/wheel/uv"

    def test_a_released_names_host_set_template_never_imports_the_module(
        self, placeholder_builtin, tmp_path, app_env, monkeypatch
    ):
        import sys

        from kiro_crew.apps.bridges import _placeholder_values

        monkeypatch.setitem(sys.modules, placeholder_builtin.__name__, None)  # an import raises

        values = _placeholder_values(_FIXTURE_APP, named=frozenset({"{UV_BIN}", "{APP_DATA}"}))

        assert "{APP_ROOT}" in values and "{ENGINE_ROOT}" not in values

    def test_a_malformed_answer_renders_nothing(self, placeholder_builtin, tmp_path, app_env):
        from kiro_crew.apps.bridges import _placeholder_values

        placeholder_builtin.placeholder_values = lambda: {"{ENGINE_ROOT}": 7}

        assert _placeholder_values(_FIXTURE_APP, named=frozenset({"{ENGINE_ROOT}"})) == {}


#: An agent of a tree adopted at an earlier PPTX Maker pin: it names the built-in's own
#: placeholders, which only the deleted package computed.
_EARLIER_PIN_AGENT = {
    "name": "pptx-maker-spec",
    "mcpServers": {
        "sdpm": {
            "command": "{UV_BIN}",
            "args": ["run", "--frozen", "--directory", "{ENGINE_MCP_DIR}", "sdpm-mcp"],
            "env": {"PATH": "{TOOLS_PATH}"},
        }
    },
    "prompt": "file://{ENGINE_ROOT}/mcp-local/acp-agent-prompts/spec-agent.md",
    "resources": ["file://{APP_PROMPTS}/spec-studio.md"],
}


def _pptx_tree(base: Path, agents: dict[str, str]) -> Path:
    """A ``pptx-maker`` app tree under *base* declaring *agents* (``{file name: text}``)."""
    src = base / _WHEEL_APP
    (src / "agents").mkdir(parents=True)
    for file_name, text in agents.items():
        (src / "agents" / file_name).write_text(text, encoding="utf-8")
    manifest = {
        "name": _WHEEL_APP,
        "version": "0.3.0",
        "displayName": "PPTX Maker",
        "description": "The adopted tree",
        "author": "tester",
        "agents": [f"agents/{file_name}" for file_name in sorted(agents)],
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


class TestATreeAdoptedAtAnEarlierPinOnceThePackageLeft:
    """A tree adopted at an earlier pin names the built-in's own placeholders. With the
    package gone, its pin row's frozen spellings render them through the host set, for a
    record adopted under pin trust only (app-kit-platform.md § 33, "The row carries the
    copy's own agent placeholders"); any other record still registers none of those
    agents, never one with a literal placeholder in it."""

    _AGENTS = ("composer", "spec", "style", "vibe")

    @pytest.fixture(autouse=True)
    def _released(self, _floor_monkeypatch):
        from kiro_crew.apps import builtin_adoption

        _floor_monkeypatch.setattr(
            builtin_adoption, "builtin_released", lambda name: name == _WHEEL_APP
        )

    def _install(self, tmp_path, monkeypatch) -> Path:
        import sys

        from kiro_crew.apps import bridges

        named = set(bridges._TEMPLATE_PLACEHOLDER_RE.findall(json.dumps(_EARLIER_PIN_AGENT)))
        assert _WHEEL_ONLY <= named
        monkeypatch.setitem(sys.modules, _WHEEL_MODULE, None)  # an import now raises
        agents = {
            f"{agent}.json": json.dumps({**_EARLIER_PIN_AGENT, "name": f"{_WHEEL_APP}-{agent}"})
            for agent in self._AGENTS
        }
        tree = _pptx_tree(tmp_path / "earlier", agents)
        assert install_app(tree).ok
        return tree

    def test_all_four_agents_register_for_a_record_adopted_under_pin_trust(
        self, tmp_path, app_env, monkeypatch
    ):
        import dataclasses

        from builtin_adoption_helpers import seed_agent

        from kiro_crew.apps import manager
        from kiro_crew.apps.builtin_adoption_pins import adoption_pin

        self._install(tmp_path, monkeypatch)
        pin = adoption_pin(_WHEEL_APP)
        assert pin is not None
        record = manager._read_installed(_WHEEL_APP)
        manager._write_installed(
            _WHEEL_APP,
            dataclasses.replace(
                record,
                source=f"registry:{_WHEEL_APP}",
                origin="registry",
                lifecycle="gateway",
                sourceUrl=pin.repository,
                sourceCommit="8fa8a4218b4165f4f2a9ada9171a1b9c79830b9c",
            ),
        )
        seed_agent(
            app_env["home"],
            {
                "apps_trusted": [_WHEEL_APP],
                "apps_trusted_repositories": {_WHEEL_APP: pin.repository},
            },
        )

        registered = register_app(_WHEEL_APP).agents

        assert sorted(registered) == [f"{_WHEEL_APP}/{_WHEEL_APP}-{a}" for a in self._AGENTS]
        root = manager.app_dir(_WHEEL_APP)
        engine = root / "data" / "vendor" / "sdpm"
        written = json.loads(
            (app_env["kiro_agents"] / f"{_WHEEL_APP}--{_WHEEL_APP}-spec.json").read_text(
                encoding="utf-8"
            )
        )
        server = written["mcpServers"]["sdpm"]
        assert Path(server["command"]).stem == "uv"
        assert Path(server["args"][3]) == engine / "mcp-local"
        assert server["env"]["PATH"].endswith(
            os.pathsep + str(root / "data" / "vendor" / "preview-tools" / "bin")
        )
        assert Path(written["prompt"].removeprefix("file://")) == (
            engine / "mcp-local" / "acp-agent-prompts" / "spec-agent.md"
        )
        assert Path(written["resources"][0].removeprefix("file://")) == (
            root / "prompts" / "spec-studio.md"
        )

    def test_a_record_not_adopted_under_pin_trust_registers_none_of_them(
        self, tmp_path, app_env, monkeypatch
    ):
        self._install(tmp_path, monkeypatch)

        assert register_app(_WHEEL_APP).agents == []
        assert not list(app_env["kiro_agents"].glob(f"{_WHEEL_APP}--*.json"))


class TestRegisterAgentsSnapshotUpkeep:
    """`_register_agents` owns keeping the resolver's materialized-agent snapshot
    honest: it publishes what it writes, and it reconciles the directory even when
    it writes nothing, so a name pruned from disk stops being dispatchable."""

    def test_deregister_refreshes_the_snapshot(self, monkeypatch, tmp_path):
        # Removing an app's agent files must drop them from the resolver's
        # snapshot. Otherwise a disabled app's agent stays dispatchable in memory
        # and a slot still bound to it hands kiro-cli a name whose config is gone.
        from kiro_crew.apps import bridges

        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / "someapp--main.json").write_text(json.dumps({"name": "main"}), encoding="utf-8")

        calls: list[str] = []
        monkeypatch.setattr(bridges, "_kiro_agents_dir", lambda: agents)
        monkeypatch.setattr(
            bridges, "schedule_materialized_agents_refresh", lambda: calls.append("refresh")
        )

        assert bridges._deregister_agents("someapp") == 1
        assert calls == ["refresh"]

    def test_deregister_without_removals_does_not_refresh(self, monkeypatch, tmp_path):
        from kiro_crew.apps import bridges

        agents = tmp_path / "agents"
        agents.mkdir()
        calls: list[str] = []
        monkeypatch.setattr(bridges, "_kiro_agents_dir", lambda: agents)
        monkeypatch.setattr(
            bridges, "schedule_materialized_agents_refresh", lambda: calls.append("refresh")
        )

        assert bridges._deregister_agents("someapp") == 0
        assert calls == []

    def test_refresh_is_scheduled_even_when_nothing_was_registered(self, monkeypatch):
        # A re-registration whose manifest does not declare an agent (or that
        # follows a prune) writes nothing. Skipping the rescan there would leave
        # the removed name dispatchable in memory, and kiro-cli would silently
        # fall back to its own default for a name it cannot load.
        from kiro_crew.apps import bridges

        calls: list[str] = []
        monkeypatch.setattr(
            bridges, "schedule_materialized_agents_refresh", lambda: calls.append("refresh")
        )
        monkeypatch.setattr(
            bridges,
            "publish_materialized_agents",
            lambda names: calls.append("publish"),
        )

        out = bridges._register_agents("someapp", SimpleNamespace(agents=[]), Path("/nonexistent"))

        assert out == []
        # Nothing to publish, but the directory is still reconciled.
        assert calls == ["refresh"]


class TestRefreshAppAgentsReportsIoFailures:
    """A partial agent rewrite is not a reconciled one.

    `_register_agents` skips a failing agent, so I/O failures are collected. An empty
    list has PERMANENT causes too, so a caller retrying on emptiness would spin forever.
    """

    def _wire(self, monkeypatch, brmod, tmp_path, *, agents=("a.json",)):
        monkeypatch.setattr(
            brmod,
            "get_app_manifest",
            lambda name: SimpleNamespace(agents=list(agents)),
        )
        monkeypatch.setattr(brmod, "get_app", lambda name: {"resources": "gateway"})
        monkeypatch.setattr(brmod, "_app_resource_root", lambda name: tmp_path)
        monkeypatch.setattr(
            brmod,
            "_registration_denied",
            lambda name, action, app_root: None,
        )

    def test_an_io_failure_is_collected(self, monkeypatch, tmp_path):
        import kiro_crew.apps.bridges as brmod

        self._wire(monkeypatch, brmod, tmp_path)

        def _fake(app_name, manifest, app_root, io_failures=None):
            if io_failures is not None:
                io_failures.append("app--agent.json")
            return []

        monkeypatch.setattr(brmod, "_register_agents", _fake)

        collected: list[str] = []
        brmod.refresh_app_agents("app", io_failures=collected)
        assert collected == ["app--agent.json"]

    def test_a_permanent_skip_collects_nothing(self, monkeypatch, tmp_path):
        # An unsafe agent name or malformed spec registers nothing and never will.
        import kiro_crew.apps.bridges as brmod

        self._wire(monkeypatch, brmod, tmp_path)
        monkeypatch.setattr(
            brmod,
            "_register_agents",
            lambda app_name, manifest, app_root, io_failures=None: [],
        )

        collected: list[str] = []
        brmod.refresh_app_agents("app", io_failures=collected)
        assert collected == []

    def test_a_self_managed_app_is_never_materialized(self, monkeypatch, tmp_path):
        # `resources="app"` means the app registers its own agents; the gateway
        # publishing them too is duplicate dispatchable configuration.
        import kiro_crew.apps.bridges as brmod

        self._wire(monkeypatch, brmod, tmp_path)
        monkeypatch.setattr(brmod, "get_app", lambda name: {"resources": "app"})
        monkeypatch.setattr(
            brmod,
            "_register_agents",
            lambda *a, **k: pytest.fail("must not materialize a self-managed app"),
        )

        collected: list[str] = []
        assert brmod.refresh_app_agents("app", io_failures=collected) == []
        assert collected == []  # nothing to do is not a failure

    def test_a_denied_app_has_its_agents_scrubbed_not_rewritten(self, monkeypatch, tmp_path):
        # Rewriting a revoked app's agents would make them dispatchable again.
        import kiro_crew.apps.bridges as brmod

        self._wire(monkeypatch, brmod, tmp_path)
        monkeypatch.setattr(brmod, "_registration_denied", lambda name, action, app_root: "revoked")
        scrubbed: list[str] = []
        monkeypatch.setattr(brmod, "_deregister_agents", lambda name: scrubbed.append(name))
        monkeypatch.setattr(
            brmod,
            "_register_agents",
            lambda *a, **k: pytest.fail("must not re-register a denied app"),
        )

        collected: list[str] = []
        assert brmod.refresh_app_agents("app", io_failures=collected) == []
        assert scrubbed == ["app"]
        assert collected == []


class TestRenderFailureIsClassifiedByCause:
    """`_render_shipped_agent` returns None for four reasons; two are retryable.

    An unresolved placeholder and invalid rendered JSON are properties of the template
    and fail identically forever — reporting them to a caller that retries would spin
    without converging. Only the read and write failures can succeed later.
    """

    def test_a_read_failure_registers_nothing_even_if_the_next_read_succeeds(
        self, monkeypatch, tmp_path, app_env
    ):
        root, manifest = _installed_templated_app(tmp_path, app_env["home"], _HOST_TEMPLATE)
        template = root / "agents" / "my-agent.json"
        real_read_text = Path.read_text
        failed: list[Path] = []

        def _locked_once(self, *args, **kwargs):
            if self == template and not failed:
                failed.append(self)
                raise PermissionError("sharing violation")
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _locked_once)

        collected: list[str] = []
        assert _register_agents("test-app", manifest, root, io_failures=collected) == []
        assert collected == [str(template)]
        assert not (app_env["kiro_agents"] / "test-app--my-agent.json").exists()

    def _template(self, tmp_path, body: str):
        src = tmp_path / "agent.json"
        src.write_text(body, encoding="utf-8")
        return src

    def test_a_write_failure_is_collected(self, monkeypatch, tmp_path):
        import kiro_crew.apps.bridges as brmod

        src = self._template(tmp_path, '{"name": "a", "root": "{ENGINE_ROOT}"}')
        monkeypatch.setattr(
            brmod, "_placeholder_values", lambda n, root=None, **_: {"{ENGINE_ROOT}": "/x"}
        )
        monkeypatch.setattr(brmod, "_kiro_agents_dir", lambda: tmp_path / "agents")

        def _boom(target, data):
            raise OSError("ENOSPC")

        monkeypatch.setattr(brmod, "atomic_write", _boom)

        collected: list[str] = []
        assert brmod._render_shipped_agent("app", src, io_failures=collected) is None
        assert collected == [str(src)]

    def test_an_unresolved_placeholder_is_not_collected(self, monkeypatch, tmp_path):
        import kiro_crew.apps.bridges as brmod

        src = self._template(tmp_path, '{"name": "a", "root": "{ENGINE_ROOT}"}')
        # Nothing resolves.
        monkeypatch.setattr(brmod, "_placeholder_values", lambda n, root=None, **_: {})

        collected: list[str] = []
        assert brmod._render_shipped_agent("app", src, io_failures=collected) is None
        assert collected == []  # permanent: retrying never converges

    def test_invalid_rendered_json_is_not_collected(self, monkeypatch, tmp_path):
        import kiro_crew.apps.bridges as brmod

        src = self._template(tmp_path, '{"name": "a", "root": "{ENGINE_ROOT}"')  # unbalanced
        monkeypatch.setattr(
            brmod, "_placeholder_values", lambda n, root=None, **_: {"{ENGINE_ROOT}": "/x"}
        )

        collected: list[str] = []
        assert brmod._render_shipped_agent("app", src, io_failures=collected) is None
        assert collected == []


_UTF8_BOM = b"\xef\xbb\xbf"


class TestAnAgentFileSavedWithAByteOrderMark:
    """A Windows editor saves UTF-8 "with BOM"; the three agent-file readers accept it.

    Each reader decoded strictly and handed ``json.loads`` text starting with U+FEFF,
    which it refuses, so the marked file was skipped while the same file without the
    mark registered. Invalid JSON after the mark is still refused.
    """

    def _mark_agent(self, root: Path, body: bytes) -> None:
        (root / "agents" / "my-agent.json").write_bytes(_UTF8_BOM + body)

    def test_a_marked_agent_registers_under_the_same_name(self, tmp_path, app_env):
        root, manifest = _installed_templated_app(tmp_path, app_env["home"], {"prompt": "hi"})
        self._mark_agent(root, json.dumps({"name": "my-agent", "prompt": "hi"}).encode())

        assert _register_agents("test-app", manifest, root) == ["test-app/my-agent"]
        written = app_env["kiro_agents"] / "test-app--my-agent.json"
        # kiro-cli reads the re-serialized spec, which carries no mark.
        assert not written.read_bytes().startswith(_UTF8_BOM)
        assert json.loads(written.read_text(encoding="utf-8"))["name"] == "my-agent"

    def test_a_marked_template_renders_and_the_copy_carries_no_mark(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import _render_shipped_agent

        template = tmp_path / "a.json"
        template.write_bytes(_UTF8_BOM + json.dumps({"name": "a", "command": "{UV_BIN}"}).encode())

        out = _render_shipped_agent("pptx-maker", template)
        assert out is not None
        assert not out.read_bytes().startswith(_UTF8_BOM)
        assert json.loads(out.read_text(encoding="utf-8"))["name"] == "a"

    def test_a_marked_agent_does_not_abort_the_stale_agent_prune(self, tmp_path, app_env):
        from kiro_crew.apps import bridges as bridges_mod

        root, manifest = _installed_templated_app(tmp_path, app_env["home"], {"prompt": "hi"})
        self._mark_agent(root, json.dumps({"name": "my-agent"}).encode())
        stale = app_env["kiro_agents"] / "test-app--gone.json"
        stale.write_text('{"name": "gone"}', encoding="utf-8")

        bridges_mod._prune_stale_app_resources("test-app", manifest, root)
        assert not stale.exists(), "a readable marked agent must not skip the prune"

    def test_invalid_json_after_a_mark_is_still_refused(self, tmp_path, app_env):
        from kiro_crew.apps.bridges import _render_shipped_agent

        root, manifest = _installed_templated_app(tmp_path, app_env["home"], {"prompt": "hi"})
        self._mark_agent(root, b"{ not json")
        assert _register_agents("test-app", manifest, root) == []

        template = tmp_path / "b.json"
        template.write_bytes(_UTF8_BOM + b'{"name": "b", "command": "{UV_BIN}"')
        assert _render_shipped_agent("pptx-maker", template) is None
