"""Who may be served Kiro Files knowledge rows: the owner's own unmirrored chat only.

``files_kb_allowed(request)`` is true only when the verified asking chat is the owner's
own chat (``AskingChat.kind == "owner_chat"``) AND that chat has no outbound mirror
(``_probe_channel_mirror_for_key(key) == ""``). Every other answer is a refusal: an
unknown mirror (``None``), a probe that raises, and every other kind of asking chat.
"""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.owner_actions import callers

KEY = "chat-files-kb-1"


def _gate() -> Any:
    """The predicate, or a plain assertion failure while it does not exist."""
    try:
        module = importlib.import_module("kiro_crew.knowledge.files_kb_audience")
    except ModuleNotFoundError:
        module = None
    assert module is not None, "kiro_crew.knowledge.files_kb_audience is missing"
    return module.files_kb_allowed


class _Sessions:
    """The two store reads the mirror probe makes."""

    def __init__(self, link: Any = None, *, raises: bool = False, slack: Any = None) -> None:
        self._link = link
        self._raises = raises
        self._slack = slack

    def get_mirror_link(self, _key: str) -> Any:
        if self._raises:
            raise RuntimeError("store unreadable")
        return self._link

    def get_slack_link(self, _key: str) -> Any:
        return self._slack


def _request(sessions: Any) -> Any:
    return SimpleNamespace(app={"state": SimpleNamespace(sessions=sessions)})


@pytest.fixture
def chat_kind(monkeypatch: pytest.MonkeyPatch):
    """Attest KEY and classify it as the given kind (the real classifier is the owner-card one)."""

    def _set(kind: str, key: str = KEY) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._read_session_key", lambda _r: key)
        monkeypatch.setattr("kiro_crew.member_memory_auth.session_key_is_attested", lambda _r, _k: True)
        monkeypatch.setattr(callers, "_classify_slot", lambda _s, k: callers.AskingChat(kind, k))

    return _set


def _link(channel_type: str) -> Any:
    return SimpleNamespace(channel_type=channel_type, channel_id="c1", thread_id="")


@pytest.mark.asyncio
async def test_an_unmirrored_owner_chat_is_allowed(chat_kind) -> None:
    chat_kind(callers.OWNER_CHAT)
    assert await _gate()(_request(_Sessions())) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_type", ["discord", "telegram"])
async def test_an_owner_chat_mirrored_to_a_channel_is_refused(chat_kind, channel_type: str) -> None:
    chat_kind(callers.OWNER_CHAT)
    assert await _gate()(_request(_Sessions(_link(channel_type)))) is False


@pytest.mark.asyncio
async def test_an_owner_chat_bound_to_a_slack_thread_is_refused(chat_kind) -> None:
    chat_kind(callers.OWNER_CHAT)
    assert await _gate()(_request(_Sessions(slack=("1700.1", "C1")))) is False


@pytest.mark.asyncio
async def test_an_owner_chat_whose_mirror_is_unknown_is_refused(chat_kind) -> None:
    # The store cannot answer: the probe reads None, and None is deny.
    chat_kind(callers.OWNER_CHAT)
    assert await _gate()(_request(_Sessions(raises=True))) is False


@pytest.mark.asyncio
async def test_an_owner_chat_whose_probe_raises_is_refused(
    chat_kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat_kind(callers.OWNER_CHAT)

    def _boom(_state: Any, _key: str) -> str:
        raise RuntimeError("probe blew up")

    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control_parts.delivery_containment."
        "_probe_channel_mirror_for_key",
        _boom,
    )
    assert await _gate()(_request(_Sessions())) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", [callers.CHANNEL, callers.ABSENT, callers.NOT_OWNER, callers.UNATTRIBUTABLE]
)
async def test_every_other_asking_chat_is_refused_even_unmirrored(chat_kind, kind: str) -> None:
    chat_kind(kind)
    assert await _gate()(_request(_Sessions())) is False


@pytest.mark.asyncio
async def test_a_subagent_child_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real classifier: a child of an owner chat reads ``absent``, never the owner.
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers._shared._read_session_key", lambda _r: "subagent:child-1"
    )
    monkeypatch.setattr("kiro_crew.member_memory_auth.session_key_is_attested", lambda _r, _k: True)
    assert await _gate()(_request(_Sessions())) is False


@pytest.mark.asyncio
async def test_an_unattested_session_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._read_session_key", lambda _r: KEY)
    monkeypatch.setattr("kiro_crew.member_memory_auth.session_key_is_attested", lambda _r, _k: False)
    assert await _gate()(_request(_Sessions())) is False


@pytest.mark.asyncio
async def test_a_request_with_no_session_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.handlers._shared._read_session_key", lambda _r: "")
    assert await _gate()(_request(_Sessions())) is False
