"""A resource wake through the Event service keeps today's rights.

A wake that shows only the URI follows the chat's mode when the turn that subscribed did;
one that holds the server's own text never does, whatever its grant says.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.channel_host import wake_rights
from kiro_crew.dashboard import resource_event_sink as sink
from kiro_crew.dashboard.handlers.automation import _running_slots as _REAL_RUNNING_SLOTS
from kiro_crew.events.api import TYPE_MATCH
from kiro_crew.portable_events.api import Fault
from kiro_crew.scheduling.chat_wakes import Conversation

CHAT = Conversation("chat-1-abc", "chat-1-abc", "2026-12-26T06:00:00Z")


@pytest.fixture(autouse=True)
def _key(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(wake_rights, "_key", lambda label: b"k" * 32 + label)


def _row(grant: str) -> dict[str, Any]:
    return {
        "id": "rs1",
        "to": CHAT.inbox,
        "grant": grant,
        "source": {"kind": "resource", "server": "files", "uri": "file:///a"},
    }


def _grant(*, follows: wake_rights.Follows, instruction: str = "look again") -> str:
    said = sink._said("files", "rs1", "file:///a", instruction)
    return wake_rights.sign_grant(CHAT.inbox, "rs1", said, follows=follows)


def _text(instruction: str = "look again", *, changed: bool = False) -> str:
    return sink.uri_only_texts("files", "rs1", "file:///a", instruction)[int(changed)]


def _event(
    row: dict[str, Any], *, server_text: bool, instruction: str = "look again", text: str = ""
) -> dict:
    payload = {"uri": "file:///a", "kind": "updated", "server_text": server_text}
    text = text or (_text(instruction) if not server_text else "[Resource update] new words")
    return sink.signed_event(row, "1", text, payload, 1_800_000_000.0, instruction)


def test_a_uri_only_wake_follows_the_chat_when_its_setter_did() -> None:
    event = _event(_row(_grant(follows=True)), server_text=False)
    assert event["type"] == TYPE_MATCH
    assert event["id"] == "evt_rs1_1"
    assert event["data"]["coalesce"] == "sub:rs1"
    assert wake_rights.event_follows(CHAT.inbox, event) is True
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is True


def test_a_wake_with_the_servers_text_never_follows_the_chat() -> None:
    event = _event(_row(_grant(follows=True)), server_text=True)
    assert wake_rights.event_follows(CHAT.inbox, event) is False
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, event) is False


@pytest.mark.parametrize("grant", ["", "other", "w1:1:00"])
def test_a_missing_or_wrong_grant_gives_no_right(grant: str) -> None:
    event = _event(_row(grant), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, event) is False


def test_a_grant_for_another_instruction_or_a_setter_that_did_not_follow_gives_no_right() -> None:
    changed = _event(_row(_grant(follows=True, instruction="old")), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, changed) is False
    no = _event(_row(_grant(follows=False)), server_text=False)
    assert wake_rights.event_follows(CHAT.inbox, no) is False


def test_the_grant_covers_each_whole_uri_only_text_and_no_other() -> None:
    row = _row(_grant(follows=True))
    may = _event(row, server_text=False, text=_text(changed=True))
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, may) is True
    other = _event(row, server_text=False, text=_text() + " and more")
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, other) is False


def test_the_same_wake_is_the_same_bytes() -> None:
    row = _row(_grant(follows=True))
    assert _event(row, server_text=False) == _event(row, server_text=False)


@pytest.mark.asyncio
async def test_the_chat_inbox_sends_only_to_a_conversation_and_waits_for_the_wakes() -> None:
    inbox = sink.ChatInbox(lambda: None)
    with pytest.raises(Fault) as gone:
        await inbox("not-a-chat", {})
    assert gone.value.code == "forbidden"
    with pytest.raises(Fault) as starting:
        await inbox(CHAT.inbox, {})
    assert starting.value.code == "unavailable"
    with pytest.raises(RuntimeError):
        inbox.send(address=CHAT.inbox, event={})


def _turn(
    *, key: str = "x", follows: wake_rights.Follows = True
) -> tuple[Any, Any, wake_rights.Follows]:
    """A running turn of the tab *key*: its slot, its task and the setter's right."""
    from types import SimpleNamespace

    task = SimpleNamespace(done=lambda: False)
    return SimpleNamespace(key=key, task=task, follows=follows), task, follows


