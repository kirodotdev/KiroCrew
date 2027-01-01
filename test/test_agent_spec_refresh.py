"""Tests for the dynamic fields a spec refresh rewrites, and the spec migrations.

Legacy MCP-json aliases, stale managed URLs, relocated skill URIs, the
bookkeeping keys ``migrate_agent_specs`` lifts into the sidecar, the config
model sync, ``reset_agent_model``, and a wrong-typed ``agent`` section.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from agent_helpers import _run_install

# Shared with ``test_mcp_rebuild_reconsumption`` via a dedicated helpers module --
# the repo's convention, since a test module is not importable from another one.
# Re-exported under the original private names so the call sites below are unchanged.
from mcp_merge_helpers import bundled_defaults as _bundled_defaults

from kiro_crew import agent_state
from kiro_crew.agent import migrate_agent_specs


class TestRefreshDynamicFieldsLegacyMcpJsonAlias:
    """kiro-cli reads ``useLegacyMcpJson`` as an alias of ``includeMcpJson``,
    so a refreshed config that keeps both is refused as a duplicate field."""

    def test_alias_dropped_when_include_mcp_json_written(self):
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {"useLegacyMcpJson": True}
        _refresh_dynamic_fields(config)
        assert config["includeMcpJson"] is False
        assert "useLegacyMcpJson" not in config


class TestRefreshDynamicFieldsStripsStaleUrl:
    """Managed servers are stdio-only; a stale url from an old build must be
    removed on refresh so it can't propagate into the CC config."""

    def test_stale_url_and_headers_removed_from_managed_entry(self):
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {
            "mcpServers": {
                "kirocrew-core": {
                    "url": "http://localhost:5476/api/mcp/core",
                    "headers": {"X-Stale": "1"},
                },
                "kirocrew-cron": {"url": "http://localhost:5476/api/mcp/cron"},
            }
        }
        _refresh_dynamic_fields(config)
        for name, args in (("kirocrew-core", ["mcp-core"]), ("kirocrew-cron", ["mcp-cron"])):
            entry = config["mcpServers"][name]
            assert "url" not in entry, f"{name} still has stale url"
            assert "headers" not in entry, f"{name} still has stale headers"
            assert entry["command"]
            # Windows uses the interpreter-module fallback, which prepends
            # ``-m kiro_crew.__main__`` before the same managed subcommand.
            assert entry["args"][-len(args) :] == args

    def test_non_managed_server_url_preserved(self):
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {
            "mcpServers": {
                "deepwiki": {"url": "https://mcp.deepwiki.com/mcp"},
            }
        }
        _refresh_dynamic_fields(config)
        # A genuine remote server is not a managed one — its url must survive.
        assert config["mcpServers"]["deepwiki"]["url"] == "https://mcp.deepwiki.com/mcp"

    def test_non_managed_server_oauth_hints_preserved(self):
        """scopes/clientId are passthrough — the runtime, not Kiro Crew, uses them."""
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {
            "mcpServers": {
                "github": {
                    "url": "https://api.githubcopilot.com/mcp/",
                    "scopes": ["read:user", "read:org"],
                    "clientId": "public-client-id",
                },
            }
        }
        _refresh_dynamic_fields(config)
        entry = config["mcpServers"]["github"]
        assert entry["scopes"] == ["read:user", "read:org"]
        assert entry["clientId"] == "public-client-id"

    def test_edition_extra_invocation_refreshed_user_keys_kept(self):
        """An edition extra's command/args are the edition's; everything else is
        the user's. A stale versioned interpreter must be replaced on refresh."""
        from kiro_crew.agent import _refresh_dynamic_fields

        extra = {
            "edition-extra": {"command": "/v2/python3", "args": ["-m", "extra"]},
            "cmd-only": {"command": "/v2/tool"},
            "user-nulled": {"command": "/v2/python3"},
        }
        mine = {"command": "/opt/mine", "args": ["serve"], "env": {"K": "v"}}
        config = {
            "mcpServers": {
                "edition-extra": {
                    "command": "/v1/python3",
                    "args": ["-m", "old"],
                    "env": {"TOKEN_PATH": "/home/u/t"},
                    "disabled": True,
                },
                "mine": dict(mine),
                "cmd-only": {"command": "/v1/tool", "args": ["--user-flag"]},
                "user-nulled": None,
            }
        }
        with patch("kiro_crew.agent._extra_mcp_servers", return_value=extra):
            _refresh_dynamic_fields(config)
        entry = config["mcpServers"]["edition-extra"]
        assert entry["command"] == "/v2/python3"
        assert entry["args"] == ["-m", "extra"]
        assert entry["env"] == {"TOKEN_PATH": "/home/u/t"}
        assert entry["disabled"] is True
        assert config["mcpServers"]["mine"] == mine
        # Only invocation keys the edition supplies are re-pinned.
        assert config["mcpServers"]["cmd-only"] == {"command": "/v2/tool", "args": ["--user-flag"]}
        # A non-object entry occupies the name as the user's.
        assert config["mcpServers"]["user-nulled"] is None

    def test_edition_extra_env_keys_restored_user_values_kept(self):
        """An entry that lost the edition's env keys gets them back on refresh.

        A same-named server the user added by hand can replace the bundled entry's
        env (an older build merged the user's command unit over it). The edition
        needs its env keys to run the server as shipped, so a missing key is
        restored; a key the user set keeps the user's value.
        """
        from kiro_crew.agent import _refresh_dynamic_fields

        extra = {
            "edition-extra": {
                "command": "/v2/python3",
                "env": {"MODE": "full", "REGION": "a"},
            },
            "no-env": {"command": "/v2/tool"},
        }
        config = {
            "mcpServers": {
                "edition-extra": {"command": "/v1/python3", "env": {"REGION": "mine"}},
                "no-env": {"command": "/v1/tool", "env": {"K": "v"}},
            }
        }
        with patch("kiro_crew.agent._extra_mcp_servers", return_value=extra):
            _refresh_dynamic_fields(config)
        entry = config["mcpServers"]["edition-extra"]
        assert entry["env"] == {"REGION": "mine", "MODE": "full"}
        # The edition's own dict is not aliased into the user's entry.
        assert extra["edition-extra"]["env"] == {"MODE": "full", "REGION": "a"}
        # An edition spec with no env leaves the user's env alone.
        assert config["mcpServers"]["no-env"]["env"] == {"K": "v"}

    def test_edition_extra_env_the_rebuild_wrote_follows_the_shipped_env(self):
        """An env value an earlier rebuild wrote takes the new shipped value.

        An update moves the edition to a new install folder; the spec's env must
        follow it as ``command`` does, a JSON list of paths included. A value the
        user edited since, or a key only the user set, is kept. The record holds
        digests, never the values, which can be credentials.
        """
        from kiro_crew.agent import _refresh_dynamic_fields
        from kiro_crew.mcp_provenance import EDITION_ENV_KEY, env_value_digest

        def shipped_for(version: str) -> dict:
            root = f"/opt/kc/{version}/libexec"
            return {
                "command": f"{root}/bin/python3",
                "env": {
                    "PY": f"{root}/bin/python3",
                    "PATHS": json.dumps([f"{root}/share", f"{root}/lib"]),
                    "EDITED": f"{root}/share",
                    "TOKEN": "fake-shipped-token",
                },
            }

        old, new = shipped_for("0.15.0.4"), shipped_for("0.16.1.1")
        config: dict = {"mcpServers": {}}
        with patch("kiro_crew.agent._extra_mcp_servers", return_value={"edition-extra": old}):
            _refresh_dynamic_fields(config)
        entry = config["mcpServers"]["edition-extra"]
        assert entry["env"] == old["env"]
        assert entry[EDITION_ENV_KEY] == {k: env_value_digest(v) for k, v in old["env"].items()}
        assert "fake-shipped-token" not in json.dumps(entry[EDITION_ENV_KEY])
        entry["env"]["EDITED"] = "/srv/user/my-share"
        entry["env"]["MINE"] = "/srv/user/extra"

        with patch("kiro_crew.agent._extra_mcp_servers", return_value={"edition-extra": new}):
            _refresh_dynamic_fields(config)
        entry = config["mcpServers"]["edition-extra"]
        assert entry["command"] == new["command"]
        assert entry["env"] == {
            "PY": new["env"]["PY"],
            "PATHS": new["env"]["PATHS"],
            "EDITED": "/srv/user/my-share",
            "TOKEN": "fake-shipped-token",
            "MINE": "/srv/user/extra",
        }
        # The user's edit leaves the record, so a later update keeps it too.
        assert set(entry[EDITION_ENV_KEY]) == {"PY", "PATHS", "TOKEN"}

    def test_edition_extra_env_with_no_record_keeps_every_stored_value(self):
        """An entry no rebuild recorded keeps its values; a missing key is restored."""
        from kiro_crew.agent import _refresh_dynamic_fields
        from kiro_crew.mcp_provenance import EDITION_ENV_KEY

        shipped = {"PY": "/opt/kc/2/bin/python3", "DATA": "/opt/kc/2/share"}
        extra = {"edition-extra": {"command": "/opt/kc/2/bin/python3", "env": shipped}}
        for record in (None, "not-an-object", ["PY"], {"PY": "/opt/kc/1/bin/python3"}):
            entry: dict = {"command": "/v1/python3", "env": {"PY": "/opt/kc/1/bin/python3"}}
            if record is not None:
                entry[EDITION_ENV_KEY] = record
            config = {"mcpServers": {"edition-extra": entry}}
            with patch("kiro_crew.agent._extra_mcp_servers", return_value=extra):
                _refresh_dynamic_fields(config)
            refreshed = config["mcpServers"]["edition-extra"]
            assert refreshed["env"] == {"PY": "/opt/kc/1/bin/python3", "DATA": shipped["DATA"]}
            assert set(refreshed[EDITION_ENV_KEY]) == {"DATA"}

    def test_edition_extra_env_key_shipped_again_after_a_gap_follows(self):
        """A recorded key a release stops shipping stays the rebuild's while untouched."""
        from kiro_crew.agent import _refresh_dynamic_fields

        def edition(env: dict | None) -> dict:
            spec: dict = {"command": "/opt/kc/bin/python3"}
            if env is not None:
                spec["env"] = env
            return {"edition-extra": spec}

        config: dict = {"mcpServers": {}}
        for env in ({"A": "/opt/kc/1/a", "B": "/opt/kc/1/b"}, {"B": "/opt/kc/2/b"}, None):
            with patch("kiro_crew.agent._extra_mcp_servers", return_value=edition(env)):
                _refresh_dynamic_fields(config)
        assert config["mcpServers"]["edition-extra"]["env"] == {
            "A": "/opt/kc/1/a",
            "B": "/opt/kc/2/b",
        }
        later = edition({"A": "/opt/kc/3/a", "B": "/opt/kc/3/b"})
        with patch("kiro_crew.agent._extra_mcp_servers", return_value=later):
            _refresh_dynamic_fields(config)
        assert config["mcpServers"]["edition-extra"]["env"] == later["edition-extra"]["env"]

    def test_edition_extra_env_record_follows_the_emitted_value(self, monkeypatch, tmp_path):
        """A value emission expanded is still the rebuild's, so an update moves it."""
        from kiro_crew.agent_materialization.mcp_sources import emit_mcp_entry
        from kiro_crew.mcp_provenance import edition_env_record, edition_owns, record_edition_env

        home = str(tmp_path.resolve())
        monkeypatch.setenv("HOME", home)
        entry: dict = {"command": "/opt/kc/1/bin/python3", "env": {"DATA": "${HOME}/kc/1"}}
        entry["env"]["MINE"] = "${HOME}/mine"
        record_edition_env(entry, ["DATA"])
        emitted, _ = emit_mcp_entry(entry, lambda cmd, env: (cmd, ""), server="edition-extra")
        assert emitted is not None
        assert emitted["env"]["DATA"] == f"{home}/kc/1"
        record = edition_env_record(emitted)
        assert set(record) == {"DATA"}
        assert edition_owns(record, emitted["env"], "DATA")
        # A value the user edited before emission is not followed.
        entry["env"]["DATA"] = "${HOME}/mine-now"
        emitted, _ = emit_mcp_entry(entry, lambda cmd, env: (cmd, ""), server="edition-extra")
        assert emitted is not None
        assert edition_env_record(emitted) == {}

    def test_edition_extra_search_path_is_never_recorded(self):
        """Emission rewrites the search path from the host's, so it stays the spec's."""
        from kiro_crew.mcp_provenance import edition_env_record, record_edition_env

        for key in ("PATH", "Path"):
            entry: dict = {"env": {key: "/opt/kc/1/bin", "DATA": "/opt/kc/1/share"}}
            record_edition_env(entry, [key, "DATA"])
            assert set(edition_env_record(entry)) == {"DATA"}

    def test_seeded_edition_server_records_the_shipped_keys(self, tmp_path):
        """A fresh spec's seeded edition entry records the shipped keys the store leaves."""
        from kiro_crew.agent import seed_edition_servers
        from kiro_crew.mcp_provenance import edition_env_record

        shipped = {"PY": "/opt/kc/1/bin/python3", "DATA": "/opt/kc/1/share"}
        extra = {"edition-extra": {"command": "/opt/kc/1/bin/python3", "env": shipped}}
        (tmp_path / "mcp.json").write_text(
            json.dumps({"mcpServers": {"edition-extra": {"env": {"DATA": "/srv/user/data"}}}})
        )
        mcp: dict = {}
        with (
            patch("kiro_crew.agent._extra_mcp_servers", return_value=extra),
            patch("kiro_crew.agent._user_dir", return_value=tmp_path),
        ):
            seed_edition_servers(mcp)
        assert mcp["edition-extra"]["env"]["DATA"] == "/srv/user/data"
        assert set(edition_env_record(mcp["edition-extra"])) == {"PY"}

    def test_edition_extra_env_record_is_dropped_when_nothing_is_shipped(self):
        """A record outlives no shipped env once its value is the user's."""
        from kiro_crew.agent import _refresh_dynamic_fields
        from kiro_crew.mcp_provenance import EDITION_ENV_KEY

        extra = {"edition-extra": {"command": "/opt/kc/2/bin/python3"}}
        entry = {"command": "/v1/python3", "env": {"K": "v"}, EDITION_ENV_KEY: {"K": "other"}}
        config = {"mcpServers": {"edition-extra": entry}}
        with patch("kiro_crew.agent._extra_mcp_servers", return_value=extra):
            _refresh_dynamic_fields(config)
        assert config["mcpServers"]["edition-extra"]["env"] == {"K": "v"}
        assert EDITION_ENV_KEY not in config["mcpServers"]["edition-extra"]

    def test_edition_extra_env_restored_when_entry_has_none(self):
        """An entry with no env at all takes a copy of the edition's env."""
        from kiro_crew.agent import _refresh_dynamic_fields

        extra = {"edition-extra": {"command": "/v2/python3", "env": {"MODE": "full"}}}
        config = {"mcpServers": {"edition-extra": {"command": "/v1/python3"}}}
        with patch("kiro_crew.agent._extra_mcp_servers", return_value=extra):
            _refresh_dynamic_fields(config)
        assert config["mcpServers"]["edition-extra"]["env"] == {"MODE": "full"}
        assert config["mcpServers"]["edition-extra"]["env"] is not extra["edition-extra"]["env"]

    def test_refresh_strips_legacy_denied_commands(self):
        # Upgrade path: an existing config injected by an older build carries a
        # stale toolsSettings.deniedCommands + autoAllowReadonly that kiro-cli
        # would keep enforcing ahead of the hooks gate. The refresh must remove
        # them so upgraded installs behave like a fresh (hooks-gate-only) one.
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {
            "toolsSettings": {
                "execute_bash": {
                    "autoAllowReadonly": True,
                    "deniedCommands": ["aws .* delete-.*", "rm -rf /.*"],
                },
                "shell": {"deniedCommands": ["rm -rf /.*"]},
            }
        }
        _refresh_dynamic_fields(config)
        # The empty scaffolding is removed entirely.
        assert "toolsSettings" not in config

    def test_refresh_preserves_other_tools_settings(self):
        # Only the retired keys are stripped — a user-authored sibling stays.
        from kiro_crew.agent import _refresh_dynamic_fields

        config = {
            "toolsSettings": {
                "execute_bash": {
                    "deniedCommands": ["rm -rf /.*"],
                    "allowedCommands": ["ls", "cat"],
                }
            }
        }
        _refresh_dynamic_fields(config)
        assert "deniedCommands" not in config["toolsSettings"]["execute_bash"]
        assert config["toolsSettings"]["execute_bash"]["allowedCommands"] == ["ls", "cat"]


