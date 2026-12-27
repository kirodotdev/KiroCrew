"""A Slack reconnect during a button's or a form's work loses nothing.

``slack/reconnect.py`` clears the gateway's client, then publishes a new one or, when the
workspace refuses the reconnect, none. Each handler here waits for something between its
check of the client and its use of it, and the reconnect starts inside that wait. The
handler waits for it to finish: what it sends goes out once on the new client, and the turn
it starts gets that client. After a refusal it sends nothing and starts no turn. The client
the reconnect retired is never used again.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.slack import interactions as ix
from kiro_crew.slack import reconnect as rc
from kiro_crew.slack.code_channels import routing
from kiro_crew.slack.format import (
    LINK_DASHBOARD_ACTION,
    OPTIONS_ACTION_PREFIX,
    OPTIONS_SEVERAL_BLOCK,
    OPTIONS_SEVERAL_INPUT,
)
from kiro_crew.slack.handler import _review_drafts, _review_drafts_get, _review_drafts_set
from kiro_crew.slack.outbound import claim_options_answer
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import LoopHop, await_until

DRAFT = "C1|t1|abc"
SENDS = (
    "delete_message",
    "fetch_thread_replies",
    "open_dm",
    "post_blocks",
    "post_ephemeral",
    "post_message",
    "set_thread_status",
    "update_message",
    "views_update",
)


def _client() -> MagicMock:
    client = MagicMock()
    for name in SENDS:
        setattr(client, name, AsyncMock(return_value="ts1"))
    client.open_dm.return_value = "D1"
    client.fetch_thread_replies.return_value = []
    return client


def _sent(client: MagicMock) -> list[str]:
    """The sends *client* was asked for, in order."""
    return [c[0] for c in client.mock_calls if c[0] in SENDS]


@pytest.fixture
def orch(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[MagicMock]:
    """A gateway double with one connected client; every caller is the owner."""
    o = MagicMock()
    o.slack = _client()
    o._slack_reconnecting = False
    o._handler_tasks = set()
    o._session_tasks = {}
    o._pending_queue = {}
    o._tracking_channels = set()
    o._allowed_users = set()
    o.sessions.dequeue = MagicMock(return_value=None)
    o.sessions.get_slack_link = MagicMock(return_value=("", ""))
    o.dashboard_state = None
    monkeypatch.setattr(ix, "_orch", o)
    monkeypatch.setattr(ix, "is_allowed_user", lambda uid: True)
    monkeypatch.setattr(ix, "is_owner", lambda uid: True)
    monkeypatch.setattr("kiro_crew.slack.handler.is_owner", lambda uid: True)
    monkeypatch.setattr(ix, "channel_inbound_permitted", AsyncMock(return_value=True))
    monkeypatch.setattr(ix, "_resume_locks", {})
    monkeypatch.setattr("kiro_crew.config.loader.data_home", lambda: tmp_path)
    _review_drafts.clear()
    yield o
    _review_drafts.clear()


class Reconnect:
    """A reconnect that clears the client when it begins and publishes *new* when it ends.

    ``None`` for *new* is a refused reconnect. It ends once the handler waits for it, or
    once the handler is done without having waited.
    """

    def __init__(self, orch: MagicMock, monkeypatch: pytest.MonkeyPatch, new: Any) -> None:
        self.orch, self.old, self.new = orch, orch.slack, new
        self.end, self.waited = asyncio.Event(), asyncio.Event()
        wait = rc.wait_for_reconnect

        async def noted(orch: Any) -> None:
            if rc.reconnect_in_progress(orch):
                self.waited.set()
            await wait(orch)

        monkeypatch.setattr(rc, "wait_for_reconnect", noted)

    def begin(self) -> None:
        self.orch.slack = None
        self.orch._slack_reconnecting = True
        self.orch._slack_reconnect_task = asyncio.create_task(self._finish())

    async def _finish(self) -> None:
        await self.end.wait()
        self.orch.slack = self.new
        self.orch._slack_reconnecting = False

    def begin_in(self, send: str, error: Exception | None = None) -> None:
        """Begin inside the old client's *send*, which then answers or raises *error*."""
        answer = getattr(self.old, send).return_value

        async def closing(*args: Any, **kwargs: Any) -> Any:
            if not self.orch._slack_reconnecting and self.orch.slack is self.old:
                self.begin()
            if error is not None:
                raise error
            return answer

        getattr(self.old, send).side_effect = closing

    async def through(self, work: Awaitable[None]) -> None:
        """Run *work* and the turns it started, with the reconnect ending inside it."""
        task, waited = asyncio.ensure_future(work), asyncio.create_task(self.waited.wait())
        await asyncio.wait({task, waited}, return_when=asyncio.FIRST_COMPLETED)
        waited.cancel()
        self.end.set()
        await await_until(task, what="the handler")
        await await_until(self.orch._slack_reconnect_task, what="the reconnect")
        while tasks := [t for t in self.orch._handler_tasks if not t.done()]:
            await await_until(asyncio.gather(*tasks), what="the handler's background tasks")