def _state() -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda _key: object()))


@pytest.fixture
def _saved(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """The chat is saved; each open-call lookup is recorded and says yes for one text."""
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    asked: list[tuple[str, dict]] = []
    tabs: list[Any] = [object()]

    def take(
        provider: Any, tool: str, args: dict, *, exact: bool = False, request_id: str = ""
    ) -> bool:
        assert exact is True
        asked.append((tool, args))
        return args.get("instruction") == "the one the turn asked for"

    async def conversation(*_a: Any) -> Conversation:
        return CHAT

    monkeypatch.setattr(wake_rights, "setter_follows", lambda slot: slot.follows)
    monkeypatch.setattr(automation, "_conversation", conversation)
    monkeypatch.setattr(open_calls, "take_open_call", take)
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 1)  # one look unless a test waits
    monkeypatch.setattr(automation, "_running_slots", lambda *_a: tabs)  # one running tab
    monkeypatch.setattr(automation, "_OPEN_CALL_LOOK_SECS", 0)
    return asked


@pytest.mark.asyncio
async def test_the_grant_asks_the_open_call_for_every_argument_it_signs(
    _saved: list[tuple[str, dict]],
) -> None:
    follows = []
    for instruction in ("another instruction", "the one the turn asked for"):
        sign, refused = await sink.bind_for_call(
            _state(), _turn(), "dashboard:x", "files", "file:///a", instruction
        )
        assert sign is not None and refused == ""
        said = sink._said("files", "rs1", "file:///a", instruction)
        to, grant = await sign("rs1")
        assert to == CHAT.inbox  # the address goes with the right, in the same write
        follows.append(wake_rights.grant_follows(grant, CHAT.inbox, "rs1", said))
    assert _saved == [
        ("resource_subscribe", {"server": "files", "uri": "file:///a", "instruction": i})
        for i in ("another instruction", "the one the turn asked for")
    ]
    assert follows == [False, True]


@pytest.mark.asyncio
async def test_an_explicit_steer_choice_is_part_of_the_call_the_grant_asks_for(
    _saved: list[tuple[str, dict]],
) -> None:
    instruction = "the one the turn asked for"
    sign, _ = await sink.bind_for_call(
        _state(), _turn(), "dashboard:x", "files", "file:///a", instruction, False
    )
    assert sign is not None
    # The open call is exactly what the model sent, ``steer: false`` included.
    assert _saved == [
        (
            "resource_subscribe",
            {"server": "files", "uri": "file:///a", "instruction": instruction, "steer": False},
        )
    ]
    said = sink._said("files", "rs1", "file:///a", instruction)
    _to, grant = await sign("rs1")
    assert wake_rights.grant_follows(grant, CHAT.inbox, "rs1", said) is True


@pytest.mark.asyncio
async def test_a_turn_stopped_before_the_commit_lends_no_right(
    _saved: list[tuple[str, dict]],
) -> None:
    """The setter's right is the one it had at the call, and only while that turn runs:
    the signer is asked under the holder's lock, and a stopped turn gets an empty grant."""
    slot, task, follows = _turn()
    sign, _ = await sink.bind_for_call(
        _state(),
        (slot, task, follows),
        "dashboard:x",
        "files",
        "file:///a",
        "the one the turn asked for",
    )
    assert sign is not None
    task.done = lambda: True  # stopped while the subscribe waited for the server
    assert await sign("rs1") == (CHAT.inbox, "")
    task.done = lambda: False
    slot.task = object()  # the tab runs a later turn now
    assert await sign("rs1") == (CHAT.inbox, "")


@pytest.mark.asyncio
async def test_a_setter_that_did_not_follow_the_chat_signs_no_right(
    _saved: list[tuple[str, dict]],
) -> None:
    sign, _ = await sink.bind_for_call(
        _state(),
        _turn(follows=False),
        "dashboard:x",
        "files",
        "file:///a",
        "the one the turn asked for",
    )
    assert sign is not None and await sign("rs1") == (CHAT.inbox, "")


