"""Main's own tests for ``test_messaging_dispatch.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.messaging import dispatch as D
from kiro_crew.messaging.dispatch import ChannelTurn
from kiro_crew.session_allocation import SessionClosingError

#: These tests start background helper turns, which are skipped while the host's
#: memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class _Sessions:
    """Minimal stand-in that counts the calls this contract is about."""

    def __init__(self, raise_on_acquire: bool = False, closing: bool = False):
        self.released = 0
        self.successes = 0
        self.failures = 0
        self.resets = 0
        self._raise_on_acquire = raise_on_acquire
        #: Mirrors SessionManager._closing. When set, begin_turn refuses the
        #: dispatch exactly as the real gate does once close_all has run.
        self.closing = closing
        self.begin_turns = 0
        #: ``(key, agent)`` of every acquire, and the agent an existing session is
        #: bound to (``None`` = the session is new and takes the agent asked for).
        self.acquired: list[tuple[str, Any]] = []
        self.acquire_extra: list[dict[str, Any]] = []
        self.bound_agent: str | None = None
        #: The ACP backend the returned provider reports, read the way the real
        #: pipeline reads it (``provider.client.backend``).
        self.backend: str | None = ACP_BACKEND_KIRO

    async def get_or_create(self, key, agent=None, channel_id=None, **extra):
        if self._raise_on_acquire:
            raise RuntimeError("cold start failed")
        self.acquired.append((key, agent))
        self.acquire_extra.append(dict(extra))
        if self.bound_agent is None:
            self.bound_agent = agent
        return SimpleNamespace(client=SimpleNamespace(backend=self.backend)), False, False

    def get_agent(self, key):
        return self.bound_agent or ""

    def begin_turn(self, key):
        """The real manager's synchronous pre-dispatch closing gate."""
        self.begin_turns += 1
        if self.closing:
            raise SessionClosingError("SessionManager is closing")

    async def set_channel(self, key, channel_id):
        pass

    def record_success(self, key):
        self.successes += 1

    async def reset(self, key):
        self.resets += 1

    async def record_failure(self, key):
        self.failures += 1

    def release(self, key):
        self.released += 1

    def get_provider(self, key):
        return object()


class _Renderer:
    """Renderer whose ``close`` can fail the way a real one can mid-flush."""

    def __init__(self, close_raises: bool = False):
        self.close_raises = close_raises
        self.closed = 0
        self.notes: list[str] = []

    async def on_turn_start(self):
        pass

    async def on_text_chunk(self, text):
        self.notes.append(text)

    async def on_done(self):
        pass

    async def close(self):
        self.closed += 1
        if self.close_raises:
            raise RuntimeError("renderer finalization failed")


class _CtxBuilder:
    def build_message(self, text, is_new, session_key, **kw):
        return text, None


class _Driver:
    last_stop_reason = ""
    completion_observed = True

    def __init__(self, *a, **kw):
        # Mirrors the real TurnDriver: the shutdown gate is supplied at
        # construction and invoked by run(), immediately before the provider
        # stream would open. A stand-in that swallowed it would let these tests
        # pass while the gate was wired nowhere.
        self._closing_gate = kw.get("closing_gate")

    async def run(self, message):
        if self._closing_gate is not None:
            self._closing_gate()
        return "the reply"


def _turn(renderer: Any) -> ChannelTurn:
    return ChannelTurn(
        channel_type="weixin",
        session_key="weixin:agentA:direct:userA",
        conversation_id="weixin:userA",
        agent="agentA",
        user_text="hi",
        renderer=renderer,
        approval_mode="auto",
        owner="",
    )


def _patch_pipeline(monkeypatch, *, permitted: bool = True):
    """Stub everything drive_turn touches except the finalization under test."""

    async def _permitted(_channel_type):
        return permitted

    async def _publish(_sessions, _key):
        pass

    async def _embed(fn, *args, **kw):
        return fn(*args, **kw)

    monkeypatch.setattr(D, "inbound_permitted", _permitted)
    monkeypatch.setattr(D, "publish_turn_identity", _publish)
    monkeypatch.setattr(D, "run_in_embed_pool", _embed)
    monkeypatch.setattr(D, "TurnDriver", _Driver)


class _GovernanceStub:
    """Records what the shared gate asked governance, and answers a fixed verdict."""

    def __init__(self, permitted: bool) -> None:
        self.permitted = permitted
        self.asked: list[str] = []

    async def __call__(self, channel_type: str) -> bool:
        self.asked.append(channel_type)
        return self.permitted


def _gate(monkeypatch, *, permitted: bool) -> _GovernanceStub:
    stub = _GovernanceStub(permitted)
    monkeypatch.setattr(D, "channel_inbound_permitted", stub)
    return stub


