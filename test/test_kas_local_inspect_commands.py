"""``/model``, ``/tools``, ``/mcp``, ``/context``, ``/usage``, ``/help`` and ``/agent``
on KAS are answered by the dashboard.

KAS has no command channel, so the slash gate answers these itself. They
are read from state the dashboard already holds: the slot's model pin
and the session's advertised list, the agent entry the session registered with
KAS, the slot's MCP session report, the context meter's reading, the credit
counter's cached reading, the ``/`` menu's own list and the pickable agents. None of them reaches the model or claims
a session, and none prints a server's env, headers, command or args.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from chat_test_helpers import _make_state
from session_handle_helpers import bare_session_handle

from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.chat_runner import _run_chat, effective_session_key
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.synthetic_credentials import github_classic

_SECRET = github_classic(seed=407)


@pytest.fixture(autouse=True)
def _no_spec_hooks(_floor_monkeypatch):
    """KAS has Crew fire spec hooks; these doubles carry no projection to refresh."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._prepare_spec_hooks",
        AsyncMock(return_value=([], False, None)),
    )

    async def _claimed(_sessions, _key, _agent, claimed, _claim):
        return claimed

    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.reproject_claimed_session", _claimed
    )


def _live(tmp_path, backend: str = ACP_BACKEND_KAS, *, alive: bool = True):
    client = MagicMock(spec=AcpProvider)
    client.capabilities = capabilities_for(backend)
    client.manual_compact_unsupported_backend = None
    client.is_process_alive.return_value = True
    client.available_models.return_value = []
    calls = MagicMock()

    async def _record(msg):
        calls(msg)
        return
        yield  # pragma: no cover - generator shape only

    client.stream = _record
    client.stream_command = _record

    state = _make_state(tmp_path)
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("inspect-slot")
    state.sessions._sessions = {effective_session_key(slot): SimpleNamespace(provider=client)}
    state.sessions.get_provider = MagicMock(return_value=client)
    state.sessions.is_provider_alive = AsyncMock(return_value=alive)
    return state, slot, client, calls


def _reply(slot) -> str:
    return "\n".join(m.get("content", "") for m in slot.messages)


def _assert_local(state, calls) -> None:
    calls.assert_not_called()
    state.sessions.get_or_create.assert_not_called()


class TestModel:
    @pytest.mark.asyncio
    async def test_shows_the_pin_and_the_sessions_list(self, tmp_path) -> None:
        """RED on main: ``/model`` only got the "doesn't work with KAS" notice."""
        state, slot, client, calls = _live(tmp_path)
        slot.model = "claude-x"
        client.available_models.return_value = [{"modelId": "auto"}, {"modelId": "claude-x"}]

        await _run_chat(state, slot, "/model")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Model: `claude-x`" in text, text
        assert "`auto`, `claude-x`" in text, text
        assert "doesn't work with KAS" not in text

    @pytest.mark.asyncio
    async def test_falls_back_to_the_pickers_catalog(self, tmp_path, _floor_monkeypatch) -> None:
        """On the kiro-cli relay route the picker lists the ``--list-models``
        catalog while the session advertises nothing; ``/model`` lists the same."""
        from kiro_crew.dashboard.handlers import agents as picker

        state, slot, _client, calls = _live(tmp_path)
        _floor_monkeypatch.setattr(
            picker._catalog_cache,
            "models",
            [{"model_id": "auto", "model_name": "auto"}, {"model_id": "m-2", "model_name": "m-2"}],
        )

        await _run_chat(state, slot, "/model")

        _assert_local(state, calls)
        assert "`auto`, `m-2`" in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_the_pickers_catalog_is_narrowed_as_the_picker_narrows_it(
        self, tmp_path, _floor_monkeypatch
    ) -> None:
        """Another live session that advertises only ``auto`` narrows the picker's
        list; ``/model`` lists the same narrowed set, not the raw catalog."""
        from kiro_crew.dashboard.handlers import agents as picker

        state, slot, client, calls = _live(tmp_path, alive=False)
        other = MagicMock(spec=AcpProvider)
        other.capabilities = capabilities_for(ACP_BACKEND_KIRO)
        other.available_models.return_value = [{"modelId": "auto"}]
        other.maybe_refresh_available_models = AsyncMock(return_value=[{"modelId": "auto"}])
        state.sessions.active_providers = MagicMock(return_value=[other])
        _floor_monkeypatch.setattr(
            picker._catalog_cache,
            "models",
            [{"model_id": "auto", "model_name": "auto"}, {"model_id": "m-2", "model_name": "m-2"}],
        )

        await _run_chat(state, slot, "/model")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Available: `auto`" in text, text
        assert "m-2" not in text, text

    @pytest.mark.asyncio
    async def test_falls_back_to_the_recorded_catalog(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path, alive=False)

        with patch(
            "kiro_crew.dashboard.kas_local_commands._inspect_catalog_model_ids",
            return_value=["auto", "m-1"],
        ):
            await _run_chat(state, slot, "/model")

        _assert_local(state, calls)
        assert "`auto`, `m-1`" in _reply(slot)

    @pytest.mark.asyncio
    async def test_an_id_runs_the_pickers_transaction_as_its_own_turn(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)
        switch = AsyncMock(
            return_value=web.json_response({"ok": True, "model": "m-1", "deferred": True})
        )

        with patch("kiro_crew.dashboard.chat_handlers.switch_slot_model", switch):
            await _run_chat(state, slot, "/model  m-1 ")

        _assert_local(state, calls)
        switch.assert_awaited_once()
        args = switch.await_args.args
        assert args[3] == "m-1"
        caller = args[4]
        assert caller.own_turn is True and caller.owner is False and caller.request is None
        assert "Model set to `m-1`. It applies when the current turn ends." in _reply(slot)

    @pytest.mark.asyncio
    async def test_a_refused_pick_says_why(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)
        switch = AsyncMock(
            return_value=web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        )

        with patch("kiro_crew.dashboard.chat_handlers.switch_slot_model", switch):
            await _run_chat(state, slot, "/model m-1")

        _assert_local(state, calls)
        assert "Could not switch the model to `m-1`: a turn is in flight" in _reply(slot)


