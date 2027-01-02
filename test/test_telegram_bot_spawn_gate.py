"""``/spawn <task>`` and ``/task run`` on a Bot-bound key are owner-only.

The subagent or task runs under the key's execution record, which is the Bot's
memory and workspace, so it needs the same owner check a turn and a steer on that
key pass (``turn_engine``, ``midturn``). A key no Bot bound, and the listings,
are not gated.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from _hot_reload_helpers import prime_live
from telegram_helpers import _dispatcher, _dm, _prime_live

from kiro_crew.telegram.dispatch import pickers, turn_engine

# These tests start runs; a new install starts with Task Runner off.
pytestmark = pytest.mark.usefixtures("task_runner_on")

_ROUTE = ("direct", "7")
_BOT = "home-bot"


def _said(client: Any) -> str:
    return "\n".join(str(m[0]) for m in client.sent)


def _gated(
    monkeypatch: pytest.MonkeyPatch, allowed: set[int], bound_store: str, *, owner: int = 0
) -> Any:
    prime_live("agent", default_agent="")
    d, _client, _sessions = _dispatcher(allowed)
    d.cfg.telegram.owner_user_id = owner
    _prime_live(d.cfg)
    monkeypatch.setattr(turn_engine, "_bot_bound_store", lambda key: bound_store)
    d.audits = []
    monkeypatch.setattr(
        pickers,
        "_audit_bot_refusal",
        lambda uid, op, bot: d.audits.append((uid, op, bot)),
    )
    manager = MagicMock(max_concurrent=2)
    manager.spawn.return_value = SimpleNamespace(id="s1")
    manager.running = []
    d.subagent_manager = manager
    runner = MagicMock(running=False)
    runner.start_background = AsyncMock()
    runner.status.return_value = {"running": False}
    d.task_runner = runner
    return d


def _spawn(d: Any, arg: str, user_id: int) -> None:
    """Send ``/spawn <arg>`` as *user_id*: through the message path, owner gate included."""
    asyncio.run(d.handle_message(_dm(f"/spawn {arg}", uid=str(user_id))))


def _task(d: Any, arg: str, user_id: int) -> None:
    asyncio.run(d.handle_message(_dm(f"/task {arg}", uid=str(user_id))))


def _spec(tmp_path: Path) -> str:
    spec = tmp_path / "plan.yaml"
    spec.write_text("steps: []", encoding="utf-8")
    return str(spec)


# ── a non-owner on a Bot-bound key ──────────────────────────────────────────


@pytest.mark.parametrize("uid", [7, 8])
def test_a_non_owner_cannot_spawn_on_a_bot_key(monkeypatch: pytest.MonkeyPatch, uid: int) -> None:
    # Two people on the allow-list and no owner named: neither is the owner.
    d = _gated(monkeypatch, {7, 8}, _BOT)

    _spawn(d, "read the notes", uid)

    d.subagent_manager.spawn.assert_not_called()
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(uid, "telegram.bot_spawn", _BOT)]


@pytest.mark.parametrize("arg", ["run {spec}", "{spec}"])
def test_a_non_owner_cannot_run_a_task_on_a_bot_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arg: str
) -> None:
    d = _gated(monkeypatch, {7, 8}, _BOT)

    _task(d, arg.format(spec=_spec(tmp_path)), 8)

    d.task_runner.start_background.assert_not_awaited()
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(8, "telegram.bot_task", _BOT)]


# ── the owner, and keys or arguments the gate does not cover ────────────────


def test_the_owner_still_spawns_on_a_bot_key(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _gated(monkeypatch, {7}, _BOT)

    _spawn(d, "read the notes", 7)

    assert d.subagent_manager.spawn.call_count == 1
    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


def test_the_owner_still_runs_a_task_on_a_bot_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    d = _gated(monkeypatch, {7}, _BOT)

    _task(d, f"run {_spec(tmp_path)}", 7)

    d.task_runner.start_background.assert_awaited_once()
    assert d.audits == []


def test_a_non_owner_spawns_on_a_template_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # No Bot binding on the key: the owner gate does not apply.
    d = _gated(monkeypatch, {7, 8}, "")

    _spawn(d, "read the notes", 8)
    _task(d, f"run {_spec(tmp_path)}", 8)

    assert d.subagent_manager.spawn.call_count == 1
    d.task_runner.start_background.assert_awaited_once()
    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


@pytest.mark.parametrize(
    "cmd, arg",
    [("spawn", "list"), ("spawn", "status"), ("task", "status"), ("task", "run status")],
)
def test_listings_are_not_owner_gated(monkeypatch: pytest.MonkeyPatch, cmd: str, arg: str) -> None:
    # A listing starts nothing on the key; who may read it is the DM gate's job.
    d = _gated(monkeypatch, {7, 8}, _BOT)

    (_spawn if cmd == "spawn" else _task)(d, arg, 8)

    assert d.audits == []
    assert pickers.BOT_OWNER_ONLY not in _said(d.client)


def test_the_gate_reads_the_key_the_work_runs_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # A resumed key is the one the subagent's record comes from, so it is the
    # one the owner gate asks about.
    from kiro_crew.telegram.dispatch import commands

    d = _gated(monkeypatch, {7, 8}, "")
    asked: list[str] = []

    def _bound(key: str) -> str:
        asked.append(key)
        return _BOT

    monkeypatch.setattr(turn_engine, "_bot_bound_store", _bound)

    target = asyncio.run(
        commands._authorize_bot_command(
            d, "spawn", "go", _ROUTE, 7, 8, resumed_key="dashboard:resumed", thread=None
        )
    )

    assert target is None
    assert asked == ["dashboard:resumed"]
    assert d.audits == [(8, "telegram.bot_spawn", _BOT)]


def test_a_handler_binds_a_bot_for_the_owner_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # The bind opens the Bot's memory, so it asks the owner question again: a
    # sender the gate let through on another target never reaches the Bot.
    d = _picked(monkeypatch, {7, 8}, uid="8")
    d.cfg.telegram.owner_user_id = 7
    _prime_live(d.cfg)
    route = ("direct", "8")

    asyncio.run(d._handle_spawn(route, 8, "read the notes", user_id=8))

    assert d.events == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(8, "telegram.bot_spawn", _BOT)]

    asyncio.run(d._handle_spawn(route, 8, "read the notes", user_id=7))

    assert [e[0] for e in d.events] == ["bind", "spawn"], d.events


@pytest.mark.parametrize("cmd", ["spawn", "task"])
def test_work_never_runs_on_a_target_the_gate_did_not_authorize(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmd: str
) -> None:
    # Authorized on the template key, the route then ran the Bot: the work is
    # refused, even for the owner, rather than bound to a conversation nobody
    # authorized.
    from kiro_crew.telegram.dispatch import commands

    d = _picked(monkeypatch, {7})
    route = ("direct", "7")
    d._bot_picks.set(route, "")
    authorized = commands._command_target(d, route, None)
    d._bot_picks.set(route, _BOT)

    if cmd == "spawn":
        asyncio.run(d._handle_spawn(route, 7, "go", user_id=7, target=authorized))
    else:
        asyncio.run(
            d._handle_task(7, f"run {_spec(tmp_path)}", route=route, user_id=7, target=authorized)
        )

    assert d.events == []
    assert commands.TARGET_CHANGED in _said(d.client)


# ── the message path hands the sender to the gate ───────────────────────────


@pytest.mark.parametrize(
    ("allowed", "uid", "spawned"), [({7}, "7", 1), ({7, 8}, "8", 0)], ids=["owner", "second"]
)
def test_spawn_from_a_message_is_gated_on_its_sender(
    monkeypatch: pytest.MonkeyPatch, allowed: set[int], uid: str, spawned: int
) -> None:
    # The owner is the one allow-listed person; with a second one, nobody is.
    d = _gated(monkeypatch, allowed, _BOT)

    asyncio.run(d.handle_message(_dm("/spawn read the notes", uid=uid)))

    assert d.subagent_manager.spawn.call_count == spawned
    assert (pickers.BOT_OWNER_ONLY in _said(d.client)) is (spawned == 0)


# ── telegram.owner_user_id names the owner beside a shared allow-list ──────


@pytest.mark.parametrize(("uid", "spawned"), [(7, 1), (8, 0)], ids=["named-owner", "second"])
def test_spawn_follows_owner_user_id(
    monkeypatch: pytest.MonkeyPatch, uid: int, spawned: int
) -> None:
    # The owner the approvals and /yolo honour may spawn on the Bot's key.
    d = _gated(monkeypatch, {7, 8}, _BOT, owner=7)

    _spawn(d, "read the notes", uid)

    assert d.subagent_manager.spawn.call_count == spawned
    assert d.audits == ([] if spawned else [(8, "telegram.bot_spawn", _BOT)])


@pytest.mark.parametrize(("uid", "ran"), [(7, True), (8, False)], ids=["named-owner", "second"])
def test_task_run_follows_owner_user_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, uid: int, ran: bool
) -> None:
    d = _gated(monkeypatch, {7, 8}, _BOT, owner=7)

    _task(d, f"run {_spec(tmp_path)}", uid)

    assert d.task_runner.start_background.await_count == (1 if ran else 0)
    assert d.audits == ([] if ran else [(8, "telegram.bot_task", _BOT)])


# ── a /bots pick binds the key before the work starts ───────────────────────


def _picked(monkeypatch: pytest.MonkeyPatch, allowed: set[int], *, uid: str = "7") -> Any:
    """A dispatcher whose sender's route runs Bot *_BOT*, its key not bound yet."""
    from kiro_crew.slack import channel_crew

    d = _gated(monkeypatch, allowed, "")
    route = ("direct", uid)
    d._agent_picks.set(route, _BOT)
    d._bot_picks.set(route, _BOT)
    monkeypatch.setattr(
        channel_crew,
        "resolve_channel_crew",
        lambda name: SimpleNamespace(kiro_agent="kiro", crew_agent=name, cwd="/w"),
    )
    d.events = []
    records: set[str] = set()

    async def _bind(key: str, bot: str, *_a: Any) -> None:
        d.events.append(("bind", key, bot))
        records.add(key)  # A named store publishes the key's record.

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _bind)
    monkeypatch.setattr(turn_engine, "_has_execution_record", lambda key: key in records)
    d.subagent_manager.spawn.side_effect = lambda *a, **k: (
        d.events.append(("spawn", k.get("parent_session_key", ""))) or SimpleNamespace(id="s1")
    )

    async def _start(*_a: Any, **_k: Any) -> None:
        d.events.append(("task", ""))

    d.task_runner.start_background = AsyncMock(side_effect=_start)
    return d


