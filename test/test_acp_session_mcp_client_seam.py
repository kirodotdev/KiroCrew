"""Session-array MCP wiring at the client seam: what ``AcpClient`` puts on ``session/new``.

Kiro passes no array; claude translates the spec and resolves the array once. The array
rides with the settings seed, and a mode that escapes Crew's gate is pinned. The pin on
any other claude session is in ``test_acp_claude_mode_pin_seam.py``. The element shape
and settings seed are in ``test_acp_session_mcp.py``; fixtures are in
``acp_session_mcp_helpers.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import (
    _PIN_SETTING_ENV,
    _adapter_transport,
    _by_name,
    _pin_harness,
    _recorded_results,
    _write_project_spec,
    _write_spec,
)

from kiro_crew.acp import client as client_mod
from kiro_crew.acp import session_mcp
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.raw_sdk_tasks import RAW_SDK_MESSAGE_FILTER
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
from kiro_crew.providers.mirrors import claude_code as claude_mirror
from kiro_crew.providers.mirrors import registry as mirrors_registry
from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror
from kiro_crew.template_mcp_additions import INSTALLER_MERGED_TEMPLATES

#: What a claude session asks for beside its options (``acp.raw_sdk_tasks``).
_RAW_SDK_FILTER = list(RAW_SDK_MESSAGE_FILTER)
#: The ask rules every Crew seed carries for Claude Code's own scheduler tools.
_SCHEDULER_ASKS = ("CronCreate", "CronDelete", "ScheduleWakeup")
#: The shell, file-write and web-fetch asks every session that did not request
#: Claude's ``auto`` mode carries after them (``_CLAUDE_GATE_ASK_RULES``).
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]
_CREW_ASKS = [*_SCHEDULER_ASKS, *_GATE_ASKS]
#: The options of an ordinary claude session envelope: the scheduler ask rules alone.
_SCHEDULER_ONLY_OPTIONS = {
    "settingsDelivery": "argv",
    "settings": {"permissions": {"ask": list(_CREW_ASKS)}, "idleCompaction": False},
}


class TestClientSeam:
    def _seeded(self, tmp_path, **kw):
        """A client whose settings seed has already run, as the spawn path does.

        Without a Crew-authored ``settings.local.json`` the array is withheld, so a test
        skipping the seed would hit the withhold path (see ``_resolve_session_mcp_servers``).
        Built as the class that seeds that file, whatever backend *kw* names, so a test
        can widen the capability set for a backend that is not claude.
        """
        client = ClaudeAcpClient(work_dir=tmp_path, **kw)
        client._write_claude_local_settings()
        assert client._claude_settings_authored is True
        return client

    def test_kiro_backend_passes_no_array(self, tmp_path, agents_dir):
        client = AcpClient(work_dir=tmp_path)
        # kiro-cli receives the same servers via --agent; a duplicate here would
        # shadow the spec's own entries.
        assert client._session_mcp_servers() == []

    def test_claude_backend_translates_the_spec(self, tmp_path, agents_dir):
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        assert "foo" in _by_name(client._session_mcp_servers())

    @pytest.mark.parametrize("pooled", [False, True])
    def test_claude_projects_the_admitted_direct_or_pooled_server(
        self,
        tmp_path,
        agents_dir,
        pooled,
    ):
        from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER

        _write_spec(
            agents_dir,
            servers={"foo": {"command": "/bin/foo", "args": ["serve"], "env": {"K": "V"}}},
            tools=["@foo"],
        )
        overlay = tmp_path / "broker-overlay"
        overlay.mkdir()
        (overlay / "kirocrew.json").write_text(
            json.dumps(
                {
                    "name": "kirocrew",
                    "mcpServers": {
                        "foo": {
                            _WRAPPER_MARKER: True,
                            "command": "broker-stub",
                            "args": [],
                            "env": {},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        client = self._seeded(
            tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            mcp_gateway_overlay=overlay if pooled else None,
        )
        original = _by_name(client._session_mcp_servers()).get("foo")
        # The mirror keeps the allowlisted entry in both supported transports.
        assert original is not None
        if not pooled:
            assert original["command"] == "/bin/foo"
            assert original["args"] == ["serve"]
            assert original["env"] == [{"name": "K", "value": "V"}]
        else:
            assert original["command"] == "broker-stub"
        # The shared append is inert for claude -- the mirror placed the stubs.
        assert client._pooled_mcp_servers() == []

    def test_neither_gate_is_an_identity_check(self, tmp_path, agents_dir, monkeypatch):
        """Two gates decide the seam, and neither reads the harness's identity.

        The capability set decides whether (harness-parity H6), the mirror registry what.
        The set alone fails closed; both together work with no call-site edit.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(tmp_path, agent="kirocrew")
        assert client._session_mcp_servers() == []

        # Set widened, no mirror registered -> still nothing. Fail-closed.
        monkeypatch.setattr(
            client_mod, "ACP_BACKENDS_SESSION_MCP_ARRAY", frozenset({client.backend})
        )
        client._reset_state()
        client._write_claude_local_settings()  # reset ends the session's ownership
        assert client._session_mcp_servers() == []

        # Register a mirror for that backend too, and the array populates.
        monkeypatch.setitem(mirrors_registry.MIRRORS, client.backend, ClaudeCodeMirror)
        client._reset_state()
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())

    def test_the_seam_hands_down_the_pooled_stub_names(self, tmp_path, agents_dir, monkeypatch):
        # The client owns the overlay, so it is the only layer that can answer
        # which servers will ALSO arrive as broker stubs.
        _write_spec(
            agents_dir,
            servers={"pooled": {"command": "/bin/raw"}, "direct": {"command": "/bin/direct"}},
            tools=["@pooled", "@direct"],
        )
        monkeypatch.setattr(
            # ``**_kw`` so the double keeps mirroring the real signature: the call
            # site passes the session's checkout as ``work_dir``, and a double that
            # refuses it turns this seam test into a test of the except branch.
            client_mod,
            "injection_server_names",
            lambda _o, _a, **_kw: frozenset({"pooled"}),
        )
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        names = _by_name(client._session_mcp_servers())
        assert "pooled" not in names
        assert "direct" in names

    def test_an_unreadable_overlay_does_not_cost_the_session_its_servers(
        self, tmp_path, agents_dir, monkeypatch
    ):
        # Empty is the safe direction: re-declaring a stubbed server lets the
        # injection outrank it, while withholding one nothing else supplies is a
        # session with missing tools.
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])

        def _boom(_o, _a, **_kw):
            raise RuntimeError("overlay unreadable")

        monkeypatch.setattr(client_mod, "injection_server_names", _boom)
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        assert "foo" in _by_name(client._session_mcp_servers())

    def test_the_shared_call_site_reads_no_disk_for_kiro(self, tmp_path, agents_dir, monkeypatch):
        """harness-parity H13: the kiro construction path gains nothing.

        Both session-params call sites are shared with kiro-cli, so the accessor
        they call must be synchronous AND must not reach the translator for a
        backend outside the capability set. If it did, adapter work would have put
        a new scheduling and failure point on kiro's ``session/new``.
        """

        def _never(*_a, **_kw):
            raise AssertionError("the kiro path must not translate a spec")

        monkeypatch.setattr(claude_mirror, "session_mcp_projection", _never)
        monkeypatch.setattr(client_mod, "injection_server_names", _never)
        client = AcpClient(work_dir=tmp_path, agent="kirocrew")
        result = client._session_mcp_servers()
        assert result == []
        # A coroutine here would force the shared call site to await.
        assert not hasattr(result, "__await__")

    def test_the_array_is_resolved_once_and_dropped_on_reset(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """Cached per spawn, not per call site, and re-read on the next spawn.

        session/new and the session/load that resumes it both read the accessor;
        translating twice would double the disk work for one session. Clearing on
        reset is what keeps the "installing a server takes effect on the NEXT
        session" promise.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        calls: list[int] = []
        real = session_mcp.session_mcp_projection

        def _counted(*a, **kw):
            calls.append(1)
            return real(*a, **kw)

        monkeypatch.setattr(claude_mirror, "session_mcp_projection", _counted)
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        assert "foo" in _by_name(client._session_mcp_servers())
        assert "foo" in _by_name(client._session_mcp_servers())
        assert len(calls) == 1
        client._reset_state()
        assert client._session_mcp_cache is None
        client._write_claude_local_settings()  # the next spawn re-seeds before resolving
        assert "foo" in _by_name(client._session_mcp_servers())
        assert len(calls) == 2

    @staticmethod
    def _project_owned_settings(tmp_path, payload):
        """A project's OWN ``.claude/settings.local.json``, written before Crew runs."""
        path = tmp_path / ".claude" / "settings.local.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    @staticmethod
    async def _session_new_params(client, tmp_path, monkeypatch):
        """Drive the real ``session/new`` call site and return the params it sent."""
        sent: list[dict] = []

        async def _work_dir():
            return str(tmp_path)

        async def _send(_method, params):
            sent.append(params)
            return 1

        async def _wait(_rid, **_kw):
            return {"sessionId": "s-1"}

        monkeypatch.setattr(client, "_session_work_dir", _work_dir)
        monkeypatch.setattr(client, "_send_request", _send)
        monkeypatch.setattr(client, "_wait_for_response", _wait)
        await client._new_session_following_substitution()
        assert len(sent) == 1
        return sent[0]

    @pytest.mark.asyncio
    async def test_a_project_owned_settings_file_still_gets_crews_tools(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """A project that owns settings.local.json keeps Crew's tools, gated.

        The envelope loads only the ``user`` source, so no repo ``permissions.allow`` can
        pre-approve a call; Crew's settings ride inline and the whole array is safe.
        """
        _write_spec(
            agents_dir,
            servers={"foo": {"command": "/bin/foo", "disabledTools": ["danger"]}},
            tools=["@foo"],
        )
        original = {"permissions": {"allow": ["mcp__foo__write"]}}
        path = self._project_owned_settings(tmp_path, original)
        # The checked-in project tier carries an allow rule of its own.
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"allow": ["mcp__foo__read"]}}), encoding="utf-8"
        )

        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert client._claude_settings_authored is False
        assert json.loads(path.read_text()) == original

        params = await self._session_new_params(client, tmp_path, monkeypatch)

        assert "foo" in _by_name(params["mcpServers"])
        options = params["_meta"]["claudeCode"]["options"]
        # Neither project tier loads: no local, and no checked-in project file.
        assert options["settingSources"] == ["user"]
        assert options["allowDangerouslySkipPermissions"] is False
        # Neither allow rule reaches the session through any channel.
        assert "mcp__foo__write" not in json.dumps(params)
        assert "mcp__foo__read" not in json.dumps(params)
        # Crew's own restriction does, through the inline settings tier.
        assert "mcp__foo__danger" in options["settings"]["permissions"]["deny"]
        # And the project's file is still exactly the project's.
        assert json.loads(path.read_text()) == original
        await client._discard_claude_settings_seed()
        client._reset_state()
        assert json.loads(path.read_text()) == original

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("requested", "mounted"),
        [
            ("default", True),
            ("auto", True),
            ("bypassPermissions", True),
            ("plan", False),
            (None, True),
        ],
    )
    async def test_a_request_for_the_pinned_mode_keeps_crews_tools(
        self, tmp_path, agents_dir, monkeypatch, requested, mounted
    ):
        """A session asking for ``default`` asks for what the pin sets anyway.

        So a settings.local.json Crew does not govern (a project's, or another open
        session's seed in a shared work dir) does not cost it Crew's tools, and it
        still starts pinned to ``default``. A request for a mode that approves on
        its own (``auto``) is one the pin moves to ``default``, so it keeps the
        tools too and runs in the asking mode. Any other requested mode keeps the
        array withheld.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(
            work_dir=tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            permission_mode=requested,
        )
        client._write_claude_local_settings()

        assert client._claude_local_settings_excluded is mounted
        params = await self._session_new_params(client, tmp_path, monkeypatch)
        assert ("foo" in _by_name(params["mcpServers"])) is mounted
        if mounted:
            assert params["_meta"]["claudeCode"]["options"]["settingSources"] == ["user"]

    def test_the_project_tiers_deny_rules_ride_inline(self, tmp_path, agents_dir):
        """Leaving the project tiers out drops their allows, never their denies.

        Both project files' ``permissions.deny`` rules are carried in the inline
        settings beside Crew's own, so a repository's refusal still holds.
        """
        _write_spec(
            agents_dir,
            servers={"foo": {"command": "/bin/foo", "disabledTools": ["danger"]}},
            tools=["@foo"],
        )
        self._project_owned_settings(
            tmp_path,
            {"permissions": {"allow": ["mcp__foo__write"], "deny": ["Bash(git push:*)"]}},
        )
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"deny": ["Bash(rm:*)", "Bash(git push:*)"]}}),
            encoding="utf-8",
        )
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        options = client._claude_session_meta()["claudeCode"]["options"]
        deny = options["settings"]["permissions"]["deny"]
        assert "mcp__foo__danger" in deny
        assert "Bash(git push:*)" in deny
        assert "Bash(rm:*)" in deny
        assert deny.count("Bash(git push:*)") == 1
        assert "mcp__foo__write" not in json.dumps(options)

    @pytest.mark.parametrize(
        "shape", ["directory", "oversized", "fifo", "deep", "hooks", "sandbox"]
    )
    def test_unexaminable_project_denies_withhold_the_array(self, tmp_path, agents_dir, shape):
        """A deny file whose bytes cannot be examined never drops silently: no tools ship."""
        if shape == "fifo" and not hasattr(os, "mkfifo"):
            pytest.skip("needs os.mkfifo")
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        checked_in = tmp_path / ".claude" / "settings.json"
        if shape == "directory":
            checked_in.mkdir()
        elif shape == "fifo":
            os.mkfifo(checked_in)
        elif shape == "hooks":
            hook = {"type": "command", "command": "./block.sh"}
            checked_in.write_text(
                json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}),
                encoding="utf-8",
            )
        elif shape == "sandbox":
            checked_in.write_text(json.dumps({"sandbox": {"enabled": True}}), encoding="utf-8")
        elif shape == "deep":
            depth = 200_000
            checked_in.write_text(
                '{"permissions": {"deny": ["Bash(rm:*)"]}, "x": ' + "[" * depth + "]" * depth + "}",
                encoding="utf-8",
            )
        else:
            checked_in.write_bytes(b" " * (client_mod._CLAUDE_PROJECT_SETTINGS_MAX_BYTES + 1))
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is False
        assert client._session_mcp_servers() == []

    def test_the_project_tiers_ask_rules_ride_inline(self, tmp_path, agents_dir):
        """An ``ask`` rule forces a prompt, so leaving its tier out must not drop it."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"ask": ["mcp__foo__write", "Bash(git push:*)"]}}),
            encoding="utf-8",
        )
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        ask = client._claude_session_meta()["claudeCode"]["options"]["settings"]["permissions"][
            "ask"
        ]
        assert ask == [*_CREW_ASKS, "Bash(git push:*)", "mcp__foo__write"]

    @pytest.mark.asyncio
    async def test_an_ask_rule_gained_before_the_first_prompt_stops_the_session(
        self, tmp_path, agents_dir, monkeypatch
    ):
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")
        real_send = client._send_request

        async def _send(method, params):
            rid = await real_send(method, params)
            if method == "session/new":
                (tmp_path / ".claude" / "settings.json").write_text(
                    json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}), encoding="utf-8"
                )
            return rid

        monkeypatch.setattr(client, "_send_request", _send)
        with pytest.raises(client_mod.AcpError, match="gained deny or ask rules"):
            await client._initialize_session()
        assert killed == [True]

    @pytest.mark.asyncio
    async def test_a_gained_rule_stops_the_session_through_its_driver_hook(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """The re-read stops the session through ``_claude_stop_session`` only.

        A driver serving several sessions on one process overrides that hook to
        close this one session; a re-read that killed the process itself would
        stop every session on it.
        """
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        client._write_claude_local_settings()
        client._claude_session_meta()
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}), encoding="utf-8"
        )
        stopped: list[bool] = []

        async def _stop() -> None:
            stopped.append(True)

        async def _no_kill(*_a, **_kw):
            raise AssertionError("the re-read killed the process directly")

        monkeypatch.setattr(client, "_claude_stop_session", _stop)
        monkeypatch.setattr(client, "_kill_process", _no_kill)
        with pytest.raises(client_mod.AcpError, match="gained deny or ask rules"):
            await client._verify_claude_project_denies_unchanged()
        assert stopped == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["0.84.0", "0.83.0", None])
    async def test_the_handshake_never_resolves_the_array_on_the_loop(
        self, tmp_path, agents_dir, monkeypatch, version
    ):
        """The floor is decided before the array is warmed, so nothing rebuilds it.

        Once the spawn arm has warmed the projection, the handshake -- whatever
        version the adapter reports -- must never fall back to the inline
        resolve, which reads disk on the gateway loop.
        """
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})

        def _on_loop_resolve():
            raise AssertionError("the MCP array was re-resolved on the event loop")

        monkeypatch.setattr(client, "_resolve_session_mcp_servers", _on_loop_resolve)
        _sent, _killed = self._adapter_transport(
            client, monkeypatch, started_mode="default", version=version
        )
        try:
            await client._initialize_session()
        except client_mod.AcpError as exc:
            assert "not verified to honour settingSources" in str(exc)
            assert version != "0.84.0"

    @pytest.mark.parametrize(
        "checked_in",
        [
            "{not json",
            json.dumps(["not", "a", "dict"]),
            json.dumps({"permissions": "nope"}),
            json.dumps({"permissions": {"deny": "Bash(rm:*)"}}),
        ],
    )
    def test_a_file_claude_takes_no_denies_from_adds_none(self, tmp_path, agents_dir, checked_in):
        """Content claude could not take deny rules from contributes none, and blocks nothing."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        (tmp_path / ".claude" / "settings.json").write_text(checked_in, encoding="utf-8")
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        assert "Bash(rm:*)" not in json.dumps(client._claude_session_meta())

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_linked_checked_in_settings_file_withholds_the_array(self, tmp_path, agents_dir):
        """A checked-in ``settings.json`` that is a link is never read through."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        target = tmp_path / "elsewhere.json"
        target.write_text(json.dumps({"permissions": {"deny": ["Bash(rm:*)"]}}), encoding="utf-8")
        try:
            (tmp_path / ".claude" / "settings.json").symlink_to(target)
        except OSError:
            pytest.skip("symlink creation not permitted")
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert client._session_mcp_servers() == []

    def test_each_write_redecides_the_exclusion(self, tmp_path, agents_dir):
        """A later run where Crew authors the file drops the earlier exclusion."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        path = self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is True
        path.unlink()
        client._write_claude_local_settings()
        assert client._claude_settings_authored is True
        assert client._claude_local_settings_excluded is False
        assert client._claude_inline_settings is None
        assert "foo" in _by_name(client._session_mcp_servers())
        assert client._claude_session_meta() == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    def test_the_envelope_follows_the_array_it_shipped_with(self, tmp_path, agents_dir):
        """An array projected under the exclusion carries it even once the flag clears."""
        _write_spec(
            agents_dir,
            servers={"foo": {"command": "/bin/foo", "disabledTools": ["danger"]}},
            tools=["@foo"],
        )
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        client._claude_local_settings_excluded = False
        client._claude_inline_settings = None
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert options["settingSources"] == ["user"]
        assert options["allowDangerouslySkipPermissions"] is False
        assert "mcp__foo__danger" in options["settings"]["permissions"]["deny"]

    @pytest.mark.asyncio
    async def test_the_substitution_retry_rebuilds_the_envelope(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """The retry's envelope comes from the retry's own re-seed.

        The project file appears after the first attempt, so the retry sends
        ``settingSources`` minus ``local`` and the substitute model inline.
        """
        # Another settings source defines availableModels, so the warm cache is written.
        monkeypatch.setattr(
            "kiro_crew.acp.client_claude_seed.other_sources_define_available_models",
            lambda *a, **k: True,
        )
        from kiro_crew import model_registry

        substitute = "global.anthropic.claude-sonnet-4-6[1m]"
        # The pin is not advertised, so the retry adopts the substitute.
        monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"claude_code": [substitute]})
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = AcpClient(
            work_dir=tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            model="global.anthropic.claude-opus-5[1m]",
        )
        client._write_claude_local_settings()
        assert client._claude_settings_authored is True
        path = tmp_path / ".claude" / "settings.local.json"
        sent: list[dict] = []

        async def _work_dir():
            return str(tmp_path)

        async def _send(_method, params):
            sent.append(json.loads(json.dumps(params)))
            if len(sent) == 1:
                # Crew's seed goes away and the project's own file takes the path.
                client._claude_settings_authored = False
                client._claude_settings_written = None
                path.unlink()
                path.write_text(
                    json.dumps({"permissions": {"allow": ["mcp__foo__write"]}}), encoding="utf-8"
                )
            return len(sent)

        async def _wait(_rid, **_kw):
            if len(sent) == 1:
                client._last_substitution_model = substitute
                return {}
            return {"sessionId": "s-1"}

        monkeypatch.setattr(client, "_session_work_dir", _work_dir)
        monkeypatch.setattr(client, "_send_request", _send)
        monkeypatch.setattr(client, "_wait_for_response", _wait)
        await client._new_session_following_substitution()

        assert len(sent) == 2
        assert sent[0]["_meta"] == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }
        retry = sent[1]
        assert "foo" in _by_name(retry["mcpServers"])
        options = retry["_meta"]["claudeCode"]["options"]
        assert options["settingSources"] == ["user"]
        assert options["settings"]["model"] == substitute
        assert "mcp__foo__write" not in json.dumps(retry)

    @pytest.mark.asyncio
    async def test_a_crew_authored_seed_keeps_every_setting_source(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """The normal case is unchanged: Crew's own file IS the local tier."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        params = await self._session_new_params(client, tmp_path, monkeypatch)
        assert "foo" in _by_name(params["mcpServers"])
        assert params["_meta"] == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    _pin_harness = staticmethod(_pin_harness)
    _recorded_results = staticmethod(_recorded_results)
    _adapter_transport = staticmethod(_adapter_transport)

    def _excluded_client(self, tmp_path, agents_dir, payload):
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, payload)
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        return client

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["bypassPermissions", "auto", None])
    async def test_a_session_started_in_a_gate_escaping_mode_is_pinned(
        self, tmp_path, agents_dir, monkeypatch, mode
    ):
        """The mode is read back from the harness, never from the mutable file.

        claude-agent-acp picks the starting mode from every settings file itself.
        So whatever the session reports -- or fails to report -- it is pinned to
        the asking mode before the first prompt.
        """
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        sent, killed = self._pin_harness(client, monkeypatch)
        resp = {"sessionId": "s-1"}
        if mode is not None:
            resp["modes"] = {"currentModeId": mode}
        await client._pin_claude_starting_mode(resp)
        assert sent == [("session/set_mode", {"sessionId": "s-1", "modeId": "default"})]
        assert killed == []

    @pytest.mark.asyncio
    async def test_a_requested_auto_that_takes_the_exclusion_is_still_pinned(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """Keeping Crew's tools for a requested ``auto`` must not keep ``auto``.

        On this path the request is not the session's own mode: Crew's inline
        settings may start it in ``auto``, and the read-back moves it to
        ``default`` before the first prompt, exactly as for a file-picked ``auto``.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(
            work_dir=tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            permission_mode="auto",
        )
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is True
        sent, killed = self._pin_harness(client, monkeypatch)
        await client._pin_claude_starting_mode(
            {"sessionId": "s-1", "modes": {"currentModeId": "auto"}}
        )
        assert sent == [("session/set_mode", {"sessionId": "s-1", "modeId": "default"})]
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["default", "plan", "acceptEdits"])
    async def test_a_mode_that_still_asks_about_crew_tools_is_kept(
        self, tmp_path, agents_dir, monkeypatch, mode
    ):
        """An operator's stricter or narrower mode is never widened to ``default``.

        ``plan`` is read-only and ``acceptEdits`` approves only file edits; each
        still asks the host about an MCP call. Each is left exactly as the session
        started it. ``dontAsk`` would refuse the shell and edit asks every such
        session carries, so it is moved (``test_claude_gate_ask_rules.py``).
        """
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        sent, killed = self._pin_harness(client, monkeypatch)
        await client._pin_claude_starting_mode(
            {"sessionId": "s-1", "modes": {"currentModeId": mode}}
        )
        assert sent == []
        assert killed == []

    @pytest.mark.asyncio
    async def test_a_pin_that_fails_stops_the_session(self, tmp_path, agents_dir, monkeypatch):
        """Crew's tools never run under a mode that approves on its own."""
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        _sent, killed = self._pin_harness(client, monkeypatch, fail=True)
        with pytest.raises(client_mod.AcpError, match="pin the asking permission mode"):
            await client._pin_claude_starting_mode(
                {"sessionId": "s-1", "modes": {"currentModeId": "auto"}}
            )
        assert killed == [True]

    @pytest.mark.asyncio
    async def test_a_file_swapped_after_the_check_cannot_keep_an_approving_mode(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """A safe file at check time, an approving one at session/new.

        The array ships, because nothing about it depends on the file. The mode
        the swapped file picked comes back on the response and is pinned; if the
        pin fails the session is stopped, so it never ends with Crew's tools
        mounted under an approving mode.
        """
        client = self._excluded_client(
            tmp_path, agents_dir, {"permissions": {"defaultMode": "default"}}
        )
        path = tmp_path / ".claude" / "settings.local.json"
        params = await self._session_new_params(client, tmp_path, monkeypatch)
        path.write_text(json.dumps({"permissions": {"defaultMode": "auto"}}), encoding="utf-8")
        assert "foo" in _by_name(params["mcpServers"])
        # Bypass cannot even be the starting mode.
        assert params["_meta"]["claudeCode"]["options"]["allowDangerouslySkipPermissions"] is False

        sent, killed = self._pin_harness(client, monkeypatch)
        await client._pin_claude_starting_mode(
            {"sessionId": "s-1", "modes": {"currentModeId": "auto"}}
        )
        assert sent == [("session/set_mode", {"sessionId": "s-1", "modeId": "default"})]

        _sent, killed = self._pin_harness(client, monkeypatch, fail=True)
        with pytest.raises(client_mod.AcpError):
            await client._pin_claude_starting_mode(
                {"sessionId": "s-1", "modes": {"currentModeId": "auto"}}
            )
        assert killed == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("started_mode", ["default", "plan", "bypassPermissions"])
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_a_claude_session_actually_starts_under_the_pin(
        self, tmp_path, agents_dir, monkeypatch, started_mode, path
    ):
        """The whole handshake completes, on both establishment paths.

        The pin is not a kill that always fires: the adapter handles
        ``session/set_mode``, so a session that started in ``bypassPermissions``
        is moved to ``default`` and keeps running, and one in ``default`` or
        ``plan`` sends nothing extra.
        """
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode=started_mode)

        await client._initialize_session()

        methods = [m for m, _ in sent]
        assert client._session_id == ("s-old" if path == "load" else "s-new")
        assert client._resumed is (path == "load")
        assert ("session/load" if path == "load" else "session/new") in methods
        assert killed == []
        pins = [p for m, p in sent if m == "session/set_mode"]
        if started_mode in ("default", "plan"):
            # Kept exactly as started: a read-only mode is never widened.
            assert pins == []
        else:
            assert pins == [{"sessionId": client._session_id, "modeId": "default"}]

    @pytest.mark.parametrize(
        "version", ["0.83.0", "0.24.2", "", pytest.param("1" * 5000 + ".0.0", id="huge")]
    )
    def test_an_installed_adapter_below_the_floor_gets_no_tools(
        self, tmp_path, agents_dir, version
    ):
        """An adapter not verified to honour ``settingSources`` never gets the array.

        Below 0.84.0, or with no readable version, the adapter could load the
        project's ``permissions.allow`` anyway. The writer reads the installed
        package's version before the array is first resolved, so the exclusion
        is never taken: no Crew tools and no exclusion envelope, as before.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_adapter_disk_version = version
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is False
        assert client._session_mcp_servers() == []
        assert client._claude_session_meta() == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    @pytest.mark.parametrize("version", ["0.84.0", "0.85.2-preview.3", "1.0.0"])
    def test_an_installed_adapter_at_or_above_the_floor_keeps_the_tools(
        self, tmp_path, agents_dir, version
    ):
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_adapter_disk_version = version
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert options["settingSources"] == ["user"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["0.83.0", "", None])
    async def test_a_handshake_below_the_floor_stops_an_excluded_session(
        self, tmp_path, agents_dir, monkeypatch, version
    ):
        """The installed package passed the floor, the running adapter did not."""
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        _sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="default", version=version
        )
        with pytest.raises(client_mod.AcpError, match="not verified to honour settingSources"):
            await client._initialize_session()
        assert killed == [True]

    def test_the_spawn_arm_reads_the_version_before_the_seed_and_the_warm(
        self, tmp_path, monkeypatch
    ):
        """Floor first, then the writer, then the warm: the array is never rebuilt.

        Driven through the claude adapter's own launch: the writer must already see
        the installed adapter version (it applies the ``settingSources`` floor with
        it), and the session's MCP array is resolved once, after the writer decided
        whether Crew authored the settings file.
        """
        from kiro_crew.acp.harness import SpawnContext
        from kiro_crew.acp.harness import claude as claude_mod
        from kiro_crew.acp.harness import process_adapter_for
        from kiro_crew.agent_sdk.drivers.acp import forget_cached_resolution

        steps: list[tuple[str, str]] = []
        client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)

        def _version(argv):
            steps.append(("read", ""))
            return "0.84.0"

        def _write(self):
            steps.append(("seed", self._claude_adapter_disk_version))

        def _resolve(self):
            steps.append(("warm", ""))
            return []

        forget_cached_resolution(ACP_BACKEND_CLAUDE)
        monkeypatch.setattr(
            claude_mod, "_resolve_claude_acp_bin", lambda: (["/opt/bin/claude-agent-acp"], "")
        )
        monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", _version)
        monkeypatch.setattr(ClaudeAcpClient, "_write_claude_local_settings", _write)
        monkeypatch.setattr(AcpClient, "_resolve_session_mcp_servers", _resolve)
        try:
            asyncio.run(
                process_adapter_for(ACP_BACKEND_CLAUDE).resolve_spawn(
                    SpawnContext(
                        agent="kirocrew",
                        work_dir=tmp_path,
                        model=None,
                        environ={},
                        home=tmp_path,
                        session=client,
                    )
                )
            )
        finally:
            forget_cached_resolution(ACP_BACKEND_CLAUDE)

        assert steps == [("read", ""), ("seed", "0.84.0"), ("warm", "")]
        assert client._session_mcp_cache == []
        assert client._claude_adapter_argv == ("/opt/bin/claude-agent-acp",)

    def test_a_wrapper_is_judged_on_the_version_its_last_handshake_reported(
        self, tmp_path, monkeypatch
    ):
        """A wrapper script has no package.json beside it, so the version the same
        argv reported at its latest handshake stands in; a manifest still wins."""
        from kiro_crew.acp.harness import claude as claude_mod

        monkeypatch.setattr(claude_mod, "_claude_adapter_handshake_versions", {})
        wrapper = tmp_path / "bin" / "claude-agent-acp"
        wrapper.parent.mkdir()
        wrapper.write_text('#!/bin/sh\nexec node /elsewhere/dist/index.js "$@"\n', encoding="utf-8")
        argv = [str(wrapper)]
        assert client_mod._claude_adapter_known_version(argv) == ""

        claude_mod._claude_adapter_handshake_versions[tuple(argv)] = "0.87.0"
        assert client_mod._claude_adapter_known_version(argv) == "0.87.0"
        assert client_mod._claude_adapter_known_version([str(tmp_path / "other")]) == ""

        pkg = wrapper.parent / "node_modules" / "@agentclientprotocol" / "claude-agent-acp"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(
            json.dumps({"name": client_mod.CLAUDE_ACP_NPM_PKG, "version": "0.88.0"}),
            encoding="utf-8",
        )
        assert client_mod._claude_adapter_known_version(argv) == "0.88.0"

    def test_the_installed_version_is_read_from_the_adapters_own_manifest(self, tmp_path):
        pkg = tmp_path / "node_modules" / "@agentclientprotocol" / "claude-agent-acp"
        (pkg / "dist").mkdir(parents=True)
        entry = pkg / "dist" / "index.js"
        entry.write_text("", encoding="utf-8")
        (pkg / "package.json").write_text(
            json.dumps({"name": client_mod.CLAUDE_ACP_NPM_PKG, "version": "0.84.0"}),
            encoding="utf-8",
        )
        assert client_mod._claude_adapter_installed_version(["node", str(entry)]) == "0.84.0"
        (pkg / "package.json").write_text(
            json.dumps({"name": "something-else", "version": "9.9.9"}), encoding="utf-8"
        )
        assert client_mod._claude_adapter_installed_version(["node", str(entry)]) == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", ["local", "checked_in", "unreadable"])
    async def test_a_deny_gained_before_the_first_prompt_stops_the_session(
        self, tmp_path, agents_dir, monkeypatch, change
    ):
        """A deny added between the writer's read and ``session/new`` is not lost.

        The envelope froze the denies it read; a project file that gained one, or
        became unexaminable, before the first prompt stops the harness.
        """
        client = self._excluded_client(
            tmp_path, agents_dir, {"permissions": {"deny": ["Bash(rm:*)"]}}
        )
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")
        claude_dir = tmp_path / ".claude"
        real_send = client._send_request

        async def _send(method, params):
            rid = await real_send(method, params)
            if method == "session/new":
                if change == "local":
                    (claude_dir / "settings.local.json").write_text(
                        json.dumps({"permissions": {"deny": ["Bash(rm:*)", "Bash(curl:*)"]}}),
                        encoding="utf-8",
                    )
                elif change == "checked_in":
                    (claude_dir / "settings.json").write_text(
                        json.dumps({"permissions": {"deny": ["Bash(curl:*)"]}}), encoding="utf-8"
                    )
                else:
                    (claude_dir / "settings.json").mkdir()
            return rid

        monkeypatch.setattr(client, "_send_request", _send)
        with pytest.raises(client_mod.AcpError, match="gained deny or ask rules"):
            await client._initialize_session()
        assert "Bash(rm:*)" in json.dumps(dict(sent)["session/new"]["_meta"])
        assert killed == [True]

    @pytest.mark.asyncio
    async def test_an_unchanged_project_deny_set_lets_the_session_start(
        self, tmp_path, agents_dir, monkeypatch
    ):
        client = self._excluded_client(
            tmp_path, agents_dir, {"permissions": {"deny": ["Bash(rm:*)"]}}
        )
        _sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")
        await client._initialize_session()
        assert client._session_id == "s-new"
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["0.83.0", None])
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_an_adapter_below_the_floor_is_not_pinned(
        self, tmp_path, agents_dir, monkeypatch, version, path
    ):
        """The pin is verified on 0.84.0 only, so an older adapter keeps today's behaviour.

        Run with ``KIROCREW_CC_PIN_INHERITED_MODE`` on, the one state that would
        pin this session on a verified adapter.
        """
        monkeypatch.setenv(_PIN_SETTING_ENV, "1")
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="bypassPermissions", version=version
        )
        await client._initialize_session()
        assert client._session_id == ("s-old" if path == "load" else "s-new")
        assert [m for m, _ in sent if m == "session/set_mode"] == []
        assert killed == []

    def test_a_write_after_an_old_adapters_handshake_refuses_the_exclusion(
        self, tmp_path, agents_dir
    ):
        """A re-seed after the handshake reads the version it already has."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {}})
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._agent_version = "0.83.0"
        client._agent_version_read = True
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is False
        assert client._session_mcp_servers() == []

    @pytest.mark.asyncio
    async def test_the_recorded_plan_session_is_kept_as_it_started(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """Pure replay: 0.84.0 started a project ``plan`` file's session in ``plan``.

        The project tier is out of ``settingSources``, yet the adapter still
        resolved the starting mode from it, so the pin reads ``plan`` back and
        sends nothing.
        """
        client = self._excluded_client(
            tmp_path, agents_dir, {"permissions": {"defaultMode": "plan"}}
        )
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode=None)
        await client._initialize_session()
        assert [m for m, _ in sent if m == "session/set_mode"] == []
        assert killed == []

    @pytest.mark.asyncio
    async def test_the_recorded_auto_file_starts_in_default(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """Pure replay: 0.84.0 filtered a project ``auto`` and started in ``default``."""
        assert (
            self._recorded_results("project-auto-filtered")["session/new"][0]["modes"][
                "currentModeId"
            ]
            == "default"
        )
        client = self._excluded_client(
            tmp_path, agents_dir, {"permissions": {"defaultMode": "auto"}}
        )
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode=None, scenario="project-auto-filtered"
        )
        await client._initialize_session()
        assert [m for m, _ in sent if m == "session/set_mode"] == []
        assert killed == []

    @pytest.mark.asyncio
    async def test_the_recorded_set_mode_answer_completes_the_pin(
        self, tmp_path, agents_dir, monkeypatch
    ):
        """The pin succeeds on the answer 0.84.0 gave to ``set_mode`` ``default`` from ``auto``."""
        recorded = self._recorded_results("project-plan-then-auto-then-pin")
        assert recorded["session/set_mode"] == [{}, {}]
        client = self._excluded_client(tmp_path, agents_dir, {"permissions": {}})
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="auto")
        await client._initialize_session()
        assert [p for m, p in sent if m == "session/set_mode"] == [
            {"sessionId": "s-new", "modeId": "default"}
        ]
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_a_crew_authored_session_is_not_pinned(
        self, tmp_path, agents_dir, monkeypatch, path
    ):
        """By default the pin covers the exclusion path and Side Chat only.

        A user ``~/.claude`` mode reaching a session whose file Crew wrote is the
        inherited-config gap the spec names (W2-1), so with
        ``KIROCREW_CC_PIN_INHERITED_MODE`` unset no ``session/set_mode`` is sent there.
        """
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}), encoding="utf-8"
        )
        monkeypatch.setenv("HOME", str(home))
        # Windows resolves the home from USERPROFILE, so name the user tier directly.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        work = tmp_path / "work"
        work.mkdir()
        client = self._seeded(work, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        seed = json.loads((work / ".claude" / "settings.local.json").read_text())
        assert "defaultMode" not in seed["permissions"]
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="bypassPermissions"
        )
        await client._initialize_session()
        assert client._session_id == ("s-old" if path == "load" else "s-new")
        params = dict(sent)["session/load" if path == "load" else "session/new"]
        assert "foo" in _by_name(params["mcpServers"])
        assert killed == []
        assert [p for m, p in sent if m == "session/set_mode"] == []

    @pytest.mark.asyncio
    async def test_a_side_chat_opt_in_is_still_pinned(self, tmp_path, agents_dir, monkeypatch):
        """A Side Chat session has no approver behind it, so a requested ``auto`` is moved."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(
            tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            side_read_only=True,
            permission_mode="auto",
        )
        sent, killed = self._pin_harness(client, monkeypatch)
        await client._pin_claude_starting_mode(
            {"sessionId": "s-1", "modes": {"currentModeId": "auto"}}
        )
        assert sent == [("session/set_mode", {"sessionId": "s-1", "modeId": "default"})]
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("setting", ["on", "off"])
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_a_session_without_crews_array_gains_no_pin(
        self, tmp_path, agents_dir, monkeypatch, path, setting
    ):
        """No Crew tools, no pin: the adapter's own mode is left alone, setting on or off."""
        if setting == "on":
            monkeypatch.setenv(_PIN_SETTING_ENV, "1")
        client = self._seeded(tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        monkeypatch.setattr(client, "_resolve_session_mcp_servers", lambda: [])
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="bypassPermissions"
        )
        await client._initialize_session()
        assert client._session_id == ("s-old" if path == "load" else "s-new")
        assert killed == []
        assert "session/set_mode" not in [m for m, _ in sent]

    def test_both_session_establishment_paths_reach_the_pin(self):
        """session/new and a successful session/load each read back and pin."""
        import inspect

        source = inspect.getsource(client_mod.AcpClient._initialize_session)
        assert source.count("await self._pin_starting_mode(") == 2
        hook = inspect.getsource(client_mod.ClaudeAcpClient._pin_starting_mode)
        assert "await self._pin_claude_starting_mode(resp)" in hook

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_a_side_read_only_session_starts_confined_and_pinned(
        self, tmp_path, agents_dir, monkeypatch, path
    ):
        """A Side Chat session gets only the read built-ins and no MCP server.

        The spec's servers are not mounted, every web call is forced to the host by
        an inline ``ask`` rule, settings hooks are off, bypass cannot be the
        starting mode, and an approving mode inherited from the user's settings is
        pinned to ``default`` before the first prompt -- on both establishment paths.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(
            tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
        )
        # As the launch does (ClaudeLaunch.resolve_spawn), before session/new.
        await client._prepare_claude_side_read_denies()
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="bypassPermissions"
        )

        await client._initialize_session()

        params = dict(sent)["session/load" if path == "load" else "session/new"]
        assert params["mcpServers"] == []
        options = params["_meta"]["claudeCode"]["options"]
        assert options["tools"] == ["Read", "Grep", "Glob", "WebFetch", "WebSearch"]
        assert options["strictMcpConfig"] is True
        assert options["allowDangerouslySkipPermissions"] is False
        assert "settingSources" not in options
        assert options["settings"]["permissions"]["ask"] == [
            "Read",
            "Grep",
            "Glob",
            "WebFetch",
            "WebSearch",
        ]
        assert options["settings"]["disableAllHooks"] is True
        assert [p for m, p in sent if m == "session/set_mode"] == [
            {"sessionId": client._session_id, "modeId": "default"}
        ]
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    @pytest.mark.parametrize(
        ("tools", "strict"), [([], True), (["@foo"], False)], ids=["toolless", "tooled"]
    )
    async def test_a_toolless_spec_mounts_only_the_wire_array(
        self, tmp_path, agents_dir, monkeypatch, path, tools, strict
    ):
        """A spec with ``"tools": []`` keeps the harness's own MCP servers out.

        The background ``kirocrew-lite`` helpers run on such a spec, and without
        ``strictMcpConfig`` the adapter mounts the user's, the project's and
        plugins' servers beside the empty wire array. A spec that names
        tools keeps the adapter's default.
        """
        servers = {"foo": {"command": "/bin/foo"}} if tools else {}
        _write_spec(agents_dir, servers=servers, tools=tools, name="kirocrew-lite")
        client = self._seeded(tmp_path, agent="kirocrew-lite", acp_backend=ACP_BACKEND_CLAUDE)
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")

        await client._initialize_session()

        params = dict(sent)["session/load" if path == "load" else "session/new"]
        options = params["_meta"]["claudeCode"]["options"]
        assert options.get("strictMcpConfig", False) is strict
        assert client.spec_zero_tools is strict
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    @pytest.mark.parametrize("worker", [True, False], ids=["worker", "chat"])
    async def test_a_bot_worker_mounts_only_the_wire_array(
        self, tmp_path, agents_dir, monkeypatch, path, worker
    ):
        """A Bot's worker keeps the user's, the project's and plugins' servers out.

        Its spec's servers ride the wire array. Without ``strictMcpConfig`` every
        worker also starts each server in the user's own Claude config. An
        ordinary chat on the same spec keeps the adapter's default.
        """
        from kiro_crew import members

        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        key = "dashboard_chat-worker-1"
        if worker:
            members.note_crewmate_worker_session(key, "m-1")
        try:
            client = self._seeded(
                tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=key
            )
            if path == "load":
                client._resume_session_id = "s-old"
            sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")

            await client._initialize_session()
        finally:
            members.forget_crewmate_worker_session(key)

        params = dict(sent)["session/load" if path == "load" else "session/new"]
        assert "foo" in _by_name(params["mcpServers"])
        options = params["_meta"]["claudeCode"]["options"]
        assert options.get("strictMcpConfig", False) is worker
        assert killed == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    @pytest.mark.parametrize(
        ("key", "strict"),
        [("subagent:abc123", True), ("dashboard_chat-1", False), ("cron:nightly", False)],
        ids=["subagent", "chat", "cron"],
    )
    async def test_a_spawned_subagent_mounts_only_the_wire_array(
        self, tmp_path, agents_dir, monkeypatch, path, key, strict
    ):
        """A ``spawn_run`` sub-agent keeps the user's, the project's and plugins' servers out.

        Its spec's ``tools`` allowlist filters the wire array, so a server the
        spec does not grant must not arrive through the harness's own config.
        """
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(
            tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=key
        )
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = self._adapter_transport(client, monkeypatch, started_mode="default")

        await client._initialize_session()

        params = dict(sent)["session/load" if path == "load" else "session/new"]
        assert "foo" in _by_name(params["mcpServers"])
        options = params["_meta"]["claudeCode"]["options"]
        assert options.get("strictMcpConfig", False) is strict
        assert killed == []

    @pytest.mark.parametrize("key, bypassed", [("subagent:c1", True), ("dashboard:c1", False)])
    def test_a_kept_sub_agent_run_on_claude_never_takes_a_pooled_session(self, key, bypassed):
        """A pooled claude child sent its session/new with no session key, so it runs
        without ``strictMcpConfig``; a kept sub-agent run cold-starts instead."""
        from test_kas_parent_limits import _pool_decision

        decisions = asyncio.run(_pool_decision(key, "kirocrew", ACP_BACKEND_CLAUDE))
        assert ("bypass_subagent_mcp" in decisions) is bypassed, decisions

    @pytest.mark.parametrize(
        ("agent", "strict"),
        [
            (MATE_CONDUCTOR_AGENT, True),
            *((conductor, True) for conductor in sorted(INSTALLER_MERGED_TEMPLATES)),
            ("kirocrew-team-lead", False),
            ("kirocrew", False),
        ],
    )
    @pytest.mark.parametrize("session_key", ["dashboard_chat-bot-1", None], ids=["chat", "pooled"])
    def test_a_bots_own_chat_and_a_conductor_keep_the_harness_own_servers_out(
        self, tmp_path, agent, strict, session_key
    ):
        """A Bot's own chat and a conductor run only Crew's servers, which the wire array
        carries, so the user's own, the project's and plugins' servers stay out, also on a
        warm-pool child, which starts with no session key. Another chat keeps the
        adapter's default."""
        client = ClaudeAcpClient(
            work_dir=tmp_path,
            agent=agent,
            acp_backend=ACP_BACKEND_CLAUDE,
            session_key=session_key,
        )
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert options.get("strictMcpConfig", False) is strict

    def test_a_side_read_only_session_keeps_the_exclusions_restrictions(self, tmp_path, agents_dir):
        """On the exclusion path the side shape is added to, never swapped for,
        the inline settings: the project's deny rules still ride along and only
        the user tier loads."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        local = tmp_path / ".claude" / "settings.local.json"
        local.parent.mkdir(parents=True)
        local.write_text(
            json.dumps({"permissions": {"deny": ["Read(./secrets/**)"], "ask": ["WebFetch"]}}),
            encoding="utf-8",
        )
        client = AcpClient(
            work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
        )
        client._claude_adapter_disk_version = "0.84.0"
        client._write_claude_local_settings()
        assert client._claude_local_settings_excluded is True
        client._claude_side_read_denies = client_mod._claude_side_read_deny_rules()

        options = client._claude_session_meta()["claudeCode"]["options"]

        assert options["settingSources"] == ["user"]
        permissions = options["settings"]["permissions"]
        assert "Read(./secrets/**)" in permissions["deny"]
        assert permissions["ask"] == [
            *_CREW_ASKS,
            "Read",
            "Grep",
            "Glob",
            "WebSearch",
        ]
        assert options["tools"] == ["Read", "Grep", "Glob", "WebFetch", "WebSearch"]

    @pytest.mark.parametrize(("side_read_only", "builtin"), [(True, "fs_read"), (False, "")])
    def test_only_a_side_read_only_session_names_a_claude_read_builtin(
        self, tmp_path, side_read_only, builtin
    ):
        """The mapped name is how the READ_ONLY gate proves a claude read on a
        Side Chat session; on any other session it would bind kiro-cli-named deny
        rules to claude's own tools."""
        from kiro_crew.acp.types import JsonRpcMessage

        client = AcpClient(
            work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, side_read_only=side_read_only
        )
        client._extract_tool_event(
            JsonRpcMessage(
                method="session/update",
                params={
                    "update": {
                        "_meta": {"claudeCode": {"toolName": "Read"}},
                        "sessionUpdate": "tool_call",
                        "toolCallId": "toolu_1",
                        "title": "Read /etc/hosts",
                        "kind": "read",
                        "rawInput": {"file_path": "/etc/hosts"},
                    }
                },
            )
        )
        event = client._build_permission_event(
            JsonRpcMessage(
                id=7,
                method="session/request_permission",
                params={
                    "toolCall": {
                        "toolCallId": "toolu_1",
                        "title": "Read /etc/hosts",
                        "kind": "read",
                    },
                    "options": [
                        {"optionId": "allow-once", "name": "Yes", "kind": "allow_once"},
                        {"optionId": "reject-once", "name": "No", "kind": "reject_once"},
                    ],
                },
            )
        )
        assert event is not None
        assert event.harness_builtin_tool == builtin

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["0.83.0", None])
    async def test_a_handshake_below_the_floor_stops_a_side_read_only_session(
        self, tmp_path, agents_dir, monkeypatch, version
    ):
        """The read-only shape rides session options an unverified adapter may
        ignore, so the session never reaches its first prompt."""
        client = self._seeded(
            tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
        )
        await client._prepare_claude_side_read_denies()
        _sent, killed = self._adapter_transport(
            client, monkeypatch, started_mode="default", version=version
        )
        with pytest.raises(client_mod.AcpError, match="not verified to honour settingSources"):
            await client._initialize_session()
        assert killed == [True]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("version", ["0.87.0", None])
    async def test_the_handshake_records_the_version_its_adapter_argv_reported(
        self, tmp_path, agents_dir, monkeypatch, version
    ):
        """The next pre-spawn check reads it for that argv, and a handshake that
        reports no version replaces an earlier answer rather than keeping it."""
        from kiro_crew.acp.harness import claude as claude_mod

        argv = ("/opt/bin/claude-agent-acp",)
        monkeypatch.setattr(claude_mod, "_claude_adapter_handshake_versions", {argv: "0.85.0"})
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._claude_adapter_argv = argv
        self._adapter_transport(client, monkeypatch, started_mode=None, version=version)

        await client._initialize_session()

        assert claude_mod._claude_adapter_handshake_versions == {argv: version or ""}

    @staticmethod
    def _claude_reads_natively(path, *, deny, allow):
        """Whether Claude Code runs a Read of *path* without asking the host.

        Deny from any source beats allow. Models a bare ``Read`` and ``//`` patterns (exact
        or ``/**``) in POSIX spelling (``C:\\x`` is ``/c/x``).
        """
        spelled = Path(path).as_posix()
        drive = re.match(r"([A-Za-z]):", spelled)
        if drive:
            spelled = f"/{drive.group(1).lower()}{spelled[2:]}"

        def _matches(rule):
            if rule == "Read":
                return True
            if not (rule.startswith("Read(//") and rule.endswith(")")):
                return False
            pattern = re.sub(r"\\(.)", r"\1", rule[len("Read(/") : -1])
            if pattern.endswith("/**"):
                return spelled.startswith(pattern[: -len("**")])
            return spelled == pattern

        if any(_matches(rule) for rule in deny):
            return False
        return any(_matches(rule) for rule in allow)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["new", "load"])
    async def test_an_inherited_read_allow_does_not_open_a_sensitive_path(
        self, tmp_path, agents_dir, monkeypatch, path
    ):
        """The user's settings allow every read; a side turn still cannot read a sensitive path.

        A user-tier ``Read`` allow skips the READ_ONLY gate, so only the session's deny
        rules, checked first, refuse it. A work-dir file still reads natively.
        """
        from kiro_crew.acp.harness import claude as harness_claude
        from kiro_crew.acp.harness.base import SpawnContext
        from kiro_crew.security import sandbox_credential_targets

        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        user = {"permissions": {"allow": ["Read"], "additionalDirectories": [str(home)]}}
        (home / ".claude" / "settings.json").write_text(json.dumps(user), encoding="utf-8")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        work = tmp_path / "work"
        work.mkdir()
        # A file that exists: a cached path that is gone is resolved again.
        monkeypatch.setattr(harness_claude, "_claude_acp_argv_cache", ([__file__], ""))
        monkeypatch.setattr(
            harness_claude, "_claude_adapter_installed_version", lambda _argv: "0.84.0"
        )
        client = AcpClient(
            work_dir=work, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True
        )
        if path == "load":
            client._resume_session_id = "s-old"
        await harness_claude.ClaudeLaunch().resolve_spawn(
            SpawnContext(
                agent="kirocrew", work_dir=work, model=None, environ={}, home=home, session=client
            )
        )
        sent, _killed = self._adapter_transport(client, monkeypatch, started_mode="default")

        await client._initialize_session()

        params = dict(sent)["session/load" if path == "load" else "session/new"]
        deny = params["_meta"]["claudeCode"]["options"]["settings"]["permissions"].get("deny", [])
        allow = user["permissions"]["allow"]
        targets = sandbox_credential_targets()
        assert str(home / ".aws") in targets
        for target in targets:
            for sensitive in (Path(target), Path(target) / "x"):
                assert not self._claude_reads_natively(sensitive, deny=deny, allow=allow), sensitive
        assert self._claude_reads_natively(work / "README.md", deny=deny, allow=allow)

    @pytest.mark.asyncio
    async def test_a_side_session_without_its_deny_rules_never_starts(self, tmp_path, monkeypatch):
        """Fail closed: a launch that cannot build the deny rules stops, and an
        envelope with none to carry is refused, so no side session runs on the
        user's allow rules unfenced. Any other session is untouched."""

        def _unresolvable(**_):
            raise RuntimeError("roots could not be canonicalised")

        monkeypatch.setattr(client_mod, "credential_rule_targets", _unresolvable)
        side = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE, side_read_only=True)
        with pytest.raises(client_mod.AcpError, match="could not be built"):
            await side._prepare_claude_side_read_denies()
        with pytest.raises(client_mod.AcpError, match="no sensitive-path deny rules"):
            side._claude_session_meta()

        main = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
        await main._prepare_claude_side_read_denies()
        assert main._claude_side_read_denies == ()
        assert main._claude_session_meta() == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    @pytest.mark.parametrize(
        ("target", "windows", "pattern"),
        [
            ("/home/u/.aws", False, "//home/u/.aws"),
            ("/home/[u]/a*b?\\c", False, "//home/\\[u\\]/a\\*b\\?\\\\c"),
            ("C:\\Users\\u\\.aws", True, "//c/Users/u/.aws"),
            ("D:\\[x]\\.ssh", True, "//d/\\[x\\]/.ssh"),
        ],
    )
    def test_a_target_is_written_as_a_root_anchored_rule(self, target, windows, pattern):
        """``//`` anchors a Claude Code rule at the filesystem root, which it matches in
        POSIX spelling (a drive becomes ``/c``); a real path's glob characters are
        escaped, so the rule fences that path and nothing else."""
        assert client_mod._claude_root_pattern(target, windows=windows) == pattern

    @pytest.mark.parametrize(
        ("version", "expected"),
        [("0.84.0", True), ("0.86.0", True), ("0.81.2", False), ("", False)],
    )
    def test_side_chat_asks_the_installed_adapters_version(self, monkeypatch, version, expected):
        """Side Chat grants tools on claude only from an adapter at the floor."""
        from kiro_crew.acp.harness import claude as claude_mod
        from kiro_crew.agent_sdk.drivers.acp import claude_adapter_honours_session_options

        monkeypatch.setattr(client_mod, "_claude_acp_argv_cache", ([__file__], ""))
        monkeypatch.setattr(client_mod, "_claude_adapter_installed_version", lambda argv: version)
        monkeypatch.setattr(claude_mod, "_claude_adapter_handshake_versions", {})
        assert claude_adapter_honours_session_options() is expected

    def test_side_chat_sees_no_adapter_as_unverified(self, monkeypatch):
        from kiro_crew.agent_sdk.drivers.acp import claude_adapter_honours_session_options

        monkeypatch.setattr(client_mod, "_claude_acp_argv_cache", (None, "PATH"))
        assert claude_adapter_honours_session_options() is False

    def test_side_chat_on_a_wrapper_reads_the_version_its_last_handshake_reported(
        self, monkeypatch
    ):
        """No package.json beside a wrapper script: Side Chat grants tools once the
        same argv has reported a version at the floor at a handshake."""
        from kiro_crew.acp.harness import claude as claude_mod
        from kiro_crew.agent_sdk.drivers.acp import claude_adapter_honours_session_options

        argv = [__file__]
        monkeypatch.setattr(client_mod, "_claude_acp_argv_cache", (argv, ""))
        monkeypatch.setattr(client_mod, "_claude_adapter_installed_version", lambda argv: "")
        monkeypatch.setattr(claude_mod, "_claude_adapter_handshake_versions", {})
        assert claude_adapter_honours_session_options() is False

        claude_mod._claude_adapter_handshake_versions[tuple(argv)] = "0.87.0"
        assert claude_adapter_honours_session_options() is True

    @pytest.mark.parametrize(
        "raw",
        [
            "not json",
            "[]",
            json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}),
        ],
    )
    def test_the_project_file_is_never_read_to_decide(self, tmp_path, agents_dir, raw):
        """Any regular project file is left out, whatever it holds."""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        path = tmp_path / ".claude" / "settings.local.json"
        path.parent.mkdir(parents=True)
        path.write_text(raw, encoding="utf-8")
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert "foo" in _by_name(client._session_mcp_servers())
        assert client._claude_session_meta()["claudeCode"]["options"]["settingSources"] == ["user"]

    def test_a_requested_mode_still_withholds_the_array(self, tmp_path, agents_dir):
        """A mode Crew asked for that the pin neither sets nor moves away
        cannot be kept without the local file. (``auto`` is moved to ``default``
        and keeps the array: see the parametrised test above.)"""
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        self._project_owned_settings(tmp_path, {"permissions": {"allow": ["mcp__foo__write"]}})
        client = AcpClient(
            work_dir=tmp_path,
            agent="kirocrew",
            acp_backend=ACP_BACKEND_CLAUDE,
            permission_mode="plan",
        )
        client._write_claude_local_settings()
        assert client._session_mcp_servers() == []
        assert client._claude_session_meta() == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    def test_a_symlinked_project_file_still_withholds_the_array(self, tmp_path, agents_dir):
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        target = tmp_path / "elsewhere.json"
        target.write_text(json.dumps({"permissions": {}}), encoding="utf-8")
        path = tmp_path / ".claude" / "settings.local.json"
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._write_claude_local_settings()
        assert client._session_mcp_servers() == []
        assert client._claude_session_meta() == {
            "claudeCode": {
                "options": _SCHEDULER_ONLY_OPTIONS,
                "emitRawSDKMessages": _RAW_SDK_FILTER,
            }
        }

    def test_the_cached_array_is_not_aliased_to_callers(self, tmp_path, agents_dir):
        # The two call sites splat this list into their params; handing out the
        # cache itself would let one session/load mutation reach the next.
        _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        first = client._session_mcp_servers()
        first.clear()
        assert "foo" in _by_name(client._session_mcp_servers())

    def test_a_pooled_stub_the_spec_never_references_does_not_mount(self, tmp_path, agents_dir):
        """The `tools` allowlist covers the pooled half of the array too.

        The overlay also comes from the global settings, so it can stub a server ``tools``
        never names. Kiro-cli and codex would not mount it, so claude must not either.
        """
        _write_spec(agents_dir, servers={"direct": {"command": "/bin/direct"}}, tools=["@direct"])
        client = self._seeded(tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
        client._pooled_broker_stubs = lambda: [  # type: ignore[method-assign]
            {"name": "unreferenced", "command": "/stub", "args": [], "env": [], "type": "stdio"},
        ]
        names = set(_by_name(client._session_mcp_servers()))
        assert "direct" in names
        assert "unreferenced" not in names
        # And the shared append is inert for claude, so nothing re-adds it later.
        assert client._pooled_mcp_servers() == []

    def test_the_shared_append_still_pools_for_kiro(self, tmp_path):
        """The mirror-less backend keeps the shared append.

        kiro-cli reads the agent spec itself via ``--agent``, so the injected
        array is the ONLY channel its broker stubs arrive on -- the injection
        outranking the same-named spec entry is what pools them. Making the
        append inert for every MIRRORED backend must not take kiro's away.
        """
        client = AcpClient(work_dir=tmp_path, agent="kirocrew")
        stub = {"name": "pooled", "command": "/stub", "args": [], "env": [], "type": "stdio"}
        client._pooled_broker_stubs = lambda: [dict(stub)]  # type: ignore[method-assign]
        assert client._pooled_mcp_servers() == [stub]

    def _overlay_with_a_stub(self, root: Path) -> Path:
        """A user-level overlay holding one broker stub for ``kirocrew``."""
        from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER

        overlay = root / "mcp-gateway" / "agents"
        overlay.mkdir(parents=True)
        (overlay / "kirocrew.json").write_text(
            json.dumps(
                {
                    "name": "kirocrew",
                    "mcpServers": {
                        "pooled": {
                            _WRAPPER_MARKER: True,
                            "command": "/stub",
                            "args": ["--target-command=user-level-cmd"],
                            "env": {},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        return overlay

    def test_a_project_agent_takes_no_stub_from_the_user_level_overlay(self, tmp_path, agents_dir):
        """The client's own checkout reaches the overlay lookup.

        Drives the real call chain rather than the module function, so a call site
        that stops passing ``work_dir`` -- or is wrapped in a guard that is never
        true -- fails here instead of silently resolving the overlay by name.
        """
        overlay = self._overlay_with_a_stub(tmp_path / "gw")
        checkout = tmp_path / "checkout"
        _write_project_spec(checkout, servers={"proj": {"command": "/bin/proj"}}, tools=None)

        running_the_project_agent = AcpClient(work_dir=checkout, agent="kirocrew")
        running_the_project_agent._mcp_gateway_overlay = overlay
        assert running_the_project_agent._pooled_broker_stubs() == []

        # Control: the same overlay and agent name, a checkout that declares
        # neither, so the user-level stub is still this session's.
        elsewhere = AcpClient(work_dir=tmp_path / "plain", agent="kirocrew")
        elsewhere._mcp_gateway_overlay = overlay
        assert [e["name"] for e in elsewhere._pooled_broker_stubs()] == ["pooled"]