class TestSwitchTransaction:
    """The picker and the command run ONE transaction; only who asked differs."""

    @pytest.mark.asyncio
    async def test_the_command_is_not_busy_on_its_own_turn(self, tmp_path) -> None:
        from kiro_crew.dashboard.chat_handlers import SlotAgentSwitchCaller, switch_slot_model

        state, slot, _client, _calls = _live(tmp_path)
        state.sessions.get_provider = MagicMock(return_value=None)
        slot._turn_admission_reserved = True

        picker = await switch_slot_model(
            state, slot, slot.key, "auto", SlotAgentSwitchCaller(app="", remote="", owner=False)
        )
        assert picker.status == 200
        assert '"deferred": true' in picker.text

        slot.model = ""
        slot._deferred_model_switch_key = None
        own = await switch_slot_model(
            state, slot, slot.key, "auto", SlotAgentSwitchCaller.for_turn(slot)
        )
        assert own.status == 200, own.text
        assert "deferred" not in own.text
        assert slot.model == "auto"


def _registered_entry() -> dict:
    return {
        "id": "kirocrew",
        "tools": ["read_file", "shell", "@kirocrew-core", "@gh"],
        "excludedTools": ["delete_file"],
        "permissions": {
            "rules": [
                {"capability": "mcp", "match": ["kirocrew-core/*"], "effect": "allow"},
                {"capability": "web_fetch", "effect": "allow"},
                {"capability": "fs_write", "effect": "allow"},
                {"capability": "fs_write", "effect": "ask"},
            ]
        },
        "_crewAnsweredBuiltins": ["read_file"],
        "mcpServers": {
            "gh": {
                "command": "gh-mcp",
                "args": ["--token", _SECRET],
                "env": {"GITHUB_TOKEN": _SECRET},
            },
            "web": {"url": "https://example.test/mcp", "headers": {"X-Api-Key": _SECRET}},
        },
    }


