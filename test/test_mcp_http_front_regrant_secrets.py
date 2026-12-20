"""A re-grant asks whether a server declares a secret only for the names it serves per chat.

The answer decides a server's placement only where ``apply_grant`` serves per chat: on
a first grant any eligible server, on a re-grant only the names the frame carries in
``per_chat_names``. So a re-grant asks for those alone, and every re-grant frame is
recorded with the same servers in the same places as when every server was asked.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from kiro_crew.mcp_gateway import http_front, per_chat_copy

ME = os.getpid()
SECRET = {"pc-secret", "shared-secret", "kirocrew-core"}
SERVERS = ["pc-secret", "pc-plain", "shared-secret", "shared-plain", "kirocrew-core"]
LAUNCH = {
    "wrap": {"mode": "none"},
    "background": False,
    "scoped": False,
    "wrapped": False,
    "rlimit": "default",
    "env": {"HOME": "/tmp"},
    "work_dir": "/tmp",
    "scope_owner": "dashboard:chat-s",
    "slice": "",
    "session_scope": "s",
}


@pytest.fixture
def asked(monkeypatch):
    """The servers ``declares_a_secret`` was asked about, in order."""
    names: list[str] = []

    def declares(name: str, argv: list[str]) -> bool:
        names.append(name)
        return name in SECRET

    monkeypatch.setattr(per_chat_copy, "declares_a_secret", declares)
    monkeypatch.setattr(per_chat_copy, "reproducible", lambda launch: True)
    monkeypatch.setattr(http_front, "http_port", lambda: 1)
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_front, "_kept_per_chat", lambda register: True)
    monkeypatch.setattr(
        http_front,
        "_per_chat_keys",
        lambda name, register, launch: (f"copy-{name}", f"record-{name}", launch),
    )
    monkeypatch.setattr(http_front, "_backend_up", lambda register: True)
    yield names
    for digest in list(http_front._GRANTS):
        http_front._drop(digest)


def _frame(per_chat_names: Any = None, *, regrant: bool = True, absent: bool = False) -> dict:
    frame: dict[str, Any] = {
        "type": "http_grant",
        "token": "a" * 64,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": "stub-s",
        "caller": {"session_key": "dashboard:chat-s", "session_type": "dashboard"},
        "servers": {name: [] for name in SERVERS},
        "launch": LAUNCH,
    }
    if regrant:
        frame["regrant"] = True
    if not absent:
        frame["per_chat_names"] = per_chat_names
    return frame


def _recorded(frame: dict, prepared: dict) -> tuple:
    """What ``apply_grant`` answers and keeps for *frame*, from a clean table."""
    for digest in list(http_front._GRANTS):
        http_front._drop(digest)
    answer = http_front.apply_grant(frame, ME, ME, prepared)
    grant = http_front._GRANTS.get(http_front.token_digest(frame["token"]))
    kept = None if grant is None else (sorted(grant.registers), sorted(grant.per_chat))
    return answer, kept


async def _old_and_new(frame: dict) -> tuple:
    """The grant recorded from every server asked (a frame without ``regrant``) and from
    the regrant path."""
    every = dict(frame)
    every.pop("regrant", None)  # without it, every server is asked whatever the frame
    old = await http_front.prepare_per_chat(every, ME, ME)
    new = await http_front.prepare_per_chat(frame, ME, ME)
    return _recorded(frame, old), _recorded(frame, new)


@pytest.mark.parametrize(
    "case, names, absent",
    [
        ("a per-chat name that declares a secret", ["pc-secret"], False),
        ("a per-chat name that declares none", ["pc-plain"], False),
        ("both per-chat names", ["pc-secret", "pc-plain"], False),
        ("a control-plane name named per chat", ["kirocrew-core", "pc-plain"], False),
        ("empty per_chat_names", [], False),
        ("per_chat_names absent", None, True),
        ("per_chat_names None", None, False),
        ("a name the frame does not serve", ["not-served", "pc-plain"], False),
        ("per_chat_names given as one string", "pc-plain", False),
    ],
)
@pytest.mark.asyncio
async def test_a_re_grant_is_recorded_as_when_every_server_was_asked(asked, case, names, absent):
    frame = _frame(names, absent=absent)
    old, new = await _old_and_new(frame)
    assert new == old, case
    asked.clear()
    await http_front.prepare_per_chat(frame, ME, ME)
    served_per_chat = set(names or ()) if names is not None else set()
    assert set(asked) <= served_per_chat, case


@pytest.mark.asyncio
async def test_a_re_grant_asks_only_its_per_chat_names(asked):
    await http_front.prepare_per_chat(_frame(["pc-plain", "pc-secret"]), ME, ME)
    assert asked == ["pc-secret", "pc-plain"]  # in the frame's server order


@pytest.mark.asyncio
async def test_a_first_grant_still_asks_every_server(asked):
    prepared = await http_front.prepare_per_chat(_frame(["pc-plain"], regrant=False), ME, ME)
    assert asked == SERVERS
    assert prepared["secret"] == SECRET


@pytest.mark.asyncio
async def test_a_per_chat_names_that_is_not_a_collection_fails_as_it_did(asked):
    frame = _frame(5)
    with pytest.raises(TypeError):
        _recorded(frame, await http_front.prepare_per_chat(dict(frame, regrant=None), ME, ME))
    with pytest.raises(TypeError):
        await http_front.prepare_per_chat(frame, ME, ME)