def test_spawn_binds_a_picked_bot_before_its_first_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _picked(monkeypatch, {7})

    asyncio.run(d.handle_message(_dm("/spawn read the notes")))

    kinds = [e[0] for e in d.events]
    assert kinds == ["bind", "spawn"], d.events
    # The key bound is the one the subagent reads its record from.
    assert d.events[0][1:] == (d.events[1][1], _BOT)
    assert d.events[1][1]
    assert d.audits == []


def test_task_run_binds_a_picked_bot_before_it_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    d = _picked(monkeypatch, {7})

    asyncio.run(d.handle_message(_dm(f"/task run {_spec(tmp_path)}")))

    assert [e[0] for e in d.events] == ["bind", "task"], d.events
    assert d.events[0][2] == _BOT


def test_a_failed_binding_refuses_the_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.memory_stores import UnknownMemoryStore

    d = _picked(monkeypatch, {7})

    async def _fail(*_a: Any) -> None:
        raise UnknownMemoryStore("🔒 store gone")

    monkeypatch.setattr(turn_engine, "bind_bot_memory", _fail)
    monkeypatch.setattr(turn_engine, "_record_bot_selection", _fail)

    asyncio.run(d.handle_message(_dm("/spawn read the notes")))

    d.subagent_manager.spawn.assert_not_called()
    assert "store gone" in _said(d.client)