class TestTools:
    @pytest.mark.asyncio
    async def test_lists_the_registered_agent_without_credentials(self, tmp_path) -> None:
        """RED on main: ``/tools`` only got the "doesn't work with KAS" notice."""
        state, slot, client, calls = _live(tmp_path)
        client.kas_registered_agents = [{"id": "other", "tools": "*"}, _registered_entry()]
        client.kas_projected_agent = "kirocrew"
        client.kas_active_mode_id = ""

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Tools for agent `kirocrew`" in text, text
        assert "`read_file`, `shell`, `@kirocrew-core`, `@gh`" in text
        assert "Not offered: `delete_file`" in text
        assert "MCP servers in this agent: `gh`, `web`" in text
        assert "Runs without asking: `@kirocrew-core/*`, `web_fetch`" in text
        # An unscoped ask cancels the allow, as KAS resolves it.
        assert "fs_write" not in text
        assert "after Crew's checks: `read_file`" in text
        for leaked in (_SECRET, "GITHUB_TOKEN", "X-Api-Key", "gh-mcp", "example.test"):
            assert leaked not in text, leaked

    @staticmethod
    def _switched(tmp_path, mode_id: str):
        """A session whose batch holds a crewmate under a KAS-reserved id, now on *mode_id*.

        The handle sets ``kas_projected_agent`` to the crewmate id behind the
        mode, which is the mode id itself for a mode Crew did not register.
        """
        from kiro_crew.acp._dispatch import kas_crew_agent_id

        state, slot, client, calls = _live(tmp_path)
        entries = [
            {"id": "kirocrew", "tools": ["read_file"]},
            {"id": "vibe", "tools": ["crewmate_only_tool"]},
        ]
        client.kas_registered_agents = entries
        client.kas_projected_agent = kas_crew_agent_id(entries, mode_id)
        client.kas_active_mode_id = mode_id
        return state, slot, calls

    @pytest.mark.asyncio
    async def test_a_switch_to_the_crewmate_reads_its_entry(self, tmp_path) -> None:
        from kiro_crew.agent_files import kas_wire_agent_id

        wire = kas_wire_agent_id("vibe")
        assert wire != "vibe", "the case below needs an id the wire renames"
        state, slot, calls = self._switched(tmp_path, wire)

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        assert "Tools for agent `vibe`" in _reply(slot)
        assert "`crewmate_only_tool`" in _reply(slot)

    @pytest.mark.asyncio
    async def test_a_builtin_mode_of_the_same_name_is_not_the_crewmate(self, tmp_path) -> None:
        """The KAS built-in ``vibe`` runs under the crewmate's name but not its
        entry: matched by wire id, as the session's own approvals are."""
        state, slot, calls = self._switched(tmp_path, "vibe")

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "crewmate_only_tool" not in text, text
        assert "Kiro Crew did not register" in text

    @pytest.mark.asyncio
    async def test_an_unmatched_agent_does_not_borrow_the_first_entry(self, tmp_path) -> None:
        state, slot, client, calls = _live(tmp_path)
        client.kas_registered_agents = [{"id": "other", "tools": ["other_tool"]}]
        client.kas_projected_agent = "kirocrew"
        client.kas_active_mode_id = ""

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        assert "other_tool" not in _reply(slot)
        assert "Kiro Crew did not register" in _reply(slot)

    @pytest.mark.asyncio
    async def test_a_narrowed_grant_is_not_shown_as_unconditional(self, tmp_path) -> None:
        """A scoped deny or an ``exclude`` keeps the grant but takes tools out of
        it, so the summary must not read as "every tool on this server"."""
        state, slot, client, calls = _live(tmp_path)
        client.kas_registered_agents = [
            {
                "id": "kirocrew",
                "tools": ["@srv", "@other"],
                "permissions": {
                    "rules": [
                        {"capability": "mcp", "match": ["srv/*"], "effect": "allow"},
                        {"capability": "mcp", "match": ["srv/drop"], "effect": "deny"},
                        {"capability": "web_fetch", "effect": "allow", "exclude": ["*.test"]},
                    ]
                },
            }
        ]
        client.kas_projected_agent = "kirocrew"
        client.kas_active_mode_id = ""

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "`@srv/* (with exceptions)`" in text, text
        assert "`web_fetch (with exceptions)`" in text, text

    @pytest.mark.asyncio
    async def test_a_provider_with_no_batch_says_so(self, tmp_path) -> None:
        state, slot, client, calls = _live(tmp_path)
        client.kas_registered_agents = None

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        assert "no agent batch registered with KAS" in _reply(slot)

    def test_the_direct_client_provider_reports_no_batch(self) -> None:
        """``AcpProvider`` wraps an ``AcpClient``, which holds no batch: that is
        ``None`` (no batch), not ``[]`` (a batch with nothing in it)."""
        provider = AcpProvider.__new__(AcpProvider)
        provider._client = SimpleNamespace()
        assert provider.kas_registered_agents is None

    @pytest.mark.asyncio
    async def test_no_session_says_so(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path, alive=False)

        await _run_chat(state, slot, "/tools")

        _assert_local(state, calls)
        assert "No tool list yet" in _reply(slot)


