"""Every command that acts on a Bot's conversation is the owner's alone.

``handle_message`` asks one owner gate (``dispatch/commands._authorize_bot_command``)
before any command runs, so ``/compact``, ``/model``, ``/stop``, ``/new`` and the
rest need no check of their own, and a command added later is refused on a Bot's
conversation until it is listed as open. The read-only and host-wide commands
keep answering every allow-listed member, and a template's conversation is not
gated at all.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from _hot_reload_helpers import prime_live
from telegram_helpers import _dispatcher, _dm, _press, _prime_live

from kiro_crew.telegram import commands as tg_commands
from kiro_crew.telegram import transport_dispatch
from kiro_crew.telegram.dispatch import commands as dispatch_commands
from kiro_crew.telegram.dispatch import pickers, turn_engine

_BOT = "home-bot"
_OWNER = 7
_MEMBER = 8

#: Each command that acts on the conversation, by the text that sends it and the
#: handler it would otherwise reach (``None``: handled inline in ``handle_message``).
_ACTING = {
    "new": ("/new", None),
    "compact": ("/compact Preserve this instruction", "_handle_compact"),
    "link": ("/link", "_handle_link"),
    "unlink": ("/unlink", "_handle_unlink"),
    "stop": ("/stop", "_handle_stop"),
    "model": ("/model", "_handle_model"),
    "temporary": ("/temporary", None),
    "incognito": ("/incognito", None),
    "voice": ("/voice on", "_handle_voice"),
    "title": ("/title Renamed", "_handle_title"),
    "spawn": ("/spawn read the notes", None),
    "task": ("/task run plan.yaml", None),
}

#: The handlers a refused command must never reach.
_HANDLERS = (
    "_handle_compact",
    "_handle_link",
    "_handle_unlink",
    "_handle_stop",
    "_handle_model",
    "_handle_voice",
    "_handle_title",
    "_handle_spawn",
    "_handle_task",
)


def _said(client: Any) -> str:
    return "\n".join(str(m[0]) for m in client.sent) + "\n".join(str(e[1]) for e in client.edits)


def _gated(
    monkeypatch: pytest.MonkeyPatch,
    *,
    bound_store: str = _BOT,
    allowed: frozenset[int] = frozenset({_OWNER, _MEMBER}),
    owner: int = _OWNER,
) -> Any:
    """A dispatcher whose every key a Bot bound (*bound_store*), audits recorded."""
    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher(set(allowed))
    d.cfg.telegram.owner_user_id = owner
    _prime_live(d.cfg)
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: bound_store)
    d.audits = []
    monkeypatch.setattr(
        pickers, "_audit_bot_refusal", lambda uid, op, bot: d.audits.append((uid, op, bot))
    )
    return d


def _mock_handlers(d: Any) -> dict[str, AsyncMock]:
    mocks = {name: AsyncMock() for name in _HANDLERS}
    for name, mock in mocks.items():
        setattr(d, name, mock)
    return mocks


def _send(d: Any, text: str, uid: int) -> None:
    asyncio.run(d.handle_message(_dm(text, uid=str(uid))))


def _operation(cmd: str) -> str:
    return f"telegram.bot_{cmd}" if cmd in ("spawn", "task") else f"telegram.bot_cmd_{cmd}"


# ── the finding: /compact on a Bot's conversation ───────────────────────────


def test_a_non_owner_cannot_compact_a_bot_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _gated(monkeypatch)
    compact = AsyncMock()
    d.sessions._gp.compact = compact

    _send(d, "/compact Preserve this instruction", _MEMBER)

    compact.assert_not_awaited()
    assert d.sessions.acquired == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(_MEMBER, "telegram.bot_cmd_compact", _BOT)]


def test_the_owner_still_compacts_a_bot_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _gated(monkeypatch)
    compact = AsyncMock()
    d.sessions._gp.compact = compact

    _send(d, "/compact keep the decisions", _OWNER)

    compact.assert_awaited_once_with("keep the decisions")
    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


def test_compact_never_runs_on_a_key_the_gate_did_not_authorize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Authorized on the Bot's conversation, the route then moved to another
    # agent's: the compaction is refused, even for the owner, rather than run on
    # a conversation nobody authorized.
    d = _gated(monkeypatch)
    compact = AsyncMock()
    d.sessions._gp.compact = compact
    route = ("direct", str(_OWNER))
    d._agent_picks.set(route, _BOT)
    authorized = dispatch_commands._command_target(d, route, None)
    d._agent_picks.set(route, "other-agent")
    assert dispatch_commands._command_target(d, route, None).key != authorized.key

    asyncio.run(d._handle_compact(route, _OWNER, target=authorized))

    compact.assert_not_awaited()
    assert d.sessions.acquired == []
    assert dispatch_commands.TARGET_CHANGED in _said(d.client)


def test_a_current_bot_pick_gates_compact_before_any_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Before the Bot's first turn its key carries no record; the route's pick
    # alone makes it the Bot's, as it does for the turn.
    d = _gated(monkeypatch, bound_store="")
    route = ("direct", str(_MEMBER))
    d._agent_picks.set(route, _BOT)
    d._bot_picks.set(route, _BOT)
    compact = AsyncMock()
    d.sessions._gp.compact = compact

    _send(d, "/compact focus", _MEMBER)

    compact.assert_not_awaited()
    assert d.audits == [(_MEMBER, "telegram.bot_cmd_compact", _BOT)]


# ── every command that acts on the conversation ─────────────────────────────


@pytest.mark.parametrize("cmd", sorted(_ACTING))
def test_a_non_owner_is_refused_every_acting_command(
    monkeypatch: pytest.MonkeyPatch, cmd: str
) -> None:
    d = _gated(monkeypatch)
    mocks = _mock_handlers(d)
    applied: list[str] = []

    async def _apply_mode(mode: str, *a: Any, **kw: Any) -> bool:
        applied.append(mode)
        return True

    monkeypatch.setattr(transport_dispatch.privacy_mode, "apply_mode", _apply_mode)
    route = ("direct", str(_MEMBER))
    gen = d._conv.current_gen(route)

    _send(d, _ACTING[cmd][0], _MEMBER)

    for mock in mocks.values():
        mock.assert_not_awaited()
    assert applied == []
    assert d._conv.current_gen(route) == gen
    assert d.sessions.successes == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(_MEMBER, _operation(cmd), _BOT)]


@pytest.mark.parametrize("cmd", sorted(c for c, (_, h) in _ACTING.items() if h))
def test_the_owner_reaches_every_acting_handler(monkeypatch: pytest.MonkeyPatch, cmd: str) -> None:
    d = _gated(monkeypatch)
    mocks = _mock_handlers(d)

    _send(d, _ACTING[cmd][0], _OWNER)

    handler = _ACTING[cmd][1]
    assert handler is not None
    mocks[handler].assert_awaited_once()
    assert d.audits == []


@pytest.mark.parametrize("cmd", sorted(_ACTING))
def test_a_template_conversation_is_not_gated(monkeypatch: pytest.MonkeyPatch, cmd: str) -> None:
    # No Bot on the key and no pick: every member drives the conversation as before.
    d = _gated(monkeypatch, bound_store="")
    _mock_handlers(d)

    _send(d, _ACTING[cmd][0], _MEMBER)

    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


def test_a_new_command_is_refused_until_it_is_classified() -> None:
    # Every command parse_command can return is either listed open or covered
    # by the acting table above, so one added later fails here until someone
    # decides which it is -- and the gate refuses it on a Bot's conversation
    # meanwhile, since only the open list passes.
    source = Path(tg_commands.__file__).read_text(encoding="utf-8")
    body = source.split("def parse_command(", 1)[1].split("\ndef ", 1)[0]
    parsed = set(re.findall(r'return "(\w+)"', body))
    assert parsed == set(_ACTING) | set(dispatch_commands._BOT_OPEN_COMMANDS)
    assert not set(_ACTING) & dispatch_commands._BOT_OPEN_COMMANDS


# ── commands that stay open to every member ─────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expect"),
    [("/help", "/compact"), ("/ping", "pong"), ("/status", "")],
)
def test_read_only_commands_answer_a_non_owner(
    monkeypatch: pytest.MonkeyPatch, text: str, expect: str
) -> None:
    d = _gated(monkeypatch)

    _send(d, text, _MEMBER)

    said = _said(d.client)
    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in said
    assert d.client.sent
    assert expect in said


@pytest.mark.parametrize("text", ["/spawn list", "/task status", "/task cancel"])
def test_listings_are_not_owner_gated(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    # Nothing starts on the key; who may read a listing is the DM gate's job.
    d = _gated(monkeypatch)

    _send(d, text, _MEMBER)

    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


def test_the_gate_reads_the_resumed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # A resumed key is the conversation the command acts on, so its record,
    # not the route's pick, decides.
    d = _gated(monkeypatch, bound_store="")
    route = ("direct", str(_MEMBER))
    d._agent_picks.set(route, _BOT)
    d._bot_picks.set(route, _BOT)
    asked: list[str] = []

    def _bound(key: str) -> str:
        asked.append(key)
        return ""

    monkeypatch.setattr(turn_engine, "_bot_bound_store", _bound)

    target = asyncio.run(
        dispatch_commands._authorize_bot_command(
            d,
            "compact",
            "",
            route,
            _MEMBER,
            _MEMBER,
            resumed_key="dashboard:resumed",
            thread=None,
        )
    )

    assert target is not None and target.key == "dashboard:resumed"
    assert asked == ["dashboard:resumed"]


# ── the /model keyboard a member can press ──────────────────────────────────


def _model_keyboard(d: Any, uid: int) -> Any:
    route = ("direct", str(uid))
    picker = pickers._Picker(
        route=route,
        # Never expires inside the test: the press compares against the clock.
        created_at=float("inf"),
        choices=(("", "Auto"), ("m-1", "Model One")),
        session_key=d._session_key(route),
    )
    d._model_pickers[f"{uid}:101"] = picker
    d._apply_model = AsyncMock(return_value="✅ Model set.")
    return picker


def test_a_non_owner_cannot_press_a_bots_model_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = _gated(monkeypatch)
    _model_keyboard(d, _MEMBER)

    asyncio.run(d.on_callback(_press("m:1", uid=_MEMBER)))

    d._apply_model.assert_not_awaited()
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(_MEMBER, "telegram.set_model", _BOT)]


def test_the_owner_presses_a_bots_model_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _gated(monkeypatch)
    _model_keyboard(d, _OWNER)

    asyncio.run(d.on_callback(_press("m:1", uid=_OWNER)))

    d._apply_model.assert_awaited_once()
    assert d.audits == []


def test_a_member_presses_a_templates_model_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _gated(monkeypatch, bound_store="")
    _model_keyboard(d, _MEMBER)

    asyncio.run(d.on_callback(_press("m:1", uid=_MEMBER)))

    d._apply_model.assert_awaited_once()
    assert d.audits == []