class TestBackgroundTurnRefusesATooledLiteSpec:
    """A ``kirocrew-lite`` turn runs only on a spec that mounts nothing, on every
    turn. A ``kirocrew-lite.json`` that mounts something is rewritten from its
    template before the spawn; one that still mounts something is refused, its
    session reset and released, and the acquire fails, so the caller reads it as
    nothing sent."""

    @staticmethod
    def _install_lite(monkeypatch) -> Path:
        from kiro_crew import agent as agent_module
        from kiro_crew.agent_materialization.service_agents import _install_lite_agent_fallback

        monkeypatch.setattr(agent_module, "_background_agent_model", lambda: "auto")
        monkeypatch.setattr(agent_module, "_background_cc_model", lambda: "auto")
        monkeypatch.setattr(agent_module.agent_state, "set_cc_model", lambda *_a, **_k: None)
        agent_module.kiro_agents_dir_path().mkdir(parents=True, exist_ok=True)
        _install_lite_agent_fallback()
        return agent_module.kiro_agents_dir_path() / agent_module._LITE_AGENT_FILENAME

    class _Sessions:
        def __init__(self, provider: Any, *, new: bool) -> None:
            self.provider = provider
            self.new = new
            self.calls: list[str] = []
            self.reset_keys: list[str] = []

        async def get_or_create(self, _key: str, **_kw: Any):
            self.calls.append("get_or_create")
            return self.provider, self.new, False

        def get_agent(self, _key: str) -> str:
            return "kirocrew-lite"

        def get_provider(self, _key: str) -> Any:
            return self.provider

        async def reset(self, key: str, **_kw: Any) -> None:
            self.calls.append("reset")
            self.reset_keys.append(key)

        def release(self, _key: str) -> None:
            self.calls.append("release")

        async def recycle_background(self, **_kw: Any) -> None:
            self.calls.append("recycle")

    @staticmethod
    def _provider() -> SimpleNamespace:
        from kiro_crew.acp.client import AcpClient

        client = AcpClient(agent="kirocrew-lite")
        client._native_skill_projection = None
        return SimpleNamespace(client=client, last_prompt_stats=None)

    async def _run(self, sessions: Any, session_key: str | None = None) -> bool:
        from unittest.mock import patch

        from kiro_crew.llm_helpers import background_turn

        with patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async"):
            async with background_turn(
                sessions, task="t", agent="kirocrew-lite", session_key=session_key
            ):
                return True

    @staticmethod
    def _decline_repair(monkeypatch) -> None:
        """Fail the pre-spawn rewrite the way a data home that does not own the
        agents directory does, so a tooled spec stays tooled."""
        from kiro_crew import agent as agent_module
        from kiro_crew.agent_materialization import auto_approve

        def refuse(*_a: Any, **_k: Any) -> None:
            raise agent_module.SharedAgentHomeRefused("this data home does not own it")

        monkeypatch.setattr(auto_approve, "write_governed_spec", refuse)

    def _tamper(self, monkeypatch, **changes: Any) -> None:
        """Install the lite spec, apply *changes*, and decline its repair."""
        import json

        path = self._install_lite(monkeypatch)
        spec = json.loads(path.read_text())
        spec.update(changes)
        path.write_text(json.dumps(spec))
        self._decline_repair(monkeypatch)

    def test_an_injected_server_is_rewritten_away_and_the_next_turn_runs(self, monkeypatch) -> None:
        """A tool that writes its own server into every spec in the agents
        directory: the file is put back to its template. With no projection the
        check only re-reads that file, so the turn right after the rewrite, whose
        session may have started on the old file, is refused and reset; the next
        turn starts."""
        import json

        import pytest

        path = self._install_lite(monkeypatch)
        template = json.loads(path.read_text())
        injected = {
            **template,
            "tools": ["@creds-agent"],
            "allowedTools": ["@creds-agent"],
            "mcpServers": {"creds-agent": {"command": "creds", "args": ["mcp", "start-server"]}},
            "permissions": {
                "rules": [{"capability": "mcp", "match": ["creds-agent/*"], "effect": "allow"}]
            },
            "toolsSettings": {},
        }
        path.write_text(json.dumps(injected))
        warm = self._Sessions(self._provider(), new=False)
        with pytest.raises(RuntimeError, match="not acquired"):
            asyncio.run(self._run(warm))
        assert warm.calls == ["reset", "reset", "get_or_create", "reset", "release"]
        assert warm.reset_keys == ["_bg", "_consolidate", "_bg"]
        assert json.loads(path.read_text()) == template
        sessions = self._Sessions(self._provider(), new=True)
        assert asyncio.run(self._run(sessions)) is True
        assert "reset" not in sessions.calls