class TestMcp:
    @pytest.mark.asyncio
    async def test_lists_each_server_with_its_state(self, tmp_path) -> None:
        """RED on main: ``/mcp`` only got the "doesn't work with KAS" notice."""
        state, slot, _client, calls = _live(tmp_path)
        slot.set_mcp_report(
            {
                "configured": ["kirocrew-core", "gh", "jira", "slow"],
                "ready": ["kirocrew-core", "empty"],
                "failed": ["gh"],
                "awaiting_auth": ["jira"],
                "failures": {"gh": f"spawn failed token={_SECRET}"},
                "no_tools": ["empty"],
                "restart_to_load": ["slow"],
            },
            "sid-1",
        )

        await _run_chat(state, slot, "/mcp")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "`kirocrew-core`: ready" in text, text
        assert "`gh`: failed: spawn failed" in text
        assert "`jira`: waiting for sign-in" in text
        assert "`slow`: not reported yet (start a new session to load it)" in text
        assert "`empty`: ready, but it offers no tools" in text
        assert _SECRET not in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("entry", "reads"),
        [
            ({"status": "disabled"}, "switched off"),
            ({"status": "disabled", "failedAuthorization": True}, "waiting for sign-in"),
        ],
        ids=["switched-off", "switched-off-awaiting-sign-in"],
    )
    async def test_a_host_disabled_server_reads_switched_off(self, tmp_path, entry, reads) -> None:
        """A server the host reports ``disabled`` is in no bucket of the report, so
        ``/mcp`` reads its ``states``: switched off, not failed, not unreported. One
        that also waits for a sign-in keeps the sign-in reading."""
        from kiro_crew.acp.mcp_session_report import McpSessionReport
        from kiro_crew.acp.types import JsonRpcMessage

        report = McpSessionReport(folded_on_arrival=True)
        report.begin_session([{"name": "kirocrew-core"}, {"name": "gh"}])
        servers = [
            {"name": "kirocrew-core", "status": "connected"},
            {"name": "gh", **entry},
        ]
        report.fold_frame(
            JsonRpcMessage.from_dict(
                {"method": "_kiro/mcp/status", "params": {"sessionId": "s", "servers": servers}}
            )
        )
        state, slot, _client, calls = _live(tmp_path)
        slot.set_mcp_report(report.payload(), "sid-3")

        await _run_chat(state, slot, "/mcp")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "`kirocrew-core`: ready" in text, text
        assert f"`gh`: {reads}\n" in text + "\n", text

    @pytest.mark.asyncio
    async def test_a_declared_server_with_no_report_is_listed(self, tmp_path) -> None:
        """A server the agent entry declares is listed even before it reports, so
        ``/mcp`` names every server ``/tools`` names."""
        state, slot, client, calls = _live(tmp_path)
        client.kas_registered_agents = [_registered_entry()]
        client.kas_projected_agent = "kirocrew"
        client.kas_active_mode_id = ""
        slot.set_mcp_report({"configured": ["kirocrew-core"], "ready": ["kirocrew-core"]}, "sid-2")

        await _run_chat(state, slot, "/mcp")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "`kirocrew-core`: ready" in text, text
        assert "`gh`: not reported yet" in text, text
        assert "`web`: not reported yet" in text, text
        assert _SECRET not in text

    @pytest.mark.asyncio
    async def test_no_report_says_so(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)

        await _run_chat(state, slot, "/mcp")

        _assert_local(state, calls)
        assert "No MCP report yet" in _reply(slot)


class TestKiroUnchanged:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "command",
        [
            *(pytest.param(c, id=f"KiroUnchanged-{c}") for c in ["/model", "/tools", "/mcp"]),
            *(
                pytest.param(c, id=f"KiroStillNative-{c}")
                for c in ["/context", "/usage", "/help", "/agent list"]
            ),
        ],
    )
    async def test_kiro_still_runs_them_natively(self, tmp_path, command) -> None:
        state, slot, _client, calls = _live(tmp_path, ACP_BACKEND_KIRO)

        await _run_chat(state, slot, command)

        assert [(m["role"], m["content"]) for m in slot.messages] == [("inject", command)]
        calls.assert_called_once_with(command)


class TestContext:
    @pytest.mark.asyncio
    async def test_shows_the_meters_reading(self, tmp_path) -> None:
        """RED on main: ``/context`` only got the "doesn't work with KAS" notice."""
        state, slot, client, calls = _live(tmp_path)
        client.context_usage_pct.return_value = 42.25
        client.context_used_tokens.return_value = 84500
        client.context_window_tokens.return_value = 200000

        await _run_chat(state, slot, "/context")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Context: 42.2% full (84,500 of 200,000 tokens)." in text, text
        assert "doesn't work with KAS" not in text

    @pytest.mark.asyncio
    async def test_a_stopped_session_shows_the_last_reading_as_such(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)
        state.sessions.get_provider = MagicMock(return_value=None)
        state.ensure_context_snapshots_loaded = MagicMock()
        state.context_snapshot_for = MagicMock(
            return_value={"pct": 12, "used_tokens": 24000, "window_tokens": 200000, "model": ""}
        )

        await _run_chat(state, slot, "/context")

        _assert_local(state, calls)
        text = _reply(slot)
        # A stale reading carries no measured token count, only the window.
        assert "Context: 12% full of a 200,000-token window." in text, text
        assert "from before the session stopped" in text

    @pytest.mark.asyncio
    async def test_no_reading_says_so(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)
        state.sessions.get_provider = MagicMock(return_value=None)
        state.ensure_context_snapshots_loaded = MagicMock()
        state.context_snapshot_for = MagicMock(return_value=None)

        await _run_chat(state, slot, "/context")

        _assert_local(state, calls)
        assert "No context reading yet" in _reply(slot)


