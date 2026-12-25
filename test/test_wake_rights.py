"""Which rights a wake has: what is signed, and what a real chat turn it starts may do."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from test_trust_yolo_rule_table import (
    _LOOP,
    _PEER,
    _TYPED,
    CHMOD,
    MKFS,
    Kind,
    chat_of,
    shell,
)

from kiro_crew.channel_host import wake_rights
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import deny_override
from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import reset_context, set_context
from kiro_crew.platform.governance import parse_policy, sanitize_agent_config_governance

__all__ = ["chat_of"]

pytestmark = pytest.mark.usefixtures("key")

CHAT = "dashboard:case"
#: A chat whose turns are opened only as each test says.
CHAT_KIND = Kind("chat", {})
DUE = 1_800_000_000.0


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wake_rights, "_key", lambda: b"k" * 32)


def wake(**changed: Any) -> dict[str, Any]:
    event = wake_rights.wake_event(CHAT, "w1", DUE, "check the build", follows=True)
    data = {**event["data"], **{k: v for k, v in changed.items() if k not in ("id", "type")}}
    return {**event, **{k: v for k, v in changed.items() if k in ("id", "type")}, "data": data}


def test_a_signed_wake_follows() -> None:
    assert wake_rights.wake_follows(CHAT, wake(), DUE) is True


@pytest.mark.parametrize(
    "changed",
    [
        {"text": "delete the build"},
        {"text": None},
        {"id": "w2"},
        {"type": "deploy.done"},
        {"mac": None},
        {"mac": "0" * 64},
        {"mac": "雪"},
        {"follows": "yes"},
        {"history": "dashboard:other"},
        {"history": None},
        {"tab": "another"},
        {"tab": None},
        {"born": "2001-01-01"},
        {"born": None},
    ],
)
def test_a_changed_wake_does_not_follow(changed: dict[str, Any]) -> None:
    assert wake_rights.wake_follows(CHAT, wake(**changed), DUE) is None


@pytest.mark.parametrize("due", [DUE + 1, None, True, "soon"])
def test_a_wake_with_another_time_does_not_follow(due: Any) -> None:
    assert wake_rights.wake_follows(CHAT, wake(), due) is None


def test_a_wake_moved_to_another_chat_does_not_follow() -> None:
    assert wake_rights.wake_follows("dashboard:other", wake(), DUE) is None


def test_a_no_cannot_be_turned_into_a_yes() -> None:
    event = wake_rights.wake_event(CHAT, "w1", DUE, "text", follows=False)
    assert wake_rights.wake_follows(CHAT, event, DUE) is False
    event["data"]["follows"] = True
    assert wake_rights.wake_follows(CHAT, event, DUE) is None


def test_with_no_key_on_disk_nothing_follows(monkeypatch: pytest.MonkeyPatch) -> None:
    signed = wake()
    monkeypatch.setattr(wake_rights, "_key", lambda: None)
    assert wake_rights.wake_follows(CHAT, signed, DUE) is None
    made = wake_rights.wake_event(CHAT, "w1", DUE, "text", follows=True)
    assert made["data"] == {"text": "text", "follows": False, "history": "", "tab": "", "born": ""}


# -- a real chat turn for each row ------------------------------------------

#: What each production caller opens the setting turn with.
_CARD = {"_card_origin": True}
_APP = {"_turn_actor": "app"}
_OTHER_USER = {"_directive_user_origin": True}
_LISTED = {**_PEER, "_outside_text": True}

#: What the delivery of a wake opens its turn with (``test_wakes`` holds it to this), by
#: whether the signed answer is a yes.
DELIVERED: dict[bool, dict[str, Any]] = {
    True: {"_sound_automation": True, "_live_sender_key": "", "_outside_text": False},
    False: {"_sound_automation": True, "_card_origin": True},
}

# Who set it, whether the Shared Crew preview was on then and is on now, and whether the
# wake's command runs with no card in a chat with Trust on.
ROWS = [
    ("owner", _TYPED, False, False, True),
    ("owner", _TYPED, True, False, True),
    ("owner", _TYPED, False, True, True),
    ("the crew's own work", _PEER, False, False, True),
    ("the crew's own work", _PEER, True, False, False),
    ("a wake", _LOOP, False, False, True),
    ("card or inbox", _CARD, False, False, False),
    ("card or inbox", _CARD, True, False, False),
    ("card or inbox", _CARD, True, True, False),
    ("the crew's own work", _PEER, True, True, False),
    ("app", _APP, False, False, False),
    ("app", _APP, True, False, False),
    ("another person", _OTHER_USER, False, False, False),
    ("another person", _OTHER_USER, True, False, False),
    ("another person", _OTHER_USER, True, True, False),
    ("listed channel sender", _LISTED, False, False, False),
    ("listed channel sender", _LISTED, True, False, False),
]


def _ids(row: tuple[Any, ...]) -> str:
    return f"{row[0]}, preview {'on' if row[2] else 'off'} then {'on' if row[3] else 'off'}"


async def _set_and_fire(chat: Any, monkeypatch: Any, setter: dict, then: bool, now: bool) -> None:
    """One turn sets a wake. Its delivery then opens another, which calls a shell."""
    signed: list[dict[str, Any]] = []

    def set_wake() -> None:
        follows = wake_rights.setter_follows(chat.slot)
        signed.append(wake_rights.wake_event(CHAT, "w1", DUE, "go", follows=follows))

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: not then)
    await chat.turn(set_wake, **setter)
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: not now)
    follows = wake_rights.wake_follows(CHAT, signed[0], DUE)
    await chat.turn(shell(1, "ls"), answers={"req-1": "rejected"}, **DELIVERED[follows is True])


@pytest.mark.parametrize("row", ROWS, ids=_ids)
@pytest.mark.asyncio
async def test_a_wake_has_no_right_its_setter_lacked(
    chat_of: Any, monkeypatch: Any, row: tuple[str, dict[str, Any], bool, bool, bool]  # noqa: F811
) -> None:
    _, setter, then, now, runs = row
    chat = chat_of(CHAT_KIND, "trust")
    await _set_and_fire(chat, monkeypatch, setter, then, now)
    assert (chat.approved == ["req-1"], "req-1" in chat.cards) == (runs, not runs)


@pytest.mark.parametrize("before,after", [(True, False), (False, True)])
@pytest.mark.asyncio
async def test_the_mode_when_the_wake_comes_is_the_one_that_counts(
    chat_of: Any, monkeypatch: Any, before: bool, after: bool  # noqa: F811
) -> None:
    chat = chat_of(CHAT_KIND, "trust")
    chat.slot._trust = before
    event = wake_rights.wake_event(CHAT, "w1", DUE, "go", follows=True)
    assert wake_rights.wake_follows(CHAT, event, DUE)
    chat.slot._trust = after
    await chat.turn(shell(1, "ls"), answers={"req-1": "rejected"}, **DELIVERED[True])
    assert (chat.approved == ["req-1"], "req-1" in chat.cards) == (after, not after)


async def _answer(chat: Any, number: int, command: str, **opener: Any) -> str:
    """What became of the turn's one command: run, a card, or a refusal with none."""
    request = f"req-{number}"
    await chat.turn(shell(number, command), answers={request: "rejected"}, **opener)
    if request in chat.cards:
        return "card"
    return "ran" if request in chat.approved else "refused"