@pytest.mark.parametrize("cmd", ["/spawn read the notes", "/task run {spec}"])
def test_a_non_owner_on_a_picked_unbound_route_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmd: str
) -> None:
    # Two people allow-listed and owner 7 named: 8's own route picked the Bot
    # (before the owner changed, say) and nothing has bound its key yet.
    d = _picked(monkeypatch, {7, 8}, uid="8")
    d.cfg.telegram.owner_user_id = 7
    _prime_live(d.cfg)

    asyncio.run(d.handle_message(_dm(cmd.format(spec=_spec(tmp_path)), uid="8")))

    assert d.events == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    op = "telegram.bot_spawn" if "spawn" in cmd else "telegram.bot_task"
    assert d.audits == [(8, op, _BOT)]


def test_a_template_pick_binds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    d = _picked(monkeypatch, {7, 8}, uid="8")
    d._bot_picks.set(("direct", "8"), "")  # The same name, picked with /agent.

    asyncio.run(d.handle_message(_dm("/spawn read the notes", uid="8")))

    assert [e[0] for e in d.events] == ["spawn"]
    assert d.audits == []


# ── the owner's pick moving the route during the gate's record lookup ──────


def _racing(monkeypatch: pytest.MonkeyPatch, flip: Any) -> Any:
    """Member 8 on a template route; *flip* runs while the gate reads a record."""
    d = _picked(monkeypatch, {7, 8}, uid="8")
    d.cfg.telegram.owner_user_id = 7
    _prime_live(d.cfg)
    route = ("direct", "8")
    d._bot_picks.set(route, "")  # A template conversation when the command arrives.
    d.lookups = []

    def _bound(key: str) -> str:
        d.lookups.append(key)
        flip(d, route)
        return ""  # The template key the lookup was asked about has no Bot.

    monkeypatch.setattr(turn_engine, "_bot_bound_store", _bound)
    return d