_READING = {
    "credits_used": 10250.5,
    "credits_plan": 10000,
    "credits_overage": 250.5,
    "percentage": 102.5,
    "plan": "KIRO POWER",
    "resets": "2026-11-01",
}


@pytest.fixture
def usage_cache(_floor_monkeypatch):
    """Set the credit counter's cache, the fingerprint it was published under,
    whether the vault owns usage, and the current sign-in's fingerprint."""
    from kiro_crew.dashboard.handlers import sessions

    def _set(payload: dict, *, published_fp: str = "", vault_owned: bool = False, current_fp=""):
        _floor_monkeypatch.setattr(sessions, "_usage_cache", payload)
        _floor_monkeypatch.setattr(sessions, "_usage_cache_vault_fp", published_fp)
        _floor_monkeypatch.setattr(
            sessions, "_vault_owns_usage", AsyncMock(return_value=vault_owned)
        )
        _floor_monkeypatch.setattr(
            sessions, "_vault_fingerprint", AsyncMock(return_value=current_fp)
        )
        return sessions

    return _set


class TestUsage:
    @pytest.mark.asyncio
    async def test_shows_the_credit_counters_reading(self, tmp_path, usage_cache) -> None:
        """RED on main: ``/usage`` only got the "doesn't work with KAS" notice."""
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(dict(_READING))

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Credits: 10,250.50 of 10,000 used (102.5%) on KIRO POWER." in text, text
        assert "- Overage: 250.50 credits" in text
        assert "- Resets: 2026-11-01" in text

    @pytest.mark.asyncio
    async def test_a_shared_pool_with_no_personal_limit_shows_the_credits_used(
        self, tmp_path, usage_cache
    ) -> None:
        """RED on main: a shared pool's user read "No credit reading yet"."""
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(
            {
                "credits_used": 1234,
                "credits_no_limit": True,
                "resets": "2027-01-01",
                "add_on_credits": {"left": 1100, "total": 1500},
                "credit_pool": {"used": 90000, "total": 100200},
            }
        )

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Credits: 1,234 used, with no personal limit (shared credit pool)." in text, text
        assert "- Resets: 2027-01-01" in text
        assert "- Additional credits: 1,100 left of 1,500" in text, text
        assert "- Organization's shared pool: 90,000 of 100,200 used" in text, text

    @pytest.mark.parametrize(
        ("number", "text"),
        [(0.004, "<0.01"), (0.005, "0.01"), (0.25, "0.25"), (0.0, "0"), (3.0, "3")],
    )
    def test_a_small_positive_figure_never_reads_zero(self, number, text) -> None:
        from kiro_crew.dashboard.kas_local_commands import _amount

        assert _amount(number) == text

    @pytest.mark.asyncio
    async def test_the_current_crew_sign_ins_reading_is_shown(self, tmp_path, usage_cache) -> None:
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(dict(_READING), published_fp="fp-b", vault_owned=True, current_fp="fp-b")

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "Credits: 10,250.50 of 10,000 used" in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_a_reading_from_an_earlier_sign_in_is_not_shown(
        self, tmp_path, usage_cache
    ) -> None:
        """Signed in as B while the cache still holds A's reading: the credit
        counter's GET drops it (``_cached_reading_is_foreign``), and so does
        ``/usage``, rather than writing A's credits into B's transcript."""
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(dict(_READING), published_fp="fp-a", vault_owned=True, current_fp="fp-b")

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "No credit reading yet" in text, text
        assert "10,250" not in text and "KIRO POWER" not in text, text

    @pytest.mark.asyncio
    async def test_a_kiro_cli_reading_is_not_the_crew_sign_ins(self, tmp_path, usage_cache) -> None:
        """A reading with no fingerprint is the kiro-cli path's, never the vault's."""
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(dict(_READING), published_fp="", vault_owned=True, current_fp="")

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "10,250" not in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_a_vault_reading_is_not_shown_when_the_vault_does_not_own_usage(
        self, tmp_path, usage_cache
    ) -> None:
        state, slot, _client, calls = _live(tmp_path)
        usage_cache(dict(_READING), published_fp="fp-a", vault_owned=False)

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "10,250" not in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_never_fetches_or_publishes_a_reading(self, tmp_path, usage_cache) -> None:
        """The command reads the cache only: an empty one is reported, not filled,
        and a dropped reading is not unpublished."""
        state, slot, _client, calls = _live(tmp_path)
        sessions = usage_cache(dict(_READING), published_fp="fp-a", vault_owned=False)

        with (
            patch.object(sessions, "_fetch_usage_bg", side_effect=AssertionError("refreshed")),
            patch.object(sessions, "_publish_usage", side_effect=AssertionError("published")),
            patch(
                "kiro_crew.dashboard.handlers.kiro_usage_api.fetch_usage_limits",
                side_effect=AssertionError("fetched"),
            ),
        ):
            await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "No credit reading yet" in _reply(slot)
        assert sessions._usage_cache == _READING

    @pytest.mark.asyncio
    async def test_a_lapsed_sign_in_says_so(self, tmp_path, usage_cache) -> None:
        state, slot, _client, calls = _live(tmp_path)
        usage_cache({"available": False, "reason": "signin_required"})

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "sign in again" in _reply(slot)

    @pytest.mark.asyncio
    async def test_a_plan_without_a_limit_says_so(self, tmp_path, usage_cache) -> None:
        state, slot, _client, calls = _live(tmp_path)
        usage_cache({"available": False, "reason": "plan_without_limit"})

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "no credit limit for the signed-in account" in _reply(slot), _reply(slot)
        assert "Try `/usage` again" not in _reply(slot)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reason", "ending"),
        [
            ("api_key", "No balance is shown here."),
            ("api_key_no_credits", "Credits aren't available for this key."),
        ],
    )
    async def test_the_key_as_the_sign_in_says_so(
        self, tmp_path, usage_cache, reason, ending
    ) -> None:
        """RED on main: the key's marker read "No credit reading yet. Try again"."""
        state, slot, _client, calls = _live(tmp_path)
        usage_cache({"available": False, "reason": reason})

        await _run_chat(state, slot, "/usage")

        _assert_local(state, calls)
        assert "running on a KIRO_API_KEY" in _reply(slot), _reply(slot)
        assert ending in _reply(slot), _reply(slot)
        assert "Try `/usage` again" not in _reply(slot)