NEW_OR_REFUSED = pytest.mark.parametrize("published", [True, False], ids=["new", "refused"])


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    run = AsyncMock()
    monkeypatch.setattr(ix, "handle_message", run)
    return run


# One runner per handler: a press or a submit as Slack sends it.


def _submit(block: str, field: str, text: str) -> dict:
    values = {block: {field: {"value": text}}}
    view = {"private_metadata": DRAFT, "state": {"values": values}}
    return {"user": {"id": "U1"}, "view": view}


async def _edit_submit(orch: MagicMock) -> None:
    _review_drafts_set(DRAFT, "draft", "U1")
    await ix._handle_review_edit_submit(
        _submit("mc_review_edit_block", "mc_review_edit_input", "my words")
    )


async def _revise_submit(orch: MagicMock) -> None:
    _review_drafts_set(DRAFT, "draft", "U1")
    await ix._handle_review_revise_submit(
        _submit("mc_review_revise_block", "mc_review_revise_input", "my words")
    )


def _press(action_id: str, value: str, **message: Any) -> tuple[dict, dict]:
    action = {
        "type": "button",
        "action_id": action_id,
        "value": value,
        "text": {"type": "plain_text", "text": value},
    }
    card = {"ts": "m1", "thread_ts": "t1", "blocks": [{"type": "actions", "elements": [action]}]}
    payload = {
        "user": {"id": "U1"},
        "team": {"id": "T1"},
        "channel": {"id": "C1"},
        "message": card | message,
        "actions": [action],
    }
    return payload, action


async def _option(orch: MagicMock) -> None:
    await ix._handle_options(*_press(f"{OPTIONS_ACTION_PREFIX}0", "my words"), "C1", "m1")


async def _option_dispatched(orch: MagicMock) -> None:
    await ix.dispatch(_press(f"{OPTIONS_ACTION_PREFIX}0", "my words")[0])


async def _approve_dispatched(orch: MagicMock) -> None:
    _review_drafts_set(DRAFT, "draft", "U1")
    await ix.dispatch(_press("mc_review_approve", DRAFT)[0])


async def _several(orch: MagicMock) -> None:
    payload, action = _press(f"{OPTIONS_ACTION_PREFIX}0", "my words")
    other = dict(action, action_id=f"{OPTIONS_ACTION_PREFIX}1", value="other")
    payload["message"]["blocks"][0]["elements"].append(other)
    nonce = ix.remember_options_several(
        ix.OptionsSeveralRequest(
            channel="C1",
            msg_ts="m1",
            thread_ts="t1",
            team_id="T1",
            user_id="U1",
            block_id=None,
            blocks=tuple(payload["message"]["blocks"]),
            opened=ix.time.monotonic(),
        )
    )
    picked = {OPTIONS_SEVERAL_INPUT: {"selected_options": [{"value": "0"}]}}
    view = {"private_metadata": nonce, "state": {"values": {OPTIONS_SEVERAL_BLOCK: picked}}}
    await ix._handle_options_several_submission({"user": {"id": "U1"}, "view": view})


