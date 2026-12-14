"""Chat runtime sharing: the codex era and the KAS engine-mount refusal.

Split out of ``test_chat_runtime_sharing_cleanup.py`` for the file line cap. A codex
process authenticates from its own ``auth.json``, so its placement keys on that file;
and a KAS chat below the sharing floor refuses while the engine mount may be on.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime, fresh_table_fixture  # noqa: F401

from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class TestTheCodexEraIsCodexsOwnCredential:
    """A codex process authenticates from ``$CODEX_HOME/auth.json``, never from Kiro's
    sign-in, so its placement keys and re-confirms on that file, not the Kiro era."""

    @staticmethod
    def _write_chatgpt_auth(path, *, account, user, access, refresh, last_refresh):
        import base64
        import json

        claims = {"https://api.openai.com/auth": {"chatgpt_user_id": user}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        path.write_text(
            json.dumps(
                {
                    "OPENAI_API_KEY": None,
                    "tokens": {
                        "id_token": f"h.{payload}.s",
                        "access_token": access,
                        "refresh_token": refresh,
                        "account_id": account,
                    },
                    "last_refresh": last_refresh,
                }
            ),
            encoding="utf-8",
        )

    def test_the_era_follows_the_codex_account(self, tmp_path):
        from kiro_crew.providers.chat_share import codex_spawn_identity

        env = {"CODEX_HOME": str(tmp_path)}
        auth = tmp_path / "auth.json"
        missing = codex_spawn_identity(env)
        # No file: the adapter reads a key from the environment, which a running
        # gateway can change, so nothing stable keys the process: no sharing.
        assert missing == ""
        self._write_chatgpt_auth(
            auth, account="acct-A", user="u-1", access="a1", refresh="r1", last_refresh="t1"
        )
        signed_in_a = codex_spawn_identity(env)
        assert signed_in_a.startswith("codex:")
        # Another account, or another person in the same workspace, is a new era.
        self._write_chatgpt_auth(
            auth, account="acct-B", user="u-1", access="a1", refresh="r1", last_refresh="t1"
        )
        assert codex_spawn_identity(env) not in (signed_in_a, missing)
        self._write_chatgpt_auth(
            auth, account="acct-A", user="u-2", access="a1", refresh="r1", last_refresh="t1"
        )
        assert codex_spawn_identity(env) != signed_in_a
        # The era names the account, never a secret from the file.
        assert "acct" not in codex_spawn_identity(env)

    def test_another_codex_home_with_the_same_login_is_another_era(self, tmp_path):
        """The home holds the config the process loads and the store its threads go
        to, so a CODEX_HOME moved to a copy of the same login founds a new process."""
        from kiro_crew.providers.chat_share import codex_spawn_identity

        eras = []
        for name in ("home-a", "home-b"):
            home = tmp_path / name
            home.mkdir()
            self._write_chatgpt_auth(
                home / "auth.json",
                account="acct-A",
                user="u-1",
                access="a1",
                refresh="r1",
                last_refresh="t1",
            )
            eras.append(codex_spawn_identity({"CODEX_HOME": str(home)}))
        assert eras[0].startswith("codex:") and eras[0] != eras[1]

    def test_the_home_is_the_one_codex_home_resolves(self, tmp_path, monkeypatch):
        """``codex_transcripts.codex_home`` is the one reading of the codex home: the
        overlay's CODEX_HOME wins over the gateway's, an overlay without one falls
        back to it, an overlay HOME moves ``~/.codex``, and a relative home (which
        codex resolves from a cwd the gateway cannot name) fails closed."""
        from kiro_crew import platform_compat
        from kiro_crew.providers.chat_share import codex_spawn_identity

        homes = {}
        for name in ("gw", "overlay", "user/.codex"):
            home = tmp_path / name
            home.mkdir(parents=True)
            self._write_chatgpt_auth(
                home / "auth.json",
                account="acct-A",
                user="u-1",
                access="a1",
                refresh="r1",
                last_refresh="t1",
            )
            homes[name] = home
        monkeypatch.setenv("CODEX_HOME", str(homes["gw"]))
        gateway = codex_spawn_identity({})
        assert gateway.startswith("codex:")
        assert codex_spawn_identity(None) == gateway
        overlaid = codex_spawn_identity({"CODEX_HOME": str(homes["overlay"])})
        assert overlaid.startswith("codex:") and overlaid != gateway
        assert codex_spawn_identity({"CODEX_HOME": "relative/home"}) == ""
        if not platform_compat.IS_WINDOWS:
            monkeypatch.delenv("CODEX_HOME")
            moved = codex_spawn_identity({"HOME": str(tmp_path / "user")})
            assert moved.startswith("codex:") and moved not in (gateway, overlaid)

    def test_a_token_refresh_keeps_the_era(self, tmp_path):
        """codex rewrites tokens and last_refresh on every refresh; a later chat must
        still join the process the earlier one founded."""
        from kiro_crew.providers.chat_share import codex_spawn_identity

        env = {"CODEX_HOME": str(tmp_path)}
        auth = tmp_path / "auth.json"
        self._write_chatgpt_auth(
            auth, account="acct-A", user="u-1", access="a1", refresh="r1", last_refresh="t1"
        )
        before = codex_spawn_identity(env)
        self._write_chatgpt_auth(
            auth, account="acct-A", user="u-1", access="a2", refresh="r2", last_refresh="t2"
        )
        assert codex_spawn_identity(env) == before

    def test_an_api_key_sign_in_is_keyed_by_the_key(self, tmp_path):
        from kiro_crew.providers.chat_share import codex_spawn_identity

        env = {"CODEX_HOME": str(tmp_path)}
        auth = tmp_path / "auth.json"
        auth.write_text('{"OPENAI_API_KEY": "sk-one", "tokens": null}', encoding="utf-8")
        one = codex_spawn_identity(env)
        assert one.startswith("codex:") and "sk-one" not in one
        auth.write_text('{"OPENAI_API_KEY": "sk-two", "tokens": null}', encoding="utf-8")
        assert codex_spawn_identity(env) not in ("", one)

    @pytest.mark.parametrize(
        "body",
        [
            "not json",
            "[]",
            '{"tokens": {"access_token": "a"}}',
            '{"OPENAI_API_KEY": null, "tokens": null}',
        ],
    )
    def test_a_file_naming_no_account_fails_closed(self, tmp_path, body):
        from kiro_crew.providers.chat_share import codex_spawn_identity

        (tmp_path / "auth.json").write_text(body, encoding="utf-8")
        assert codex_spawn_identity({"CODEX_HOME": str(tmp_path)}) == ""

    def test_an_unreadable_credential_fails_closed(self, tmp_path):
        from kiro_crew.providers.chat_share import codex_spawn_identity

        (tmp_path / "auth.json").mkdir()
        assert codex_spawn_identity({"CODEX_HOME": str(tmp_path)}) == ""

    def test_the_claude_era_follows_the_signed_in_account(self, tmp_path):
        import json

        from kiro_crew.providers.chat_share import _self_signed_era, claude_spawn_identity

        env = {"CLAUDE_CONFIG_DIR": str(tmp_path)}
        cfg = tmp_path / ".claude.json"
        missing = claude_spawn_identity(env)
        assert missing and missing == claude_spawn_identity(env)
        cfg.write_text(json.dumps({"numStartups": 1}), encoding="utf-8")
        no_account = claude_spawn_identity(env)
        assert no_account and no_account not in (missing,)

        def signed_in(account: str, **rest: object) -> str:
            data = {"oauthAccount": {"accountUuid": account, "organizationUuid": "org-1"}, **rest}
            cfg.write_text(json.dumps(data), encoding="utf-8")
            return claude_spawn_identity(env)

        a = signed_in("acct-A")
        assert a.startswith("claude:") and a not in (missing, no_account)
        # Claude Code rewrites its config and its credentials file all the time
        # (counters, token refresh, MCP sign-ins); none of that moves the era.
        assert signed_in("acct-A", numStartups=7) == a
        (tmp_path / ".credentials.json").write_text('{"token": "x"}', encoding="utf-8")
        assert claude_spawn_identity(env) == a
        assert signed_in("acct-B") not in (a, missing, no_account)
        assert "acct" not in claude_spawn_identity(env)
        cfg.write_text("{not json", encoding="utf-8")
        assert claude_spawn_identity(env) == ""
        # KAS reads Kiro's sign-in, so it has no self-signed era.
        assert _self_signed_era(ACP_BACKEND_KAS) is None

    def test_the_claude_era_follows_the_credential_the_process_inherits(self, tmp_path):
        """With no Claude Code account, a key or endpoint the gateway's environment
        or the start's ``extra_env`` changes founds a new process."""
        from kiro_crew.providers.chat_share import _self_signed_era, claude_spawn_identity

        env = {"CLAUDE_CONFIG_DIR": str(tmp_path), "ANTHROPIC_API_KEY": "sk-old"}
        old = claude_spawn_identity(env)
        assert old == claude_spawn_identity(dict(env))
        assert "sk-old" not in old
        rotated = claude_spawn_identity({**env, "ANTHROPIC_API_KEY": "sk-new"})
        assert rotated != old
        moved = claude_spawn_identity({**env, "ANTHROPIC_BASE_URL": "https://proxy.example"})
        assert moved not in (old, rotated)
        bedrock = claude_spawn_identity({**env, "CLAUDE_CODE_USE_BEDROCK": "1"})
        assert bedrock not in (old, rotated, moved)
        # A Claude Code token, an AWS identity and a Vertex credential each move it.
        seen = {old, rotated, moved, bedrock}
        for name, value in (
            ("CLAUDE_CODE_OAUTH_TOKEN", "tok-2"),
            ("AWS_PROFILE", "other"),
            ("AWS_ACCESS_KEY_ID", "AKIDOTHER"),
            ("CLOUD_ML_REGION", "europe-west4"),
            ("GOOGLE_APPLICATION_CREDENTIALS", "/creds/other.json"),
        ):
            era = claude_spawn_identity({**env, name: value})
            assert era not in seen, name
            seen.add(era)
        # An unrelated variable is no credential.
        assert claude_spawn_identity({**env, "HOME_THEME": "dark"}) == old
        # The start's extra_env counts, over the gateway's environment.
        assert claude_spawn_identity(env, {"ANTHROPIC_API_KEY": "sk-new"}) == rotated
        assert (
            _self_signed_era(ACP_BACKEND_CLAUDE, {"CLAUDE_CONFIG_DIR": str(tmp_path)}) is not None
        )

    def test_the_goose_era_follows_the_provider_not_its_secrets(self, tmp_path):
        from kiro_crew.providers.chat_share import goose_spawn_identity

        env = {"GOOSE_PATH_ROOT": str(tmp_path)}
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        cfg = config_dir / "config.yaml"
        # No config and no provider in the environment: no account can be named.
        assert goose_spawn_identity(env) == ""

        def provider(name: str, host: str, **rest: object) -> str:
            lines = [f"GOOSE_PROVIDER: {name}", f"OPENAI_HOST: {host}"]
            lines += [f"{key}: {value}" for key, value in rest.items()]
            cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return goose_spawn_identity(env)

        a = provider("openai", "https://a.example")
        assert a.startswith("goose:") and "openai" not in a
        # goose writes the last model it ran and other keys while it runs, and a
        # token refresh rewrites its secrets; none of that moves the era.
        assert provider("openai", "https://a.example", GOOSE_MODEL="m2") == a
        (config_dir / "secrets.yaml").write_text("OPENAI_API_KEY: k2\n", encoding="utf-8")
        assert goose_spawn_identity(env) == a
        # Another endpoint or provider founds a new process.
        assert provider("openai", "https://b.example") not in ("", a)
        assert provider("anthropic", "https://a.example") not in ("", a)
        # The environment names the provider over the file, as goose resolves it.
        provider("openai", "https://a.example")
        assert goose_spawn_identity({**env, "GOOSE_PROVIDER": "anthropic"}) != a
        # An endpoint only the environment names counts too, and its change moves it.
        only_env = {**env, "OLLAMA_HOST": "http://h1"}
        assert goose_spawn_identity(only_env) not in ("", a)
        assert goose_spawn_identity({**env, "OLLAMA_HOST": "http://h2"}) != goose_spawn_identity(
            only_env
        )
        # A key the environment hands the child is in it: a rotated one founds a new
        # process, the same one joins, and the era carries nothing of the key.
        keyed = {**env, "OPENAI_API_KEY": "sk-old"}
        old = goose_spawn_identity(keyed)
        assert old not in ("", a) and "sk-old" not in old
        assert goose_spawn_identity(dict(keyed)) == old
        assert goose_spawn_identity({**env, "OPENAI_API_KEY": "sk-new"}) not in ("", old)
        assert goose_spawn_identity({**env, "AWS_PROFILE": "p2"}) != a
        # Another goose home with the same provider, hosts and keys founds a new
        # process: its config, credential and session stores are another home's.
        other = tmp_path / "other"
        (other / "config").mkdir(parents=True)
        (other / "config" / "config.yaml").write_text(cfg.read_text(encoding="utf-8"))
        assert goose_spawn_identity({"GOOSE_PATH_ROOT": str(other)}) not in ("", a)
        assert goose_spawn_identity({**env, "XDG_DATA_HOME": "/elsewhere"}) not in ("", a)
        assert goose_spawn_identity(dict(env)) == a
        # Unreadable or not a mapping: fail closed.
        cfg.write_text("key: [unclosed\n", encoding="utf-8")
        assert goose_spawn_identity(env) == ""
        cfg.write_text("- a list\n", encoding="utf-8")
        assert goose_spawn_identity(env) == ""

    def test_the_goose_era_reads_the_provider_agent_env_hands_the_child(
        self, tmp_path, monkeypatch
    ):
        """``agent.env`` reaches goose's environment, so a provider named there counts."""
        from kiro_crew.acp import agent_env
        from kiro_crew.providers.chat_share import goose_spawn_identity

        monkeypatch.setenv("GOOSE_PATH_ROOT", str(tmp_path))
        monkeypatch.delenv("GOOSE_PROVIDER", raising=False)
        monkeypatch.setattr(agent_env, "agent_env_overlay", lambda: {})
        assert goose_spawn_identity() == ""
        monkeypatch.setattr(agent_env, "agent_env_overlay", lambda: {"GOOSE_PROVIDER": "openai"})
        assert goose_spawn_identity().startswith("goose:")
        # The start's extra_env counts too, over the gateway's environment.
        assert goose_spawn_identity(env_overrides={"OPENAI_API_KEY": "k"}) not in (
            "",
            goose_spawn_identity(),
        )

    def _real_confirmation(self, monkeypatch, codex_eras):
        import kiro_crew.providers.chat_share as share_mod
        import kiro_crew.sandbox as sandbox_mod
        from kiro_crew.providers import chat_share_fabric as share_fabric

        pending = list(codex_eras)
        monkeypatch.setattr(
            share_mod,
            "codex_spawn_identity",
            lambda env=None: pending.pop(0) if len(pending) > 1 else pending[0],
        )
        monkeypatch.setattr(share_mod, "agent_spec_generation", lambda w, a: "gen-1")
        monkeypatch.setattr(share_fabric, "agent_spec_generation", lambda w, a: "gen-1")
        monkeypatch.setattr(share_mod, "_kas_telemetry_for", lambda *a: True)
        monkeypatch.setattr(share_fabric, "_kas_telemetry_for", lambda *a: True)
        monkeypatch.setattr(sandbox_mod, "effective_sandbox_mode", lambda mode: "auto")
        monkeypatch.setattr(sandbox_mod, "_forward_ssh_auth_sock", lambda mode, hidden: False)

    def test_codex_chats_with_no_kiro_sign_in_share_one_process(self, fresh_table, monkeypatch):
        """The codex-only operator: no Kiro era at all, one codex credential."""
        self._real_confirmation(monkeypatch, ["codex:aaa"])
        rt = _PlacedRuntime(backend=ACP_BACKEND_CODEX)
        spawn = spawner(rt)

        async def scenario():
            starts = [
                make_placement(
                    provider=_PlacementProvider(era="", backend=ACP_BACKEND_CODEX),
                    session_key=f"dashboard:chat-{i}-1790000000",
                    harness_era="codex:aaa",
                )
                for i in (1, 2)
            ]
            return [await p.place(spawn) for p in starts], starts

        placed, starts = asyncio.run(scenario())
        assert placed == [rt, rt]
        assert spawn.calls == [rt]
        assert [p.joined for p in starts] == [False, True]

    def test_a_codex_sign_in_that_moves_during_placement_never_joins(
        self, fresh_table, monkeypatch
    ):
        """The confirm re-reads the CODEX credential: a sign-in to another codex
        account landing in the window founds a new process on the fresh key."""
        rt_a, rt_b = _PlacedRuntime(backend=ACP_BACKEND_CODEX), _PlacedRuntime(
            pid=4343, backend=ACP_BACKEND_CODEX
        )
        spawn = spawner(rt_a, rt_b)

        async def scenario():
            founder = make_placement(
                provider=_PlacementProvider(era="", backend=ACP_BACKEND_CODEX),
                harness_era="codex:aaa",
            )
            joiner = make_placement(
                provider=_PlacementProvider(era="", backend=ACP_BACKEND_CODEX),
                session_key="dashboard:chat-2-1790000000",
                harness_era="codex:aaa",
            )
            self._real_confirmation(monkeypatch, ["codex:aaa"])
            await founder.place(spawn)
            self._real_confirmation(monkeypatch, ["codex:bbb"])
            return await joiner.place(spawn), joiner

        placed, joiner = asyncio.run(scenario())
        assert placed is rt_b
        assert joiner.joined is False


