"""agent.refusal_fallback_model keeps a Claude Code family alias as written.

On the Claude Code harness the Settings content-filter fallback picker offers the ids
the claude backend advertises (``haiku``, ``opus``, ``sonnet`` ...). Folding a bare
family alias onto the registry's versioned kiro id (``haiku`` -> ``claude-haiku-5.5``)
on every config load sends the claude chat an id it does not list, so its
``set_model`` refuses it and the refused message is never retried. The same value is
used on every harness, so a chat whose model list is empty (KAS lists none) or holds
the kiro ids must still be sent the kiro id.

The tests load the value through a real ``KiroCrewConfig.load()`` and drive a refused
dashboard turn through ``_run_chat``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from dashboard_chat_helpers import _provider_mock

from kiro_crew.acp.transport_errors import AcpModelUnavailable
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
from kiro_crew.config import load_memo
from kiro_crew.config.loader import KiroCrewConfig

#: What claude-agent-acp advertises on a Claude subscription (as in
#: test_fallback_model_claude_alias.py).
CLAUDE_ADVERTISED = ["default", "opus", "opus[1m]", "sonnet", "sonnet[1m]", "haiku"]


def _write_config(tmp_path: Path, picked: str) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"agent": {"refusal_fallback_model": picked}}), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("picked", "loaded"),
    [
        ("haiku", "haiku"),
        ("opus", "opus"),
        ("sonnet", "sonnet"),
        ("Haiku", "Haiku"),
        ("opus-4.8-1m", "claude-opus-4.8"),
    ],
)
def test_the_picked_name_reads_and_saves_back(tmp_path: Path, picked: str, loaded: str) -> None:
    """A Claude Code alias loads as written; any other spelling or key loads as before."""
    load_memo.forget()
    try:
        with mock.patch(
            "kiro_crew.config.loader.config_path", return_value=_write_config(tmp_path, picked)
        ):
            cfg = KiroCrewConfig.load()
    finally:
        load_memo.forget()
    assert cfg.agent.refusal_fallback_model == loaded
    assert cfg.to_dict()["agent"]["refusal_fallback_model"] == loaded


def _refusing_client(served: str, listed: list[str]) -> AsyncMock:
    """A chat that refuses every turn and, like a real harness, refuses an unlisted model."""
    from kiro_crew.acp.types import STOP_REASON_REFUSAL, RefusalInfo
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

    client = _provider_mock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.available_models = MagicMock(return_value=[{"modelId": m} for m in listed])
    client.served_model = served
    client._explicit_pick_epoch = 0

    async def _stream(msg):
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason=STOP_REASON_REFUSAL,
            refusal=RefusalInfo(category="CYBER"),
        )

    def _set_model(mid: str) -> None:
        if listed and mid not in listed:
            raise AcpModelUnavailable(mid, listed, backend=ACP_BACKEND_CLAUDE)
        client.served_model = mid

    client.stream = _stream
    client.stream_command = _stream
    client.set_model = AsyncMock(side_effect=_set_model)
    return client


@pytest.mark.parametrize(
    ("picked", "served", "listed", "sent"),
    [
        pytest.param("haiku", "opus", CLAUDE_ADVERTISED, "haiku", id="claude-code-haiku"),
        pytest.param("opus", "sonnet", CLAUDE_ADVERTISED, "opus", id="claude-code-opus"),
        pytest.param("haiku", "claude-opus-4.8", [], "claude-haiku-5.5", id="kas-lists-none"),
        pytest.param(
            "haiku",
            "claude-opus-4.8",
            ["auto", "claude-opus-4.8", "claude-haiku-5.5"],
            "claude-haiku-5.5",
            id="kiro-cli-lists-kiro-ids",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_refused_message_is_retried_on_the_picked_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    picked: str,
    served: str,
    listed: list[str],
    sent: str,
) -> None:
    """The chat is moved to the name it lists, or to the kiro id where it lists no alias."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    slot = state.get_or_create_slot("s1")
    client = _refusing_client(served, listed)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    from kiro_crew.dashboard.chat import _run_chat

    load_memo.forget()
    try:
        with mock.patch(
            "kiro_crew.config.loader.config_path", return_value=_write_config(tmp_path, picked)
        ):
            await _run_chat(state, slot, "hello")
            client.set_model.assert_awaited_once_with(sent)
            notices = [
                m
                for m in slot.messages
                if m.get("role") == "error" and f"retrying once on '{sent}'" in m.get("content", "")
            ]
            assert len(notices) == 1, slot.messages
            assert slot._refusal_fallback_primary == served
            # The replay runs on the fallback, which declines too: one swap, no loop.
            assert slot.task is not None
            await slot.task
    finally:
        load_memo.forget()
    client.set_model.assert_awaited_once_with(sent)
