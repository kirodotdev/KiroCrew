"""A Telegram conversation (a DM or a forum Topic) can run as a Bot.

``/bots`` offers the Bots (``config.agents`` keys), ``/agent`` keeps offering the
templates, and a Bot picked runs the route AS that Bot: its kiro agent mode, workspace and
member identity reach ``get_or_create`` and the context builder gets the Bot's
template, the same collapse Slack's ``!bot`` uses (``slack/channel_crew.py``).
So each Topic of one forum can talk to its own Bot.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from _hot_reload_helpers import prime_live
from telegram_helpers import FakeSessions, _dispatcher, _dm, _press, _prime_live

from kiro_crew.slack.channel_crew import ChannelCrew
from kiro_crew.telegram.dispatch import pickers, turn_engine

_ROUTE = ("direct", "7")
_BOT = "home-bot"
_CREW = ChannelCrew(kiro_agent="home-bot-mode", crew_agent=_BOT, cwd="/ws/member-home-bot")


class _KwSessions(FakeSessions):
    """Records every keyword ``get_or_create`` is given, crew fields included."""

    def __init__(self) -> None:
        super().__init__()
        self.alloc_kwargs: list[dict[str, Any]] = []
        self.alloc_keys: list[str] = []

    async def get_or_create(self, key: str, **kw: Any) -> Any:  # type: ignore[override]
        self.alloc_kwargs.append(dict(kw))
        self.alloc_keys.append(key)
        kw.pop("crew_agent", None)
        kw.pop("cwd", None)
        return await super().get_or_create(key, **kw)


def _bots(monkeypatch: pytest.MonkeyPatch, bots: dict[str, str]) -> None:
    monkeypatch.setattr("kiro_crew.slack.channel_crew.crew_bots", lambda: dict(bots))


def _name_owner(d: Any, owner: int) -> None:
    """Set ``telegram.owner_user_id`` where the dispatcher reads it, the live snapshot."""
    d.cfg.telegram.owner_user_id = owner
    _prime_live(d.cfg)


# ── the picker ───────────────────────────────────────────────────────────────


def test_bot_rows_mark_each_bot_the_default_bot_included(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The built-in ``default`` Bot has its own row: the Default row resets to the
    # default template, which has none of the Bot's workspace or memory.
    _bots(monkeypatch, {"default": "", _BOT: "Home Bot", "harmony-dev": ""})

    assert pickers._bot_rows() == {
        "default": "🤖 default",
        _BOT: "🤖 Home Bot",
        "harmony-dev": "🤖 harmony-dev",
    }


def test_a_long_bot_name_is_cut_to_the_button_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _bots(monkeypatch, {_BOT: "x" * 200})

    (label,) = pickers._bot_rows().values()
    assert len(label) == pickers._AGENT_LABEL_MAX
    assert label.endswith("…")


def test_bots_lists_only_the_bots(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: ["kirocrew-lite"]))
    _bots(monkeypatch, {_BOT: "Home Bot"})

    asyncio.run(d.handle_message(_dm("/bots")))

    text, markup = client.sent[-1]
    assert text.startswith("Current bot: ")
    assert [row[0]["text"] for row in markup["inline_keyboard"]] == [
        "• Default (kirocrew)",
        "🤖 Home Bot",
    ]


def test_agent_keeps_listing_only_the_templates(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: ["kirocrew-lite"]))
    _bots(monkeypatch, {_BOT: "Home Bot"})

    asyncio.run(d.handle_message(_dm("/agent")))

    _text, markup = client.sent[-1]
    assert [row[0]["text"] for row in markup["inline_keyboard"]] == [
        "• Default (kirocrew)",
        "kirocrew-lite",
    ]


@pytest.mark.parametrize("command", ["/bots", "/bot"])
def test_bots_with_no_bots_says_where_to_make_one(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    _bots(monkeypatch, {})

    asyncio.run(d.handle_message(_dm(command)))

    assert "No bots yet" in client.sent[-1][0]


def test_a_failed_bot_lookup_shows_no_bot_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})

    def _boom() -> dict[str, str]:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(pickers, "_bot_rows", _boom)

    asyncio.run(d.handle_message(_dm("/bots")))

    assert "No bots yet" in client.sent[-1][0]


def test_bots_is_in_the_command_menu() -> None:
    from kiro_crew.telegram.commands import COMMAND_SPEC, parse_command

    assert "bots" in dict(COMMAND_SPEC)
    assert parse_command("/bots") == parse_command("/bot") == "bot"


def test_pressing_a_bot_sets_the_routes_agent_to_the_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    _bots(monkeypatch, {_BOT: "Home Bot"})
    asyncio.run(d.handle_message(_dm("/bots")))

    asyncio.run(d.on_callback(_press("g:1")))

    assert d._agent_picks.get(_ROUTE) == _BOT
    assert d._bot_picks.get(_ROUTE) == _BOT
    assert d._session_key(_ROUTE).split(":")[1] == _BOT
    assert client.edits[-1][1].startswith("✅ Bot set to 🤖 Home Bot")


# ── the turn ─────────────────────────────────────────────────────────────────


def _bot_turn(
    monkeypatch: pytest.MonkeyPatch,
    crew: ChannelCrew | None,
    *,
    record: Any = None,
    allowed: frozenset[int] = frozenset({7}),
    as_bot: bool = True,
    bound_store: str = "",
    owner: int = 0,
    uid: str = "7",
    dm_scope: str = "per-channel-peer",
) -> tuple[Any, _KwSessions, list[tuple[str, str]]]:
    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher(set(allowed), dm_scope=dm_scope)
    _name_owner(d, owner)
    sess = _KwSessions()
    d.sessions = sess  # type: ignore[assignment]
    route = ("direct", uid)
    d._agent_picks.set(route, _BOT)
    if as_bot:
        d._bot_picks.set(route, _BOT)
    monkeypatch.setattr(turn_engine, "resolve_channel_crew", lambda name: crew)
    from kiro_crew.telegram import transport_dispatch

    real_driver = transport_dispatch.TurnDriver
    d.driver_kwargs = []

    def _driver(*a: Any, **kw: Any) -> Any:
        d.driver_kwargs.append(kw)
        return real_driver(*a, **kw)

    monkeypatch.setattr(transport_dispatch, "TurnDriver", _driver)
    bound: list[tuple[str, str]] = []

    async def _bind(session_key: str, bot: str, sessions: Any, conversation_log: Any) -> None:
        bound.append((session_key, bot))

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _bind)
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: record is not None)
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: bound_store)
    d.audits = []
    monkeypatch.setattr(
        pickers, "_audit_bot_refusal", lambda uid, op, bot: d.audits.append((uid, op, bot))
    )
    asyncio.run(d.handle_message(_dm("turn on the lights", uid=uid)))
    return d, sess, bound


def test_a_bot_turn_runs_the_bots_mode_workspace_and_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, _CREW)

    (alloc,) = sess.alloc_kwargs
    assert alloc["agent"] == "home-bot-mode"
    assert alloc["crew_agent"] == _BOT
    assert alloc["cwd"] == "/ws/member-home-bot"
    (build,) = d.ctx_builder.build_calls
    assert build["agent"] == "home-bot-mode"
    # The Bot's template's hooks fire: its NAME has no spec file.
    assert d.driver_kwargs[0]["hook_agent"] == "home-bot-mode"
    key = d._session_key(_ROUTE)
    assert bound == [(key, _BOT)]


def test_a_session_with_an_execution_record_is_not_bound_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _d, sess, bound = _bot_turn(monkeypatch, _CREW, record=object())

    assert bound == []
    assert sess.alloc_kwargs[0]["crew_agent"] == _BOT


def test_a_template_turn_passes_the_agent_through_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, None, as_bot=False)

    (alloc,) = sess.alloc_kwargs
    assert alloc["agent"] == _BOT
    assert "crew_agent" not in alloc
    assert "cwd" not in alloc
    assert d.ctx_builder.build_calls[0]["agent"] == _BOT
    assert bound == []


@pytest.mark.parametrize("allowed", [frozenset({7}), frozenset({7, 8})], ids=["owner", "shared"])
def test_a_bot_pick_whose_bot_no_longer_resolves_is_refused(
    monkeypatch: pytest.MonkeyPatch, allowed: frozenset[int]
) -> None:
    # The route still runs the Bot ``/bots`` picked, but the Bot was deleted: the
    # turn must not run as a template of that name, which has no owner check.
    d, sess, bound = _bot_turn(monkeypatch, None, allowed=allowed)

    assert sess.alloc_kwargs == []
    assert bound == []
    assert pickers.BOT_GONE in _said(d.client)


# ── owner-only ───────────────────────────────────────────────────────────────


def _said(client: Any) -> str:
    return "\n".join([str(m[0]) for m in client.sent] + [str(e[1]) for e in client.edits])


@pytest.mark.parametrize("uid", ["7", "8"])
def test_bots_is_refused_when_the_allow_list_names_no_single_owner(
    monkeypatch: pytest.MonkeyPatch, uid: str
) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7, 8})
    _bots(monkeypatch, {_BOT: "Home Bot"})

    asyncio.run(d.handle_message(_dm("/bots", uid=uid)))

    text, markup = client.sent[-1]
    assert text == pickers.BOT_OWNER_ONLY
    assert not markup
    assert d._agent_picks.get(("direct", uid)) in (None, "")


def test_a_bot_press_is_refused_once_the_owner_is_ambiguous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    _bots(monkeypatch, {_BOT: "Home Bot"})
    asyncio.run(d.handle_message(_dm("/bots")))
    d._allowed.add(8)  # a second member joins the allow-list (hot reload)

    asyncio.run(d.on_callback(_press("g:1")))

    assert d._agent_picks.get(_ROUTE) in (None, "")
    assert client.edits[-1][1] == pickers.BOT_OWNER_ONLY


def test_a_template_press_is_not_owner_gated(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher({7, 8})
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: ["kirocrew-lite"]))
    asyncio.run(d.handle_message(_dm("/agent")))

    asyncio.run(d.on_callback(_press("g:1")))

    assert d._agent_picks.get(_ROUTE) == "kirocrew-lite"


def test_a_bot_turn_from_a_shared_allow_list_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, _CREW, allowed=frozenset({7, 8}))

    assert sess.alloc_kwargs == []
    assert bound == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    # Audited like the command and the press refusals.
    assert d.audits == [(7, "telegram.bot_turn", _BOT)]


# ── telegram.owner_user_id names the owner beside a shared allow-list ──────


@pytest.mark.parametrize(("uid", "allowed_pick"), [("7", True), ("8", False)])
def test_bots_follows_owner_user_id_with_a_shared_allow_list(
    monkeypatch: pytest.MonkeyPatch, uid: str, allowed_pick: bool
) -> None:
    # The owner the approvals and /yolo honour is the owner here too.
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7, 8})
    _name_owner(d, 7)
    _bots(monkeypatch, {_BOT: "Home Bot"})

    asyncio.run(d.handle_message(_dm("/bots", uid=uid)))

    text, markup = client.sent[-1]
    assert (text == pickers.BOT_OWNER_ONLY) is not allowed_pick
    assert bool(markup) is allowed_pick


def test_the_named_owner_picks_a_bot_beside_a_second_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7, 8})
    _name_owner(d, 7)
    _bots(monkeypatch, {_BOT: "Home Bot"})
    asyncio.run(d.handle_message(_dm("/bots")))

    asyncio.run(d.on_callback(_press("g:1")))

    assert d._agent_picks.get(_ROUTE) == _BOT
    assert pickers.BOT_OWNER_ONLY not in _said(client)


def test_the_named_owner_runs_a_bot_turn_beside_a_second_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, _CREW, allowed=frozenset({7, 8}), owner=7)

    assert sess.alloc_kwargs[0]["crew_agent"] == _BOT
    assert bound == [(d._session_key(_ROUTE), _BOT)]
    assert d.audits == []


def test_the_second_member_is_refused_a_bot_turn_when_an_owner_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, _CREW, allowed=frozenset({7, 8}), owner=7, uid="8")

    assert sess.alloc_kwargs == []
    assert bound == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(8, "telegram.bot_turn", _BOT)]


@pytest.mark.parametrize(("caller", "steers"), [("7", True), ("8", False)])
def test_the_steer_gate_follows_owner_user_id(
    monkeypatch: pytest.MonkeyPatch, caller: str, steers: bool
) -> None:
    d, sessions, key = _busy_bot_key(monkeypatch, {7, 8}, _BOT, owner=7)

    asyncio.run(
        d._handle_busy(key, _dm("and this", uid=caller), "and this", "steer", caller=caller)
    )

    assert (sessions._gp.steered == ["and this"]) is steers
    assert d.audits == ([] if steers else [(8, "telegram.bot_steer", _BOT)])


# ── a template that shares a Bot's name ─────────────────────────────────────


def test_an_agent_pick_of_a_name_that_is_also_a_bot_runs_the_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Installing a template gives it a ``config.agents`` record of the same name,
    # so only a ``/bots`` pick may run the name as a Bot.
    d, sess, bound = _bot_turn(monkeypatch, _CREW, as_bot=False)

    (alloc,) = sess.alloc_kwargs
    assert alloc == {**alloc, "agent": _BOT}
    assert "crew_agent" not in alloc
    assert bound == []


def test_switching_kind_under_one_name_starts_a_fresh_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: [_BOT]))
    _bots(monkeypatch, {_BOT: "Home Bot"})
    asyncio.run(d.handle_message(_dm("/bots")))
    asyncio.run(d.on_callback(_press("g:1", message_id=101)))
    bot_key = d._session_key(_ROUTE)

    asyncio.run(d.handle_message(_dm("/agent")))
    _text, markup = client.sent[-1]
    # The template row of the same name is not marked as the current pick.
    assert [row[0]["text"] for row in markup["inline_keyboard"]][1] == _BOT
    asyncio.run(d.on_callback(_press("g:1", message_id=102)))

    assert d._agent_picks.get(_ROUTE) == _BOT
    assert d._bot_picks.get(_ROUTE) in (None, "")
    assert d._session_key(_ROUTE) != bot_key
    assert client.edits[-1][1] == f"✅ Agent set to {_BOT}."


def test_the_busy_reply_names_the_command_that_was_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prime_live("agent", default_agent="")
    d, client, sessions = _dispatcher({7})
    _bots(monkeypatch, {_BOT: "Home Bot"})
    monkeypatch.setattr(sessions, "is_busy", lambda key: True, raising=False)

    out = asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, "🤖 Home Bot", bot=True))

    assert "send /bots again" in out


# ── a key a Bot bound, reached without a Bot pick ───────────────────────────


@pytest.mark.parametrize(
    "allowed",
    [
        # The owner after a restart: the picks are gone, ``/agent`` names the Bot.
        frozenset({7}),
        # Another allow-listed member's ``/agent`` pick of the Bot's name.
        frozenset({7, 8}),
    ],
)
def test_a_template_turn_on_a_key_a_bot_bound_is_refused(
    monkeypatch: pytest.MonkeyPatch, allowed: frozenset[int]
) -> None:
    # The template turn's key holds Bot ``home-bot``'s execution record (the
    # generation is seeded by name), so it would read the Bot's private store.
    d, sess, bound = _bot_turn(
        monkeypatch, _CREW, as_bot=False, allowed=allowed, bound_store="home-bot"
    )

    assert sess.alloc_kwargs == []
    assert bound == []
    assert pickers.BOT_BOUND_REFUSAL in _said(d.client)
    assert d.audits == [(7, "telegram.bot_bound_turn", "home-bot")]


def test_a_template_turn_on_a_global_key_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    _d, sess, _bound = _bot_turn(monkeypatch, None, as_bot=False, bound_store="")

    assert len(sess.alloc_kwargs) == 1


def test_a_bot_named_like_the_default_template_is_a_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No explicit pick: the route runs the default template ``kirocrew``. Its
    # Bot of the same name must switch, not answer "Already using".
    prime_live("agent", default_agent="")
    d, client, _sessions = _dispatcher({7})
    _bots(monkeypatch, {"kirocrew": "Crew"})
    before = d._session_key(_ROUTE)
    asyncio.run(d.handle_message(_dm("/bots")))

    asyncio.run(d.on_callback(_press("g:1")))

    assert client.edits[-1][1] == "✅ Bot set to 🤖 Crew."
    assert d._agent_picks.get(_ROUTE) == "kirocrew"
    assert d._bot_picks.get(_ROUTE) == "kirocrew"
    assert d._session_key(_ROUTE) != before


# ── mid-turn messages on a Bot-bound key ────────────────────────────────────


def _busy_bot_key(
    monkeypatch: pytest.MonkeyPatch, allowed: set[int], bound_store: str, *, owner: int = 0
) -> tuple[Any, Any, str]:
    prime_live("agent", default_agent="")
    d, _client, sessions = _dispatcher(allowed)
    _name_owner(d, owner)
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: bound_store)
    d.audits = []
    monkeypatch.setattr(
        pickers,
        "_audit_bot_refusal",
        lambda uid, op, bot: d.audits.append((uid, op, bot)),
    )
    return d, sessions, d._session_key(_ROUTE)


@pytest.mark.parametrize("mode", ["steer", None])
def test_a_non_owner_cannot_steer_a_bot_turn(
    monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    # Two people on the allow-list: neither is the Bot owner, so a message from
    # either one must not fold into the Bot's running turn.
    d, sessions, key = _busy_bot_key(monkeypatch, {7, 8}, _BOT)

    asyncio.run(
        d._handle_busy(
            key,
            _dm("read me the notes", uid="8"),
            "read me the notes",
            mode,
            caller="8",
        )
    )

    assert sessions._gp.steered == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(8, "telegram.bot_steer", _BOT)]


def test_the_owner_still_steers_a_bot_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    d, sessions, key = _busy_bot_key(monkeypatch, {7}, _BOT)

    asyncio.run(d._handle_busy(key, _dm("also the porch"), "also the porch", "steer", caller="7"))

    assert sessions._gp.steered == ["also the porch"]
    assert d.audits == []


def test_a_template_turn_steers_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    # No Bot binding on the key: the owner gate does not apply.
    d, _sessions, key = _busy_bot_key(monkeypatch, {7, 8}, "")

    asyncio.run(d._handle_busy(key, _dm("and this", uid="8"), "and this", "steer", caller="8"))

    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


# ── a Bot and a template sharing a name keep separate conversations ─────────


def _kind_switch(
    monkeypatch: pytest.MonkeyPatch, *, held: set[str], bound: dict[str, str]
) -> tuple[Any, Any]:
    prime_live("agent", default_agent="")
    d, client, sessions = _dispatcher({7})
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: [_BOT, "other"]))
    _bots(monkeypatch, {_BOT: "Home Bot"})
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: bound.get(key, ""))
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: key in held)
    monkeypatch.setattr(sessions, "get_provider", lambda key: sessions._gp if key in held else None)
    return d, client


def test_a_bot_pick_does_not_reuse_the_same_named_templates_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: set[str] = set()
    d, _client = _kind_switch(monkeypatch, held=held, bound={})
    # /agent home-bot (the template), which then holds a live conversation.
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=False))
    template_key = d._session_key(_ROUTE)
    held.add(template_key)
    # Away and back as the Bot: the reseed would land on the template's key.
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))

    assert d._bot_picks.get(_ROUTE) == _BOT
    assert d._session_key(_ROUTE) != template_key


def test_a_template_pick_does_not_reuse_the_same_named_bots_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: set[str] = set()
    bound: dict[str, str] = {}
    d, _client = _kind_switch(monkeypatch, held=held, bound=bound)
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))
    bot_key = d._session_key(_ROUTE)
    held.add(bot_key)
    bound[bot_key] = _BOT
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=False))

    assert d._bot_picks.get(_ROUTE) in (None, "")
    assert d._session_key(_ROUTE) != bot_key


def test_a_bot_pick_returns_to_its_own_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: set[str] = set()
    bound: dict[str, str] = {}
    d, _client = _kind_switch(monkeypatch, held=held, bound=bound)
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))
    bot_key = d._session_key(_ROUTE)
    held.add(bot_key)
    bound[bot_key] = _BOT
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))

    assert d._session_key(_ROUTE) == bot_key


# ── a Bot on Global memory is still a Bot to every gate ─────────────────────


def _record(kind: str, *, store: str = "default", name: str = "") -> Any:
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    return ExecutionContext(None, MemoryStoreRef(store), kind, "tmpl", selection_name=name)


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (None, ""),
        # A Global-memory Bot: no named store, but the member selection names it.
        ("member-global", _BOT),
        # A named store on a non-member record is still a Bot's memory: a template
        # selection always resolves to the default store, and a provider agent
        # switch relabels an id-less Bot's record "template" but keeps its store.
        ("template-named", "home-store"),
        # A template conversation.
        ("template-global", ""),
    ],
)
def test_the_bound_bot_is_read_from_the_record(
    monkeypatch: pytest.MonkeyPatch, record: str | None, expected: str
) -> None:
    records = {
        None: None,
        "member-global": _record("member", name=_BOT),
        "template-named": _record("template", store="home-store"),
        "template-global": _record("template"),
    }
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda key: records[record]
    )

    assert turn_engine._bot_bound_store("telegram:k") == expected


def test_a_global_memory_bot_gets_its_selection_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[str, str]] = []
    has = iter([False, False])  # before the bind, and after it (Global publishes none)
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: next(has))

    async def _bind(key: str, bot: str, *_a: Any) -> None:
        return None

    async def _rec(key: str, bot: str) -> None:
        recorded.append((key, bot))

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _bind)
    monkeypatch.setattr(turn_engine, "_record_bot_selection", _rec)
    d, _client, _sessions = _dispatcher({7})

    asyncio.run(turn_engine._bind_route_bot(d, "telegram:k", _BOT))

    assert recorded == [("telegram:k", _BOT)]


def test_a_named_store_bot_is_not_recorded_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[str] = []
    has = iter([False, True])  # the bind published the named store's record
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: next(has))

    async def _bind(key: str, bot: str, *_a: Any) -> None:
        return None

    async def _rec(key: str, bot: str) -> None:
        recorded.append(key)

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _bind)
    monkeypatch.setattr(turn_engine, "_record_bot_selection", _rec)
    d, _client, _sessions = _dispatcher({7})

    asyncio.run(turn_engine._bind_route_bot(d, "telegram:k", _BOT))

    assert recorded == []


def test_a_failed_selection_record_refuses_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.memory_stores import UnknownMemoryStore

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.config.loader.resolve_agent_bindings", _boom)

    with pytest.raises(UnknownMemoryStore):
        asyncio.run(turn_engine._record_bot_selection("telegram:k", _BOT))


def test_a_non_owner_cannot_steer_a_global_memory_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    prime_live("agent", default_agent="")
    d, _client, sessions = _dispatcher({7, 8})
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: _record("member", name=_BOT),
    )
    d.audits = []
    monkeypatch.setattr(
        pickers, "_audit_bot_refusal", lambda uid, op, bot: d.audits.append((uid, op, bot))
    )
    key = d._session_key(_ROUTE)

    asyncio.run(d._handle_busy(key, _dm("hi", uid="8"), "hi", "steer", caller="8"))

    assert sessions._gp.steered == []
    assert d.audits == [(8, "telegram.bot_steer", _BOT)]


# ── the Default row is a kind switch too ────────────────────────────────────


def test_default_while_a_bot_named_like_the_default_runs_starts_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held: set[str] = set()
    d, _client = _kind_switch(monkeypatch, held=held, bound={})
    prime_live("agent", default_agent=_BOT)
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))
    bot_key = d._session_key(_ROUTE)

    out = asyncio.run(pickers._apply_pick(d, _ROUTE, "", bot=False))

    assert d._bot_picks.get(_ROUTE) in (None, "")
    assert d._agent_picks.get(_ROUTE) in (None, "")
    assert d._session_key(_ROUTE) != bot_key
    assert out.startswith("✅ Agent set to")


def test_the_kind_is_checked_before_the_pick_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    d, _client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))
    seen: list[tuple[str, str | None]] = []

    async def _spy(self: Any, key: str, *, bot: bool) -> bool:
        seen.append((key, d._agent_picks.get(_ROUTE)))
        return False

    monkeypatch.setattr(pickers, "_landed_on_other_kind", _spy)

    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))

    ((key, pick_then),) = seen
    # Read for the destination while the route still ran "other".
    assert pick_then == "other"
    assert key == d._session_key(_ROUTE)


# ── the header while the other kind runs ─────────────────────────────────────


def test_agent_after_a_bot_pick_marks_no_row_and_names_the_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))

    asyncio.run(d.handle_message(_dm("/agent")))

    text, markup = client.sent[-1]
    assert text.startswith(f"Current agent: 🤖 {_BOT} (Bot)\n")
    assert not any(row[0]["text"].startswith("• ") for row in markup["inline_keyboard"])


def test_bots_while_a_template_runs_marks_no_row_and_names_the_template(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))

    asyncio.run(d.handle_message(_dm("/bots")))

    text, markup = client.sent[-1]
    assert text.startswith("Current bot: other (agent)\n")
    assert not any(row[0]["text"].startswith("• ") for row in markup["inline_keyboard"])


# ── the kind is frozen with the turn's agent ─────────────────────────────────


def _pick_while_admission_waits(monkeypatch: pytest.MonkeyPatch, *, agent: str, bot: str) -> None:
    """Move the route's picks while the next message waits in fair admission.

    The waiting turn holds no session, so the picker is not busy-gated and can
    move both picks after the key and agent were read and before the turn runs.
    """
    import sys

    from kiro_crew.shared_crew import turn_gate

    made: list[Any] = []
    module = sys.modules[__name__]
    real_dispatcher = module._dispatcher

    def _capturing(*a: Any, **kw: Any) -> Any:
        built = real_dispatcher(*a, **kw)
        made.append(built[0])
        return built

    monkeypatch.setattr(module, "_dispatcher", _capturing)
    real_gate = turn_gate.run_channel_turn

    async def _waits(**kw: Any) -> Any:
        (d,) = made
        d._agent_picks.set(_ROUTE, agent)
        d._bot_picks.set(_ROUTE, bot)
        return await real_gate(**kw)

    monkeypatch.setattr(turn_gate, "run_channel_turn", _waits)


def test_a_bot_turn_stays_the_bots_when_the_pick_moves_during_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An established Bot conversation: its key records the Bot.
    _pick_while_admission_waits(monkeypatch, agent="other-template", bot="")
    d, sess, _bound = _bot_turn(monkeypatch, _CREW, record=object(), bound_store=_BOT)

    assert pickers.BOT_BOUND_REFUSAL not in _said(d.client)
    assert d.audits == []
    (alloc,) = sess.alloc_kwargs
    assert alloc["agent"] == "home-bot-mode"
    assert alloc["crew_agent"] == _BOT


def test_a_template_turn_stays_a_template_when_a_bot_is_picked_during_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pick_while_admission_waits(monkeypatch, agent=_BOT, bot=_BOT)
    d, sess, bound = _bot_turn(monkeypatch, _CREW, as_bot=False)

    (alloc,) = sess.alloc_kwargs
    assert alloc["agent"] == _BOT
    assert "crew_agent" not in alloc
    assert "cwd" not in alloc
    assert bound == []
    assert d.audits == []


# ── under dm_scope "unified" a Bot conversation stays Telegram's ────────────
#
# ``unified:{agent}`` is built from the name alone by every channel, and only
# Telegram checks a Bot's owner, so a Discord ``!agent`` of the same-named template
# would land on the Bot's conversation and its private memory.

_TELEGRAM_BOT_KEY = f"telegram:{_BOT}:direct:7"


def _other_channels_key(name: str) -> str:
    """The key another channel's direct chat builds for template *name* under unified."""
    from kiro_crew.messaging.link import build_dm_session_key

    return build_dm_session_key("discord", name, "99", dm_scope="unified")