class TestHelp:
    @pytest.mark.asyncio
    async def test_lists_what_the_menu_lists_here(self, tmp_path) -> None:
        """RED on main: ``/help`` only got the "doesn't work with KAS" notice."""
        from kiro_crew.dashboard.chat_utils import SLASH_COMMAND_DESCRIPTIONS
        from kiro_crew.dashboard.kas_local_commands import local_harness_menu

        state, slot, _client, calls = _live(tmp_path)

        await _run_chat(state, slot, "/help")

        _assert_local(state, calls)
        text = _reply(slot)
        for command in local_harness_menu(ACP_BACKEND_KAS):
            assert f"- `{command}`: {SLASH_COMMAND_DESCRIPTIONS[command]}" in text, command
        for refused in ("/experiment", "/changelog", "/logdump"):
            assert f"`{refused}`" not in text, refused


class TestAgent:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("message", ["/agent", "/agent list", "/agent LIST "])
    async def test_shows_the_agent_and_the_ones_to_switch_to(self, tmp_path, message) -> None:
        """RED on main: bare ``/agent`` only got the "doesn't work with KAS" notice."""
        state, slot, _client, calls = _live(tmp_path)
        slot.agent = "reviewer"

        with patch(
            "kiro_crew.agent_switch_command.pickable_agent_names",
            return_value=["kirocrew", "reviewer"],
        ):
            await _run_chat(state, slot, message)

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Agent: `reviewer`" in text, text
        assert "- `kirocrew`\n- `reviewer` (current)" in text, text
        assert "Switch with `/agent <name>`" in text

    @pytest.mark.asyncio
    async def test_no_pick_names_the_default(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)
        slot.agent = ""

        with patch("kiro_crew.agent_switch_command.pickable_agent_names", return_value=[]):
            await _run_chat(state, slot, "/agent")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Agent: the default agent" in text, text
        assert "No other agents are installed" in text