def _owner_picks_the_bot(d: Any, route: tuple[str, str]) -> None:
    d._agent_picks.set(route, _BOT)
    d._bot_picks.set(route, _BOT)


@pytest.mark.parametrize(
    ("cmd", "op"),
    [
        ("/spawn read the notes", "telegram.bot_spawn"),
        ("/task run {spec}", "telegram.bot_task"),
        ("/compact", "telegram.bot_cmd_compact"),
    ],
)
def test_a_bot_picked_during_the_lookup_is_authorized_afresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmd: str, op: str
) -> None:
    # The owner selects the Bot while the gate awaits the template key's record.
    # The gate reads the target again, finds the Bot, and refuses: nothing binds
    # the Bot and no work starts on its key.
    d = _racing(monkeypatch, _owner_picks_the_bot)

    asyncio.run(d.handle_message(_dm(cmd.format(spec=_spec(tmp_path)), uid="8")))

    assert len(d.lookups) == 1
    assert d.events == []
    d.subagent_manager.spawn.assert_not_called()
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert d.audits == [(8, op, _BOT)]


def test_a_target_that_keeps_moving_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each lookup finds the route moved again: the gate never authorizes a target
    # it could not read twice the same, and refuses once its reads run out.
    from kiro_crew.telegram.dispatch import commands

    moves = iter(range(100))

    def _repick(d: Any, route: tuple[str, str]) -> None:
        d._agent_picks.set(route, f"template-{next(moves)}")

    d = _racing(monkeypatch, _repick)

    asyncio.run(d.handle_message(_dm("/spawn read the notes", uid="8")))

    assert len(d.lookups) == commands._AUTHORIZE_ATTEMPTS
    assert d.events == []
    assert pickers.BOT_OWNER_ONLY in _said(d.client)
    assert [a[:2] for a in d.audits] == [(8, "telegram.bot_spawn")]


def test_a_template_route_that_stays_put_still_spawns(monkeypatch: pytest.MonkeyPatch) -> None:
    # The re-read costs a template conversation nothing: it spawns on its own key.
    d = _racing(monkeypatch, lambda d, route: None)

    asyncio.run(d.handle_message(_dm("/spawn read the notes", uid="8")))

    assert [e[0] for e in d.events] == ["spawn"]
    assert d.events[0][1] == d._session_key(("direct", "8"))
    assert d.audits == []


@pytest.mark.parametrize("cmd", ["spawn", "task"])
def test_a_picked_bot_that_does_not_resolve_refuses_the_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmd: str
) -> None:
    # The Bot picked with /bots is deleted or renamed before its first turn: the
    # work is refused, as the turn is, rather than run on Global memory.
    from kiro_crew.slack import channel_crew

    d = _picked(monkeypatch, {7})
    monkeypatch.setattr(channel_crew, "resolve_channel_crew", lambda name: None)

    if cmd == "spawn":
        asyncio.run(d.handle_message(_dm("/spawn read the notes")))
    else:
        asyncio.run(d.handle_message(_dm(f"/task run {_spec(tmp_path)}")))

    assert d.events == []
    d.subagent_manager.spawn.assert_not_called()
    d.task_runner.start_background.assert_not_awaited()
    assert pickers.BOT_GONE in _said(d.client)