def test_a_bot_turn_under_unified_runs_and_binds_on_the_telegram_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, sess, bound = _bot_turn(monkeypatch, _CREW, dm_scope="unified")

    assert sess.alloc_keys == [_TELEGRAM_BOT_KEY]
    assert bound == [(_TELEGRAM_BOT_KEY, _BOT)]
    assert d._session_key(_ROUTE) == _TELEGRAM_BOT_KEY
    assert _other_channels_key(_BOT) == f"unified:{_BOT}" != _TELEGRAM_BOT_KEY


def test_a_template_turn_under_unified_keeps_the_unified_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _d, sess, bound = _bot_turn(monkeypatch, None, as_bot=False, dm_scope="unified")

    assert sess.alloc_keys == [_other_channels_key(_BOT)]
    assert bound == []


def test_picks_under_unified_key_the_bot_per_channel_and_the_template_unified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher({7}, dm_scope="unified")
    monkeypatch.setattr(type(d), "_installed_agent_names", staticmethod(lambda: [_BOT]))
    _bots(monkeypatch, {_BOT: "Home Bot"})

    # The bucket, before any ``:genN`` the kind switch starts.
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))
    assert d._session_key(_ROUTE).startswith(_TELEGRAM_BOT_KEY)
    assert pickers._destination_key(d, _ROUTE, _BOT, bot=True).startswith(_TELEGRAM_BOT_KEY)

    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=False))
    assert d._session_key(_ROUTE).startswith(f"unified:{_BOT}")
    assert pickers._destination_key(d, _ROUTE, _BOT, bot=False).startswith(f"unified:{_BOT}")