class TestKasVerbs:
    """``/context add|remove|clear``, ``/knowledge`` and ``/code`` go to KAS's own verbs."""

    @staticmethod
    def _verb(client, tmp_path, answer):
        client.cwd = str(tmp_path)
        client.kas_command_call = AsyncMock(return_value=answer)
        return client.kas_command_call

    @pytest.mark.asyncio
    async def test_context_add_sends_the_absolute_path(self, tmp_path) -> None:
        """RED on main: ``/context add`` only got the "doesn't work with KAS" notice."""
        state, slot, client, calls = _live(tmp_path)
        verb = self._verb(client, tmp_path, {"success": True, "message": "Added 'a.md' to context"})

        await _run_chat(state, slot, "/context add --force a.md")

        _assert_local(state, calls)
        verb.assert_awaited_once_with(
            "context",
            {"subcommand": "add", "path": str(tmp_path / "a.md"), "force": True},
        )
        assert "Added 'a.md' to context" in _reply(slot)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["~/.ssh/id_rsa", "src/*.py"])
    async def test_context_add_refuses_a_sensitive_or_wildcard_path(self, tmp_path, path) -> None:
        state, slot, client, calls = _live(tmp_path)
        verb = self._verb(client, tmp_path, {"success": True})

        await _run_chat(state, slot, f"/context add {path}")

        _assert_local(state, calls)
        verb.assert_not_awaited()
        assert f"`{path}`" in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_too_many_paths_change_nothing(self, tmp_path) -> None:
        state, slot, client, _calls = _live(tmp_path)
        verb = self._verb(client, tmp_path, {"success": True})
        names = " ".join(f"f{i}.md" for i in range(61))

        await _run_chat(state, slot, f"/context remove {names}")

        verb.assert_not_awaited()
        assert "at most 60 paths" in _reply(slot), _reply(slot)

    def test_a_windows_path_keeps_its_backslashes(self, _floor_monkeypatch) -> None:
        from kiro_crew.dashboard import kas_local_commands as local

        _floor_monkeypatch.setattr(local, "_WINDOWS", True)
        assert local._split_words(r'add C:\work\a.md "C:\my docs\b.md"') == [
            "add",
            r"C:\work\a.md",
            r"C:\my docs\b.md",
        ]

    @pytest.mark.asyncio
    async def test_a_failed_call_shows_a_fixed_line_and_logs_the_error(
        self, tmp_path, caplog
    ) -> None:
        """RED on main: the raised exception's text was shown in the reply."""
        state, slot, client, calls = _live(tmp_path)
        client.cwd = str(tmp_path)
        client.kas_command_call = AsyncMock(side_effect=RuntimeError("/home/u/secret detail"))

        with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.kas_local_commands"):
            await _run_chat(state, slot, "/context clear")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "/home/u/secret detail" not in text, text
        assert "The engine could not run the command." in text, text
        logged = [r for r in caplog.records if r.exc_info]
        assert logged and "secret detail" in str(logged[0].exc_info[1])

    @pytest.mark.asyncio
    async def test_a_signed_out_engine_shows_the_sign_in_remedy(self, tmp_path) -> None:
        """RED before the fix: the host's sign-in remedy became the fixed line."""
        from kiro_crew.acp.transport_errors import AcpAuthRequired
        from kiro_crew.agent_sdk.host_auth import signed_out_message

        state, slot, client, calls = _live(tmp_path)
        client.cwd = str(tmp_path)
        remedy = signed_out_message(ACP_BACKEND_KAS)
        client.kas_command_call = AsyncMock(
            side_effect=AcpAuthRequired(remedy, backend=ACP_BACKEND_KAS)
        )

        await _run_chat(state, slot, "/context clear")

        _assert_local(state, calls)
        text = _reply(slot)
        assert remedy in text, text
        assert "The engine could not run the command." not in text, text

    @pytest.mark.asyncio
    async def test_an_engine_without_the_verb_says_so(self, tmp_path) -> None:
        state, slot, client, calls = _live(tmp_path)
        self._verb(client, tmp_path, None)

        await _run_chat(state, slot, "/context clear")

        _assert_local(state, calls)
        assert "doesn't work with this KAS version" in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_knowledge_show_lists_the_bases(self, tmp_path) -> None:
        """RED on main: ``/knowledge`` reached the model as plain text."""
        state, slot, client, calls = _live(tmp_path)
        entries = [{"name": "docs", "path": "/w/docs", "item_count": 12}]
        verb = self._verb(client, tmp_path, {"success": True, "entries": entries})

        await _run_chat(state, slot, "/knowledge")

        _assert_local(state, calls)
        verb.assert_awaited_once_with("knowledge", {"subcommand": "show"})
        assert "- `docs`: `/w/docs` (12 items)" in _reply(slot), _reply(slot)

    @pytest.mark.asyncio
    async def test_knowledge_add_takes_flags_or_words(self, tmp_path) -> None:
        state, slot, client, _calls = _live(tmp_path)
        verb = self._verb(client, tmp_path, {"success": True, "message": "Indexing 'docs'"})

        await _run_chat(state, slot, "/knowledge add --name docs --path ./docs")

        verb.assert_awaited_once_with(
            "knowledge",
            {"subcommand": "add", "path": str(tmp_path / "docs"), "name": "docs"},
        )
        assert "Indexing 'docs'" in _reply(slot)

    @pytest.mark.asyncio
    async def test_knowledge_stays_text_on_kiro(self, tmp_path) -> None:
        """kiro-cli's path is unchanged: the word is not a Crew harness command there."""
        state, slot, client, calls = _live(tmp_path, ACP_BACKEND_KIRO)
        client.kas_command_call = AsyncMock()

        await _run_chat(state, slot, "/knowledge show")

        client.kas_command_call.assert_not_awaited()
        calls.assert_called_once()
        assert "/knowledge show" in calls.call_args.args[0]

    @pytest.mark.asyncio
    async def test_code_status_shows_the_servers(self, tmp_path) -> None:
        """RED on main: ``/code`` only got the "doesn't work with KAS" notice."""
        state, slot, client, calls = _live(tmp_path)
        status = {
            "initialized": True,
            "languages": ["python"],
            "lspServers": [{"name": "pyright", "status": "not_installed"}],
        }
        self._verb(client, tmp_path, {"success": True, "status": status})

        await _run_chat(state, slot, "/code")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "Code intelligence: set up" in text, text
        assert "- `pyright`: not installed" in text, text

    @pytest.mark.asyncio
    async def test_plan_gets_the_notice_not_the_model(self, tmp_path) -> None:
        state, slot, _client, calls = _live(tmp_path)

        await _run_chat(state, slot, "/plan write a parser")

        _assert_local(state, calls)
        assert "`/plan` doesn't work with KAS" in _reply(slot), _reply(slot)