def test_an_older_kas_route_refuses_while_the_engine_mount_may_be_on(monkeypatch):
    """Below the floor on its own route, a chat under the ``kas_subagents`` preview may
    carry the engine's sub-agent mount, which the spec read does not see."""
    from types import SimpleNamespace

    import kiro_crew.providers.chat_share as share_mod
    from kiro_crew.acp import kas_engine_subagents as engine
    from kiro_crew.config import live
    from kiro_crew.providers import chat_share_fabric as share_fabric

    monkeypatch.setattr(share_mod, "kas_chat_sharing_ready", lambda pin="", floor=(): False)
    monkeypatch.setattr(share_fabric, "kas_chat_sharing_ready", lambda pin="", floor=(): False)
    monkeypatch.setattr(share_mod, "agent_spawns_native_subagents", lambda w, a, b="": False)
    monkeypatch.setattr(share_fabric, "agent_spawns_native_subagents", lambda w, a, b="": False)
    previews = {engine.KAS_SUBAGENTS_PREVIEW: True}
    cfg = SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    provider = _PlacementProvider(backend=ACP_BACKEND_KAS)
    assert asyncio.run(share_fabric._refuses_native_subagents(provider, "/w", "a", ACP_BACKEND_KAS))
    previews.clear()
    assert not asyncio.run(
        share_fabric._refuses_native_subagents(provider, "/w", "a", ACP_BACKEND_KAS)
    )