def test_spawn_on_a_bot_route_under_unified_binds_and_spawns_on_the_telegram_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher({7}, dm_scope="unified")
    d._agent_picks.set(_ROUTE, _BOT)
    d._bot_picks.set(_ROUTE, _BOT)
    monkeypatch.setattr("kiro_crew.slack.channel_crew.resolve_channel_crew", lambda name: _CREW)
    events: list[tuple[str, str]] = []

    async def _bind(key: str, bot: str, *_a: Any) -> None:
        events.append(("bind", key))

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _bind)
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: False)
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: "")
    manager = MagicMock(max_concurrent=2)
    manager.running = []
    manager.spawn.side_effect = lambda *a, **k: (
        events.append(("spawn", k.get("parent_session_key", ""))) or SimpleNamespace(id="s1")
    )
    d.subagent_manager = manager

    asyncio.run(d.handle_message(_dm("/spawn read the notes")))

    assert events == [("bind", _TELEGRAM_BOT_KEY), ("spawn", _TELEGRAM_BOT_KEY)]


# ── a turn waiting in admission holds its key against the other kind ────────


def _pick_twice_while_admission_waits(
    monkeypatch: pytest.MonkeyPatch, d: Any, *, away: str, back: str, back_as_bot: bool
) -> dict[str, str]:
    """While the message waits in fair admission: pick *away*, then *back* as the kind.

    The waiting turn has no provider, execution record or transcript yet, so only
    its pending registration says its frozen key is in use. Returns the key the
    turn froze (``frozen``) and the key the route lands on (``landed``).
    """
    from kiro_crew.shared_crew import turn_gate

    keys: dict[str, str] = {}

    async def _waits(**kw: Any) -> Any:
        keys["frozen"] = kw["session_key"]
        await pickers._apply_pick(d, _ROUTE, away, bot=False)
        await pickers._apply_pick(d, _ROUTE, back, bot=back_as_bot)
        keys["landed"] = d._session_key(_ROUTE)
        return False

    monkeypatch.setattr(turn_gate, "run_channel_turn", _waits)
    return keys