@pytest.mark.parametrize("command", ["ls", CHMOD, MKFS], ids=["plain", "deny rule", "held rule"])
@pytest.mark.parametrize("mode", ["normal", "trust", "yolo"])
@pytest.mark.parametrize("preview", [False, True], ids=["preview off", "preview on"])
@pytest.mark.asyncio
async def test_a_wake_gets_the_answer_of_any_other_background_turn(
    chat_of: Any, monkeypatch: Any, preview: bool, mode: str, command: str  # noqa: F811
) -> None:
    """One rule for all of them. A wake with a no gets the untrusted turn's answer."""
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: not preview)
    chat = chat_of(CHAT_KIND, mode)
    background = await _answer(chat, 1, command, **_LOOP)
    assert await _answer(chat, 2, command, **DELIVERED[True]) == background
    untrusted = await _answer(chat, 3, command, **_CARD)
    assert await _answer(chat, 4, command, **DELIVERED[False]) == untrusted
    assert untrusted != "ran"
    if command == "ls":
        assert background == ("card" if mode == "normal" else "ran")


@pytest.mark.parametrize("denied", [True, False])
def test_a_policy_that_names_the_tool_refuses_to_set_a_wake(
    request: pytest.FixtureRequest, denied: bool
) -> None:
    """Also when the user approves every tool and the agent's own spec pre-allows this one."""
    ref = "@kirocrew-core/wake_me"
    policy = {
        "version": 1,
        "boot": {"fail_closed": True},
        "mcp": {"mode": "deny", "deny": [ref if denied else "@crew-inbox"]},
    }
    base = build_default_context(KiroCrewConfig.load())
    request.addfinalizer(reset_context)
    set_context(dataclasses.replace(base, governance=parse_policy(policy)))
    result = HookManager(HooksConfig(auto_approve_tools=["*"])).on_tool_call(
        f"Running: {ref}",
        session_key=CHAT,
        mcp_server_name="kirocrew-core",
        mcp_tool_name="wake_me",
        mcp_identity_trusted=True,
        raw_params={"action": "set", "text": "go", "in_seconds": 60},
    )
    assert (result.action == TOOL_DENY, result.tier == "governance") == (denied, denied)
    # A pre-allowed tool raises no request for the gate to judge, so the grant goes.
    spec: dict[str, Any] = {"allowedTools": [ref]}
    sanitize_agent_config_governance(spec)
    assert spec["allowedTools"] == ([] if denied else [ref])