def _action_press(action_id: str = f"{OPTIONS_ACTION_PREFIX}go") -> tuple[dict, dict]:
    payload, action = _press(action_id, "my words")
    action["value"] = 'action::{"do": "it"}'
    return payload, action


async def _action(orch: MagicMock) -> None:
    await ix._handle_options(*_action_press(), "C1", "m1")


async def _element(orch: MagicMock) -> None:
    payload, action = _press('action::{"do": "it"}', "")
    del action["value"]
    action["selected_option"] = {"value": "v", "text": {"type": "plain_text", "text": "my words"}}
    await ix._handle_options(payload, action, "C1", "m1")


async def _home(orch: MagicMock) -> None:
    payload, action = _action_press()
    await ix._handle_home_tab_action(payload, action, "U1")


async def _resume_in(orch: MagicMock, mode: str) -> None:
    value = json.dumps({"key": "slack:s1", "title": "my words", "src_channel": "C1"})
    payload, action = _press(f"mc_resume_{mode}_x", value)
    await ix._handle_resume_choice(payload, action, "C1", "m1", "U1", mode=mode)


async def _resume_thread(orch: MagicMock) -> None:
    await _resume_in(orch, "thread")


async def _resume_dm(orch: MagicMock) -> None:
    await _resume_in(orch, "dm")


async def _resume_ask(orch: MagicMock) -> None:
    payload, action = _press("mc_session_resume_x", json.dumps({"key": "slack:s1"}))
    await ix._handle_session_resume(payload, action, "", "", "U1")


async def _resume_active(orch: MagicMock) -> None:
    orch.sessions.get_slack_link.return_value = ("9.9", "C9")
    await _resume_ask(orch)


async def _link_dashboard(orch: MagicMock) -> None:
    orch.dashboard_state = MagicMock()
    orch.dashboard_state.get_linked_slot.return_value = None
    await ix.dispatch(_press(LINK_DASHBOARD_ACTION, "")[0])


async def _allowlist(orch: MagicMock, action_id: str) -> None:
    payload, action = _press(action_id, "U2:Dana")
    await ix._handle_allowlist(payload, action, action_id, "C1", "m1", "U1")


async def _allowlist_approve(orch: MagicMock) -> None:
    await _allowlist(orch, ix.ACTION_ALLOWLIST_APPROVE)


async def _allowlist_deny(orch: MagicMock) -> None:
    await _allowlist(orch, ix.ACTION_ALLOWLIST_DENY)


async def _refresh(orch: MagicMock) -> None:
    await ix._refresh_channels_modal("V1")


async def _channel_add(orch: MagicMock) -> None:
    payload = {"user": {"id": "U1"}, "view": {"id": "V1"}}
    await ix._handle_ch_add(payload, {"selected_channel": "C9"})


Wait = Callable[[pytest.MonkeyPatch, Callable[[], None]], None]