def test_a_bot_pick_does_not_land_on_a_template_turn_waiting_in_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, _client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=False))
    keys = _pick_twice_while_admission_waits(
        monkeypatch, d, away="other", back=_BOT, back_as_bot=True
    )

    asyncio.run(d.handle_message(_dm("hello")))

    assert d._bot_picks.get(_ROUTE) == _BOT
    assert keys["landed"] != keys["frozen"]
    # Released once the turn settles: nothing outlives it.
    assert not d._pending_turn_keys


def test_a_template_pick_does_not_land_on_a_bot_turn_waiting_in_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d, _client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=True))
    keys = _pick_twice_while_admission_waits(
        monkeypatch, d, away="other", back=_BOT, back_as_bot=False
    )

    asyncio.run(d.handle_message(_dm("hello")))

    assert d._bot_picks.get(_ROUTE) in (None, "")
    assert keys["landed"] != keys["frozen"]
    assert not d._pending_turn_keys


def test_a_pick_of_the_same_kind_returns_to_its_waiting_turns_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The pending hold is per kind: the template's own key stays the template's.
    d, _client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=False))
    keys = _pick_twice_while_admission_waits(
        monkeypatch, d, away="other", back=_BOT, back_as_bot=False
    )

    asyncio.run(d.handle_message(_dm("hello")))

    assert keys["landed"] == keys["frozen"]


# ── a turn that starts waiting during the pick's record lookup ──────────────


@pytest.mark.parametrize("as_bot", [True, False], ids=["bot-pick", "template-pick"])
def test_a_pick_does_not_land_on_a_turn_that_froze_its_key_during_the_lookup(
    monkeypatch: pytest.MonkeyPatch, as_bot: bool
) -> None:
    # Another member's message of the other kind freezes the destination key while
    # the pick awaits that key's records, so the records read fresh but the key
    # is held by the time the pick commits.
    d, _client = _kind_switch(monkeypatch, held=set(), bound={})
    asyncio.run(pickers._apply_pick(d, _ROUTE, "other", bot=False))
    contended = pickers._destination_key(d, _ROUTE, _BOT, bot=as_bot)

    def _freezes_during_lookup(key: str) -> str:
        if key == contended:
            d._pending_turn_keys[(key, not as_bot)] = 1
        return ""

    monkeypatch.setattr(turn_engine, "_bot_bound_store", _freezes_during_lookup)

    out = asyncio.run(pickers._apply_pick(d, _ROUTE, _BOT, bot=as_bot))

    assert out.startswith("✅")
    assert d._session_key(_ROUTE) != contended