@pytest.mark.asyncio
async def test_a_frame_that_comes_after_the_request_still_gives_the_right(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The harness's frame of the call may be read a moment after the call is here: the
    bounded look-again of ``automation._is_its_call``, while the same turn runs."""
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 5)
    looks: list[int] = []

    def late(provider: Any, tool: str, args: dict, *, exact: bool = False, **_: Any) -> bool:
        looks.append(1)
        return len(looks) == 3  # here on the third look

    monkeypatch.setattr(open_calls, "take_open_call", late)
    instruction = "the one the turn asked for"
    sign, _ = await sink.bind_for_call(
        _state(), _turn(), "dashboard:x", "files", "file:///a", instruction
    )
    assert sign is not None
    _to, grant = await sign("rs1")
    said = sink._said("files", "rs1", "file:///a", instruction)
    assert wake_rights.grant_follows(grant, CHAT.inbox, "rs1", said) is True
    assert len(looks) == 3


@pytest.mark.asyncio
async def test_no_frame_is_taken_once_another_tab_of_the_session_runs(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second tab that starts a turn during the look may own the frame: none is taken."""
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 5)
    running: list[Any] = [object()]
    monkeypatch.setattr(automation, "_running_slots", lambda *_a: running)
    looks: list[int] = []

    def second_tab_starts(
        provider: Any, tool: str, args: dict, *, exact: bool = False, **_: Any
    ) -> bool:
        looks.append(1)
        running.append(object())
        return False

    monkeypatch.setattr(open_calls, "take_open_call", second_tab_starts)
    sign, _ = await sink.bind_for_call(_state(), _turn(), "dashboard:x", "files", "file:///a", "go")
    assert sign is not None and await sign("rs1") == (CHAT.inbox, "")
    assert looks == [1]