def _at_policy(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def permitted(channel_type: str) -> bool:
        change()
        return True

    monkeypatch.setattr(ix, "channel_inbound_permitted", permitted)


def _at_closed_check(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def unroutable(*args: Any) -> bool:
        change()
        return False

    monkeypatch.setattr(routing, "answer_unroutable", unroutable)


def _at_undismiss(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def clear(session_key: str) -> None:
        change()

    monkeypatch.setattr(ix, "_clear_session_dismissed", clear)


def _at_import(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def refused(*args: Any) -> None:
        change()
        raise ix.ChannelAgentMismatchError

    monkeypatch.setattr(ix, "_import_thread_to_slot", refused)


def _at_save(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def saved(*args: Any, **kwargs: Any) -> None:
        change()

    monkeypatch.setattr(ix, "_save_then_apply", saved)


def _at_store_load(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    async def loaded(operation: str) -> None:
        change()

    monkeypatch.setattr("kiro_crew.slack.code_channels.binding.load_store_for_links", loaded)


def _at_agent_names(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    hop = LoopHop(asyncio.get_running_loop())

    async def on_loop() -> None:
        change()

    def names() -> list[str]:
        hop.run(on_loop(), "the start of the reconnect")
        return []

    monkeypatch.setattr("kiro_crew.slack.events._get_agent_names", names)


Run = Callable[[MagicMock], Awaitable[None]]
TOLD = ["open_dm", "post_message", "update_message"]
#: Handler, the wait the reconnect starts in, what it sends, and whether it starts a turn.
CASES = [
    pytest.param(
        _edit_submit, _at_policy, ["post_message", "set_thread_status"], False, id="edited-draft"
    ),
    pytest.param(_revise_submit, _at_policy, [], True, id="revision"),
    pytest.param(
        _approve_dispatched,
        _at_policy,
        ["post_message", "set_thread_status"],
        False,
        id="approved-draft",
    ),
    pytest.param(_option, _at_closed_check, ["update_message"], True, id="option"),
    pytest.param(_option_dispatched, _at_policy, ["update_message"], True, id="option-at-policy"),
    pytest.param(_several, _at_policy, ["update_message"], True, id="several-options"),
    pytest.param(
        _action, _at_closed_check, ["update_message", "post_message"], True, id="action-button"
    ),
    pytest.param(
        _element, _at_closed_check, ["update_message", "post_message"], True, id="action-element"
    ),
    pytest.param(_home, _at_policy, ["open_dm", "post_message"], True, id="home-tab-action"),
    pytest.param(_resume_thread, _at_policy, ["post_message"], False, id="resume-in-thread"),
    pytest.param(_resume_dm, _at_policy, ["open_dm", "post_message"], False, id="resume-in-dm"),
    pytest.param(_resume_ask, _at_undismiss, ["open_dm", "post_blocks"], False, id="resume-ask"),
    pytest.param(
        _resume_active, _at_undismiss, ["open_dm", "post_message"], False, id="resume-active"
    ),
    pytest.param(_link_dashboard, _at_policy, ["fetch_thread_replies"], False, id="link-at-policy"),
    pytest.param(
        _link_dashboard, _at_store_load, ["fetch_thread_replies"], False, id="link-at-store-load"
    ),
    pytest.param(_link_dashboard, _at_import, ["post_message"], False, id="link-refused"),
    pytest.param(_allowlist_approve, _at_save, TOLD, False, id="allowlist-approve"),
    pytest.param(_allowlist_deny, _at_save, TOLD, False, id="allowlist-deny"),
    pytest.param(_channel_add, _at_save, ["views_update"], False, id="channel-added"),
    pytest.param(_refresh, _at_agent_names, ["views_update"], False, id="channels-form"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("run, wait, sends, turn", CASES)
async def test_a_reconnect_during_a_wait_loses_nothing(
    orch: MagicMock,
    turns: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    run: Run,
    wait: Wait,
    sends: list[str],
    turn: bool,
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client())
    wait(monkeypatch, reconnect.begin)
    await reconnect.through(run(orch))
    assert _sent(reconnect.new) == sends
    assert _sent(reconnect.old) == []
    assert [c.args[0] is reconnect.new for c in turns.await_args_list] == [True] * turn


@pytest.mark.asyncio
@pytest.mark.parametrize("run, wait, sends, turn", CASES)
async def test_a_refused_reconnect_during_a_wait_sends_nothing(
    orch: MagicMock,
    turns: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    run: Run,
    wait: Wait,
    sends: list[str],
    turn: bool,
) -> None:
    """The retired client belongs to the workspace that was just refused."""
    reconnect = Reconnect(orch, monkeypatch, None)
    wait(monkeypatch, reconnect.begin)
    await reconnect.through(run(orch))
    assert _sent(reconnect.old) == []
    turns.assert_not_awaited()
    # The card can still be answered, and the draft is still there.
    assert claim_options_answer("C1", "m1") is True
    kept: dict[Run, str] = {
        _edit_submit: "my words",
        _revise_submit: "draft",
        _approve_dispatched: "draft",
    }
    assert _review_drafts_get(DRAFT)[0] == kept.get(run, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("run, wait, sends, turn", CASES)
async def test_a_client_replaced_during_a_wait_is_not_used_again(
    orch: MagicMock,
    turns: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    run: Run,
    wait: Wait,
    sends: list[str],
    turn: bool,
) -> None:
    """The whole reconnect fits in the wait: nothing is running once the handler goes on."""
    old, new = orch.slack, _client()
    wait(monkeypatch, lambda: setattr(orch, "slack", new))
    await run(orch)
    while tasks := [t for t in orch._handler_tasks if not t.done()]:
        await await_until(asyncio.gather(*tasks), what="the handler's background tasks")
    assert _sent(new) == sends
    assert _sent(old) == []
    assert [c.args[0] is new for c in turns.await_args_list] == [True] * turn


@pytest.mark.asyncio
@NEW_OR_REFUSED
@pytest.mark.parametrize(
    "run, send, before, after",
    [
        pytest.param(_option, "update_message", ["update_message"], [], id="option"),
        pytest.param(
            _action, "update_message", ["update_message"], ["post_message"], id="action-edit"
        ),
        pytest.param(
            _action, "post_message", ["update_message", "post_message"], [], id="action-label"
        ),
        pytest.param(_home, "open_dm", ["open_dm"], ["post_message"], id="home-tab-dm"),
    ],
)
async def test_a_reconnect_during_a_send_reaches_the_turn(
    orch: MagicMock,
    turns: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    run: Run,
    send: str,
    before: Sequence[str],
    after: Sequence[str],
    published: bool,
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client() if published else None)
    reconnect.begin_in(send)
    await reconnect.through(run(orch))
    assert _sent(reconnect.old) == before
    if published:
        assert _sent(reconnect.new) == after
    assert [c.args[0] for c in turns.await_args_list] == [reconnect.new] * published


@pytest.mark.asyncio
@NEW_OR_REFUSED
async def test_an_option_whose_edit_fails_is_posted_on_the_new_client(
    orch: MagicMock, turns: AsyncMock, monkeypatch: pytest.MonkeyPatch, published: bool
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client() if published else None)
    reconnect.begin_in("update_message", RuntimeError("connection closed"))
    await reconnect.through(_option(orch))
    assert _sent(reconnect.old) == ["update_message"]
    if published:
        assert _sent(reconnect.new) == ["post_blocks", "delete_message"]
    assert turns.await_count == published
    # Nothing on screen says the option was chosen: it can be pressed again.
    assert claim_options_answer("C1", "m1") is not published


@pytest.mark.asyncio
async def test_every_line_of_a_resumed_chat_is_shown(
    orch: MagicMock, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    (tmp_path / "sessions").mkdir()
    rows = [{"role": "user", "content": f"line {i}"} for i in range(3)]
    (tmp_path / "sessions" / "s1.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows), encoding="utf-8"
    )
    reconnect = Reconnect(orch, monkeypatch, _client())
    reconnect.begin_in("post_message")
    await reconnect.through(_resume_thread(orch))
    shown = [c.args[1] for c in reconnect.new.post_message.await_args_list]
    assert [text.split(" ", 1)[1] for text in shown] == ["line 0", "line 1", "line 2"]


@pytest.mark.asyncio
async def test_an_approved_draft_still_says_it_was_redacted(
    orch: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client())
    reconnect.begin_in("post_message")
    _review_drafts_set(DRAFT, f"key {github_classic()}", "U1")
    await reconnect.through(ix._handle_review_approve(*_press("mc_review_approve", DRAFT)))
    assert _sent(reconnect.old) == ["post_message"]
    assert _sent(reconnect.new) == ["post_message", "set_thread_status"]


@pytest.mark.asyncio
@NEW_OR_REFUSED
async def test_an_edit_slack_refused_goes_back_to_its_card(
    orch: MagicMock, monkeypatch: pytest.MonkeyPatch, published: bool
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client() if published else None)
    reconnect.begin_in("post_message", SlackApiError("refused", {"error": "channel_is_archived"}))
    await reconnect.through(_edit_submit(orch))
    assert _review_drafts_get(DRAFT) == ("my words", "U1")
    assert _sent(reconnect.old) == ["post_message"]
    if published:
        assert _sent(reconnect.new) == ["post_ephemeral"]
        assert reconnect.new.post_ephemeral.await_args.args == ("C1", "U1", "my words")


@pytest.mark.asyncio
async def test_an_edit_that_may_have_been_posted_is_not_put_back(orch: MagicMock) -> None:
    """A dropped connection may have posted it: a second card would invite a double post."""
    orch.slack.post_message.side_effect = ConnectionError("dropped")
    with pytest.raises(ConnectionError):
        await _edit_submit(orch)
    assert _review_drafts_get(DRAFT) == ("", "")
    orch.slack.post_ephemeral.assert_not_awaited()


async def _placeholder() -> None:
    await ix._delete_review_placeholder("C1", "t1")


async def _stale_card() -> None:
    await ix._refuse_stale_options("C1", "m1", _press(f"{OPTIONS_ACTION_PREFIX}0", "A")[0])


async def _note() -> None:
    await ix._tell_user("C1", "U1", "t1", "Already answered.")


@pytest.mark.asyncio
@NEW_OR_REFUSED
@pytest.mark.parametrize(
    "helper, send",
    [
        pytest.param(_placeholder, "set_thread_status", id="review-status"),
        pytest.param(_stale_card, "update_message", id="stale-card"),
        pytest.param(_note, "post_ephemeral", id="private-note"),
    ],
)
async def test_a_helper_called_during_a_reconnect_waits_for_it(
    orch: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    helper: Callable[[], Awaitable[None]],
    send: str,
    published: bool,
) -> None:
    reconnect = Reconnect(orch, monkeypatch, _client() if published else None)
    reconnect.begin()
    await reconnect.through(helper())
    assert _sent(reconnect.old) == []
    if published:
        assert _sent(reconnect.new) == [send]
    else:
        assert claim_options_answer("C1", "m1") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "run, sends, turn",
    [
        pytest.param(_approve_dispatched, ["post_message", "set_thread_status"], False, id="draft"),
        pytest.param(_edit_submit, ["post_message", "set_thread_status"], False, id="edit"),
        pytest.param(_revise_submit, [], True, id="revision"),
        pytest.param(_several, ["update_message"], True, id="several-options"),
        pytest.param(_option_dispatched, ["update_message"], True, id="option"),
    ],
)
async def test_a_shared_user_is_confirmed_again_after_a_reconnect(
    orch: MagicMock,
    turns: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    run: Run,
    sends: list[str],
    turn: bool,
) -> None:
    """A reconnect forgets who Slack confirmed; the person who pressed is not refused for it."""
    confirmed = {"U1"}
    reconnect = Reconnect(orch, monkeypatch, _client())

    async def prime(user_id: str, orch: Any = None) -> None:
        confirmed.add(user_id)

    def begin() -> None:
        confirmed.clear()
        reconnect.begin()

    monkeypatch.setattr(ix, "prime_shared_user", prime)
    monkeypatch.setattr("kiro_crew.slack.shared_access.prime_shared_user", prime)
    monkeypatch.setattr(ix, "is_owner", lambda uid: False)
    monkeypatch.setattr(ix, "is_allowed_user", lambda uid: False)
    monkeypatch.setattr(ix, "is_shared_user", lambda uid: uid in confirmed)
    _at_policy(monkeypatch, begin)
    await reconnect.through(run(orch))
    assert _sent(reconnect.new) == sends
    assert confirmed == {"U1"}
    assert turns.await_count == int(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("run, send", [(_option, "update_message"), (_action, "post_message")])
async def test_an_answer_for_a_dashboard_chat_is_delivered_without_a_client(
    orch: MagicMock, turns: AsyncMock, monkeypatch: pytest.MonkeyPatch, run: Run, send: str
) -> None:
    """The card is already marked answered, and the chat's turn needs no Slack."""
    orch.dashboard_state = MagicMock()
    orch.dashboard_state.get_linked_slot.return_value = MagicMock(key="slot-1")
    reconnect = Reconnect(orch, monkeypatch, None)
    reconnect.begin_in(send)
    await reconnect.through(run(orch))
    turns.assert_awaited_once()
    assert turns.await_args_list[0].args[0] is None