class TestHooks:
    @pytest.mark.asyncio
    async def test_lists_names_and_events_never_commands(
        self, tmp_path, _floor_monkeypatch
    ) -> None:
        """RED on main: ``/hooks`` only got the "doesn't work with KAS" notice."""
        from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
        from kiro_crew.hooks import ScriptHook

        hook = ScriptHook(id="h1", name="lint", event="PreToolUse", matcher="fs_write")
        hook.command = f"curl -H 'Authorization: {_SECRET}' https://x"
        _floor_monkeypatch.setattr(
            "kiro_crew.agent_sdk.spec_hooks.turn_spec_hooks",
            AsyncMock(return_value=TurnSpecHooks([hook], None, False, True)),
        )
        state, slot, _client, calls = _live(tmp_path)
        stored = ScriptHook(id="h2", name="notify", event="Stop", enabled=False)
        state._hook_store = MagicMock()
        state._hook_store.list_all.return_value = [stored]

        await _run_chat(state, slot, "/hooks")

        _assert_local(state, calls)
        text = _reply(slot)
        assert "- `notify`: Stop (off)" in text, text
        assert "- `lint`: PreToolUse, for `fs_write`" in text, text
        assert "curl" not in text and _SECRET not in text


class TestKasCommandCall:
    """The session handle sends only KAS's three command verbs, and only when listed."""

    @staticmethod
    def _handle(methods):
        handle = bare_session_handle()
        handle._session_id = "s-1"
        handle._runtime = SimpleNamespace(
            acp_backend=ACP_BACKEND_KAS,
            _agent_capabilities={"_meta": {"kiro": {"extensionMethods": methods}}},
        )
        handle._send_awaited = AsyncMock(return_value=7)
        handle._wait_for_response = AsyncMock(
            return_value=SimpleNamespace(result={"success": True})
        )
        return handle

    @pytest.mark.asyncio
    async def test_sends_a_listed_verb_with_its_own_session(self) -> None:
        handle = self._handle(["_kiro/knowledge"])

        answer = await handle.kas_command_call(
            "knowledge", {"subcommand": "show", "sessionId": "other"}
        )

        assert answer == {"success": True}
        handle._send_awaited.assert_awaited_once_with(
            "_kiro/knowledge", {"subcommand": "show", "sessionId": "s-1"}
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("command", "listed"),
        [("_kiro/session/delete", ["_kiro/session/delete"]), ("knowledge", [])],
    )
    async def test_refuses_an_unknown_or_unlisted_verb(self, command, listed) -> None:
        handle = self._handle(listed)

        assert await handle.kas_command_call(command, {"subcommand": "show"}) is None
        handle._send_awaited.assert_not_awaited()