@pytest.mark.asyncio
async def test_no_frame_is_taken_once_the_calling_turn_has_ended(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frame a later look would find belongs to a later turn: none is taken."""
    from kiro_crew.agent_sdk import open_calls
    from kiro_crew.dashboard.handlers import automation

    monkeypatch.setattr(automation, "_OPEN_CALL_LOOKS", 5)
    slot, task, follows = _turn()
    looks: list[int] = []

    def ends_after_one_look(
        provider: Any, tool: str, args: dict, *, exact: bool = False, **_: Any
    ) -> bool:
        looks.append(1)
        task.done = lambda: True  # the turn ends before the frame is read
        return False

    monkeypatch.setattr(open_calls, "take_open_call", ends_after_one_look)
    sign, _ = await sink.bind_for_call(
        _state(), (slot, task, follows), "dashboard:x", "files", "file:///a", "go"
    )
    assert sign is not None and await sign("rs1") == (CHAT.inbox, "")
    assert looks == [1]


@pytest.mark.asyncio
async def test_only_the_sessions_own_chat_may_subscribe(
    _saved: list[tuple[str, dict]],
) -> None:
    """Pair subscribe from another tab: refused before anything is written, and told
    which chat to use."""
    sign, refused = await sink.bind_for_call(
        _state(), _turn(key="workflow-run-1"), "dashboard:x", "files", "file:///a", "go"
    )
    assert sign is None
    assert "'x'" in refused and "subscribe from that chat" in refused
    assert _saved == []


@pytest.mark.asyncio
async def test_a_call_from_outside_a_turn_stores_the_own_chat_s_address_and_no_right(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No turn runs: the own chat, when open on this session, gives the address (saved
    first if need be); no right. With no such chat, refused in plain words."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_utils

    monkeypatch.setattr(chat_utils, "effective_session_key", lambda s: s.session_key)
    own = SimpleNamespace(key="x", is_closing=False, session_key="dashboard:x", task=None)
    state = _state()
    state.get_slot = lambda key: own if key == "x" else None
    bind, refused = await sink.bind_for_call(state, None, "dashboard:x", "files", "file:///a", "go")
    assert bind is not None and refused == ""
    assert await bind("rs1") == (CHAT.inbox, "")
    assert _saved == []  # no right is asked for
    for closed in (None, SimpleNamespace(key="x", is_closing=True, session_key="dashboard:x")):
        state.get_slot = lambda key, c=closed: c
        bind, refused = await sink.bind_for_call(
            state, None, "dashboard:x", "files", "file:///a", "go"
        )
        assert bind is None and "is not open" in refused and "'x'" in refused


@pytest.mark.asyncio
async def test_a_chat_that_cannot_be_saved_is_refused(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import automation

    async def unsaved(*_a: Any) -> None:
        return None

    monkeypatch.setattr(automation, "_conversation", unsaved)
    bind, refused = await sink.bind_for_call(
        _state(), _turn(), "dashboard:x", "files", "file:///a", "go"
    )
    assert bind is None and "could not be saved" in refused


def _slot(key: str, session_key: str = "dashboard:x") -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        key=key, turn_running=True, running=True, task=object(), session_key=session_key
    )


@pytest.mark.asyncio
async def test_a_call_while_two_tabs_of_the_session_run_is_refused(
    _saved: list[tuple[str, dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller could be the result tab: refused, as another tab is, not let through."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_utils
    from kiro_crew.dashboard.handlers import automation

    monkeypatch.setattr(automation, "_running_slots", _REAL_RUNNING_SLOTS)
    monkeypatch.setattr(chat_utils, "effective_session_key", lambda s: s.session_key)
    monkeypatch.setattr(wake_rights, "setter_follows", lambda _slot: True)
    both = SimpleNamespace(_slots={"x": _slot("x"), "workflow-1": _slot("workflow-1")})
    turn = sink.calling_turn(both, "dashboard:x")
    assert turn is not None and turn[0] is None
    sign, refused = await sink.bind_for_call(
        _state(), turn, "dashboard:x", "files", "file:///a", "go"
    )
    assert sign is None and "subscribe from that chat" in refused
    alone = SimpleNamespace(_slots={"x": _slot("x"), "y": _slot("y", "dashboard:y")})
    found = sink.calling_turn(alone, "dashboard:x")
    assert found is not None and found[0].key == "x" and found[2] is True
    assert sink.calling_turn(SimpleNamespace(_slots={}), "dashboard:x") is None


@pytest.mark.asyncio
async def test_a_listed_senders_subscribe_signs_that_right_and_no_more(
    _saved: list[tuple[str, dict]],
) -> None:
    """A listed channel sender's turn passes on what it takes itself, not the chat's mode."""
    instruction = "the one the turn asked for"
    sign, _refused = await sink.bind_for_call(
        _state(),
        _turn(follows=wake_rights.LISTED),
        "dashboard:x",
        "files",
        "file:///a",
        instruction,
    )
    assert sign is not None
    _to, grant = await sign("rs1")
    said = sink._said("files", "rs1", "file:///a", instruction)
    assert wake_rights.grant_follows(grant, CHAT.inbox, "rs1", said) == wake_rights.LISTED


@pytest.mark.asyncio
@pytest.mark.parametrize("follows", [True, wake_rights.LISTED])
@pytest.mark.parametrize("during_the_signature", [True, False])
async def test_text_that_enters_the_turn_before_the_commit_ends_the_right(
    _saved: list[tuple[str, dict]],
    monkeypatch: pytest.MonkeyPatch,
    follows: wake_rights.Follows,
    during_the_signature: bool,
) -> None:
    """The turn goes on, and the subscription is kept with no right."""
    turn = _turn(follows=follows)
    sign, _refused = await sink.bind_for_call(
        _state(), turn, "dashboard:x", "files", "file:///a", "the one the turn asked for"
    )
    assert sign is not None
    real = wake_rights.sign_grant

    def steered(*args: Any, **kwargs: Any) -> str:
        turn[0].follows = False
        return real(*args, **kwargs)

    if during_the_signature:
        monkeypatch.setattr(wake_rights, "sign_grant", steered)
    else:
        turn[0].follows = False
    assert await sign("rs1") == (CHAT.inbox, "")


def test_a_listed_senders_uri_only_wake_is_a_listed_one() -> None:
    uri_only = _event(_row(_grant(follows=wake_rights.LISTED)), server_text=False)
    assert wake_rights.runs_as_listed(CHAT.inbox, uri_only) is True
    assert wake_rights.runs_in_chat_mode(CHAT.inbox, uri_only) is False
    servers = _event(_row(_grant(follows=wake_rights.LISTED)), server_text=True)
    assert wake_rights.runs_as_listed(CHAT.inbox, servers) is False