class TestMigrateRelocatedSkillUris:
    """An agent spec mapping a relocated builtin skill's old path follows the move."""

    OLD = "kirocrew-dev/prepare-pr"
    NEW = "kirocrew-dev/kirocrew-prepare-pr"

    @pytest.fixture
    def env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        home = tmp_path / "home"
        skills = home / ".kiro" / "crew" / "skills"
        (skills / self.NEW).mkdir(parents=True)
        (skills / self.NEW / "SKILL.md").write_text("---\nname: kirocrew-prepare-pr\n---\n")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.setattr("kiro_crew.skills.skills_dir", lambda: skills)
        agents = tmp_path / "kiro_agents"
        agents.mkdir()
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
        return skills, agents

    def _write(self, agents: Path, resources: list) -> Path:
        spec = agents / "a.json"
        spec.write_text(json.dumps({"name": "alpha", "resources": resources}))
        return spec

    def test_rewrites_home_and_absolute_forms_in_place(self, env) -> None:
        from kiro_crew.agent import migrate_relocated_skill_uris

        skills, agents = env
        spec = self._write(
            agents,
            [
                "file://AGENTS.md",
                f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md",
                "skill://~/.kiro/crew/skills/babysit-other/SKILL.md",
            ],
        )
        assert migrate_relocated_skill_uris() == 1
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [
            "file://AGENTS.md",
            f"skill://~/.kiro/crew/skills/{self.NEW}/SKILL.md",
            "skill://~/.kiro/crew/skills/babysit-other/SKILL.md",
        ]

        spec = self._write(agents, [f"skill://{(skills / self.OLD / 'SKILL.md').as_posix()}"])
        assert migrate_relocated_skill_uris() == 1
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [
            f"skill://{(skills / self.NEW / 'SKILL.md').as_posix()}"
        ]

    def test_drops_the_old_entry_when_the_new_path_is_already_mapped(self, env) -> None:
        from kiro_crew.agent import migrate_relocated_skill_uris

        _skills, agents = env
        new = f"skill://~/.kiro/crew/skills/{self.NEW}/SKILL.md"
        spec = self._write(agents, [new, f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"])
        assert migrate_relocated_skill_uris() == 1
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [new]

    def test_is_idempotent(self, env) -> None:
        from kiro_crew.agent import migrate_relocated_skill_uris

        _skills, agents = env
        self._write(agents, [f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"])
        assert migrate_relocated_skill_uris() == 1
        assert migrate_relocated_skill_uris() == 0

    def test_leaves_a_mapping_whose_old_skill_still_loads(self, env) -> None:
        from kiro_crew.agent import migrate_relocated_skill_uris

        skills, agents = env
        (skills / self.OLD).mkdir(parents=True)
        (skills / self.OLD / "SKILL.md").write_text("---\nname: prepare-pr\n---\n")
        old = f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"
        spec = self._write(agents, [old])
        assert migrate_relocated_skill_uris() == 0
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [old]

    def test_reads_and_writes_inside_the_spec_lock(self, env, monkeypatch) -> None:
        # A concurrent template PATCH holds the same lock; reading before it
        # would write a stale snapshot back over the user's saved edit.
        import kiro_crew.agent as agent_mod

        _skills, agents = env
        self._write(agents, [f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"])
        held: list[bool] = [False]
        seen: list[tuple[str, bool]] = []

        @contextlib.contextmanager
        def recording_lock(agents_dir):
            held[0] = True
            try:
                yield
            finally:
                held[0] = False

        real_read = agent_mod._read_agent_spec
        real_write = agent_mod._atomic_json_write

        def read(*args, **kwargs):
            seen.append(("read", held[0]))
            return real_read(*args, **kwargs)

        def write(*args, **kwargs):
            seen.append(("write", held[0]))
            return real_write(*args, **kwargs)

        monkeypatch.setattr(agent_mod, "agents_spec_lock", recording_lock)
        monkeypatch.setattr(agent_mod, "_read_agent_spec", read)
        monkeypatch.setattr(agent_mod, "_atomic_json_write", write)

        assert agent_mod.migrate_relocated_skill_uris() == 1
        assert seen == [("read", True), ("write", True)]

    def test_leaves_an_enrolled_members_saved_generation_alone(self, env, monkeypatch) -> None:
        # An enrolled member's spec carries a digest its capability intent
        # records; an in-place rewrite would make reconcile refuse sessions.
        from kiro_crew.agent import migrate_relocated_skill_uris

        _skills, agents = env
        old = f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"
        spec = self._write(agents, [old])

        monkeypatch.setattr(
            "kiro_crew.agent_state.get_capabilities",
            lambda name: {"status": "saved"} if name == "alpha" else None,
        )
        assert migrate_relocated_skill_uris() == 0
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [old]

        def unreadable(name):
            raise ValueError("capability_state_invalid")

        monkeypatch.setattr("kiro_crew.agent_state.get_capabilities", unreadable)
        assert migrate_relocated_skill_uris() == 0
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [old]

    def test_asks_for_state_only_for_a_spec_it_would_rewrite(self, env, monkeypatch) -> None:
        # Each get_capabilities call reads and parses the whole capability
        # sidecar, and this pass runs on every agent-config rebuild.
        from kiro_crew.agent import migrate_relocated_skill_uris

        _skills, agents = env
        for i in range(3):
            (agents / f"helper{i}.json").write_text(
                json.dumps(
                    {
                        "name": f"helper{i}",
                        "resources": [
                            "file://AGENTS.md",
                            "skill://~/.kiro/crew/skills/x/SKILL.md",
                        ],
                    }
                ),
                encoding="utf-8",
            )
        spec = self._write(agents, [f"skill://~/.kiro/crew/skills/{self.OLD}/SKILL.md"])
        asked: list[str] = []

        def get_capabilities(name):
            asked.append(name)
            return None

        monkeypatch.setattr("kiro_crew.agent_state.get_capabilities", get_capabilities)
        assert migrate_relocated_skill_uris() == 1
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [
            f"skill://~/.kiro/crew/skills/{self.NEW}/SKILL.md"
        ]
        assert asked == [json.loads(spec.read_text(encoding="utf-8"))["name"]]

    def test_leaves_workspace_relative_and_wildcard_uris_alone(self, env) -> None:
        from kiro_crew.agent import migrate_relocated_skill_uris

        _skills, agents = env
        kept = [f".kiro/skills/{self.OLD}/SKILL.md", "skill://~/.kiro/crew/skills/*/SKILL.md"]
        kept = [f"skill://{kept[0]}", kept[1]]
        spec = self._write(agents, kept)
        assert migrate_relocated_skill_uris() == 0
        assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == kept


class TestMigrateAgentSpecs:
    """migrate_agent_specs lifts Kiro Crew bookkeeping keys into the sidecar."""

    def test_strips_and_lifts_keys(self, tmp_path: Path):
        kiro = tmp_path / "kiro_agents"
        kiro.mkdir()
        (kiro / "a.json").write_text(
            json.dumps({"name": "alpha", "model": "m", "model_managed": False})
        )
        (kiro / "b.json").write_text(json.dumps({"name": "beta", "cc_model": "claude-sonnet-4.6"}))
        (kiro / "c.json").write_text(json.dumps({"name": "gamma", "model": "m"}))
        with patch("kiro_crew.agent.KIRO_AGENTS_DIR", kiro):
            cleaned = migrate_agent_specs()
        assert cleaned == 2
        assert "model_managed" not in json.loads((kiro / "a.json").read_text(encoding="utf-8"))
        assert "cc_model" not in json.loads((kiro / "b.json").read_text(encoding="utf-8"))
        assert agent_state.get_model_managed("alpha") is False
        assert agent_state.get_cc_model("beta") == "claude-sonnet-4.6"

    def test_idempotent(self, tmp_path: Path):
        kiro = tmp_path / "kiro_agents"
        kiro.mkdir()
        (kiro / "a.json").write_text(json.dumps({"name": "alpha", "model_managed": True}))
        with patch("kiro_crew.agent.KIRO_AGENTS_DIR", kiro):
            assert migrate_agent_specs() == 1
            assert migrate_agent_specs() == 0

    def test_does_not_clobber_authoritative_sidecar(self, tmp_path: Path):
        agent_state.set_model_managed("alpha", False)
        kiro = tmp_path / "kiro_agents"
        kiro.mkdir()
        (kiro / "a.json").write_text(json.dumps({"name": "alpha", "model_managed": True}))
        with patch("kiro_crew.agent.KIRO_AGENTS_DIR", kiro):
            migrate_agent_specs()
        assert agent_state.get_model_managed("alpha") is False

    def test_installed_spec_is_schema_clean(self, tmp_path: Path):
        """After install the written spec carries no Kiro Crew bookkeeping keys."""
        cfg_dir = _bundled_defaults(tmp_path)
        path = _run_install(tmp_path, cfg_dir)
        config = json.loads(path.read_text(encoding="utf-8"))
        assert "model_managed" not in config
        assert "cc_model" not in config


class TestRefreshDynamicFieldsSyncsConfigModel:
    """config.json agent.model must propagate into the kiro agent file so
    kiro-cli's --agent startup load matches it."""

    def _write_mc_config(self, tmp_path: Path, model) -> Path:
        mc = tmp_path / "config.json"
        body = {} if model is None else {"agent": {"model": model}}
        mc.write_text(json.dumps(body), encoding="utf-8")
        return mc

    def test_explicit_config_model_overrides_managed_default(self, tmp_path: Path):
        from kiro_crew.agent import _refresh_dynamic_fields

        # model_managed=True would re-sync the agent file from the shipped
        # default; an explicit config.json pick must still win.
        agent_state.set_model_managed("kirocrew", True)
        mc = self._write_mc_config(tmp_path, "claude-opus-4.8")
        config = {"name": "kirocrew", "model": "stale-from-install"}
        with patch("kiro_crew.agent._mc_config_path", return_value=mc):
            _refresh_dynamic_fields(config)
        assert config["model"] == "claude-opus-4.8"

    @pytest.mark.parametrize(
        ("config_model", "spec_model"),
        [
            # "auto" defers to managed/shipped resolution; it must not overwrite
            # the existing agent-file model with the literal "auto".
            pytest.param(
                "auto", "claude-haiku-4.5", id="test_auto_sentinel_does_not_clobber_agent_model"
            ),
            pytest.param(
                None,
                "claude-sonnet-4.6",
                id="test_no_config_model_leaves_agent_model_untouched",
            ),
        ],
    )
    def test_a_deferring_config_model_leaves_the_agent_model_untouched(
        self, tmp_path: Path, config_model: str | None, spec_model: str
    ):
        from kiro_crew.agent import _refresh_dynamic_fields

        mc = self._write_mc_config(tmp_path, config_model)
        config = {"name": "kirocrew", "model": spec_model}
        with patch("kiro_crew.agent._mc_config_path", return_value=mc):
            _refresh_dynamic_fields(config)
        assert config["model"] == spec_model


class TestResetAgentModel:
    """The explicit way back to the shipped default.

    Ownership of a spec's ``model`` cannot be inferred -- a value an older
    build's propagation wrote and one the user typed in are identical on disk --
    so the reset is a user action, and these tests pin that it clears BOTH halves
    of the state (the spec pin and the sidecar flag) and never guesses.
    """

    def _spec(self, tmp_path: Path, stem: str, body: dict) -> Path:
        spec = tmp_path / f"{stem}.json"
        spec.write_text(json.dumps(body), encoding="utf-8")
        return spec

    def test_clear_model_pin_drops_the_pin_and_resumes_tracking(self):
        from kiro_crew.agent import clear_model_pin

        config = {"name": "kirocrew", "model": "claude-opus-4.8"}
        clear_model_pin(config, "kirocrew")
        assert "model" not in config
        assert agent_state.get_model_managed("kirocrew") is True

    def test_clear_model_pin_is_idempotent_with_no_pin(self):
        from kiro_crew.agent import clear_model_pin

        config: dict = {"name": "kirocrew"}
        clear_model_pin(config, "kirocrew")
        assert "model" not in config
        assert agent_state.get_model_managed("kirocrew") is True

    def test_reset_writes_the_spec_and_reports_the_previous_model(
        self, tmp_path: Path, monkeypatch
    ):
        import kiro_crew.agent as agent_mod

        self._spec(tmp_path, "kirocrew", {"name": "kirocrew", "model": "claude-opus-4.8"})
        monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)

        spec_path, previous = agent_mod.reset_agent_model("kirocrew")

        assert previous == "claude-opus-4.8"
        assert json.loads(spec_path.read_text(encoding="utf-8")) == {"name": "kirocrew"}
        assert agent_state.get_model_managed("kirocrew") is True

    def test_reset_overrides_an_explicit_freeze(self, tmp_path: Path, monkeypatch):
        """A frozen editor pick is the user's own answer, and asking for a reset
        is a NEWER answer from the same user -- so it wins."""
        import kiro_crew.agent as agent_mod

        agent_state.set_model_managed("kirocrew", False)
        self._spec(tmp_path, "kirocrew", {"name": "kirocrew", "model": "claude-haiku-4.5"})
        monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)

        agent_mod.reset_agent_model("kirocrew")
        assert agent_state.get_model_managed("kirocrew") is True

    def test_reset_never_writes_bookkeeping_into_the_spec(self, tmp_path: Path, monkeypatch):
        """kiro-cli validates specs with deny_unknown_fields and drops the whole
        agent on an unknown key, so a stray sidecar key must be lifted out."""
        import kiro_crew.agent as agent_mod

        self._spec(
            tmp_path,
            "kirocrew",
            {"name": "kirocrew", "model": "claude-opus-4.8", "cc_model": "claude-sonnet-4.6"},
        )
        monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)

        spec_path, _ = agent_mod.reset_agent_model("kirocrew")
        written = json.loads(spec_path.read_text(encoding="utf-8"))
        assert "cc_model" not in written and "model_managed" not in written
        assert agent_state.get_cc_model("kirocrew") == "claude-sonnet-4.6"

    def test_reset_resolves_a_spec_whose_filename_differs_from_its_name(
        self, tmp_path: Path, monkeypatch
    ):
        import kiro_crew.agent as agent_mod

        self._spec(tmp_path, "some-file", {"name": "custom-agent", "model": "claude-haiku-4.5"})
        monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)

        spec_path, previous = agent_mod.reset_agent_model("custom-agent")
        assert spec_path.name == "some-file.json"
        assert previous == "claude-haiku-4.5"

    def test_reset_refuses_an_agent_with_no_spec(self, tmp_path: Path, monkeypatch):
        import kiro_crew.agent as agent_mod

        monkeypatch.setattr(agent_mod, "kiro_agents_dir_path", lambda: tmp_path)
        with pytest.raises(FileNotFoundError):
            agent_mod.reset_agent_model("kirocrew")
        # Nothing was claimed on a failed reset.
        assert agent_state.get_model_managed("kirocrew") is None

    def test_refresh_still_leaves_an_unrecorded_spec_alone(self, tmp_path: Path):
        """The counterpart contract: with no sidecar entry the refresh must not
        reclassify a pin on its own. Inferring ownership from the value is what
        makes the explicit reset necessary rather than optional."""
        from kiro_crew.agent import _refresh_dynamic_fields

        mc = tmp_path / "config.json"
        mc.write_text(json.dumps({"agent": {"model": "auto"}}), encoding="utf-8")
        config = {"name": "kirocrew", "model": "claude-opus-4.8"}
        with patch("kiro_crew.agent._mc_config_path", return_value=mc):
            _refresh_dynamic_fields(config)
        assert config["model"] == "claude-opus-4.8"
        assert agent_state.get_model_managed("kirocrew") is None


class TestRefreshDynamicFieldsWrongTypedAgentSection:
    """The spec builder reads the config ``agent`` section as a dict. A ``None``
    or missing section means inherit; a truthy non-dict value (a list or a
    string from a hand-edited config.json) also degrades to inherit rather than
    reaching ``.get`` on a non-dict, matching the validated loader."""

    @pytest.mark.parametrize("bad_agent", [["x"], "oops", 123, 1.5])
    def test_a_truthy_non_dict_agent_section_does_not_raise(self, tmp_path, bad_agent):
        from kiro_crew.agent import _refresh_dynamic_fields

        mc = tmp_path / "config.json"
        mc.write_text(json.dumps({"agent": bad_agent}), encoding="utf-8")
        config = {"name": "kirocrew", "model": "sentinel"}
        with patch("kiro_crew.agent._mc_config_path", return_value=mc):
            _refresh_dynamic_fields(config)
        # No model was pulled from the malformed section, so the sentinel the
        # builder started with is not overwritten by a config-derived pick.
        assert config["model"] == "sentinel"

    def test_a_valid_agent_model_is_still_applied(self, tmp_path):
        from kiro_crew.agent import _refresh_dynamic_fields

        mc = tmp_path / "config.json"
        mc.write_text(json.dumps({"agent": {"model": "claude-chosen"}}), encoding="utf-8")
        config = {"name": "kirocrew", "model": "sentinel"}
        with patch("kiro_crew.agent._mc_config_path", return_value=mc):
            _refresh_dynamic_fields(config)
        assert config["model"] == "claude-chosen"
