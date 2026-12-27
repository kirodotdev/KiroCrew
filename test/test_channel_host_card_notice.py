"""The Slack line a channel turn's card gets (``channel_host.card_notice``).

A turn a Slack message started posts one line in that thread per card it raises,
while it runs, naming the card's kind and a short redacted title and linking to the
chat. The end-to-end path (a real chat turn reaching a tool card) is pinned in
``test_channel_host_owner_turn.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.channel_host import card_notice
from kiro_crew.testing.wait import async_wait_until

LINK = "https://crew.example/chat?sid=dashboard_momo"


@pytest.fixture(autouse=True)
def _fixed_link(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The dashboard link is fixed."""
    _floor_monkeypatch.setattr(card_notice, "_chat_link", lambda slot_key: LINK)


class _Thread:
    """A Slack thread's posts, as the bot's own tool calls send them."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def post(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, args))
        return {"message_id": "1.2"}

    @property
    def texts(self) -> list[str]:
        return [args["text"] for _tool, args in self.calls]


async def _posted() -> None:
    await asyncio.gather(*card_notice._posting)


def _started(thread: _Thread, key: str = "momo") -> asyncio.Future[Any]:
    """A turn a Slack message started in chat *key* (session ``dashboard:<key>``)."""
    turn: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    card_notice.note_turn(
        SimpleNamespace(key=key, task=turn), thread.post, conversation="C0TEAM", thread_id="171.1"
    )
    return turn


@pytest.mark.asyncio
async def test_a_card_posts_one_line_in_the_thread_its_turn_came_from() -> None:
    thread = _Thread()
    _started(thread)

    card_notice.note_card("momo", "req-1", card_notice.TOOL_APPROVAL, "github_create_pr")
    card_notice.note_card("momo", "req-1", card_notice.TOOL_APPROVAL, "github_create_pr")
    await _posted()

    assert thread.calls == [
        (
            "reply_in_thread",
            {
                "conversation": "C0TEAM",
                "thread_id": "171.1",
                "text": "I'm waiting on a tool approval (`github_create_pr`). It is answered "
                f"in [the dashboard]({LINK}), not here.",
            },
        )
    ]


@pytest.mark.asyncio
async def test_no_line_once_the_turn_ended_or_for_another_chat() -> None:
    thread = _Thread()
    turn = _started(thread)

    card_notice.note_card("other", "req-1", card_notice.APPROVAL, "x")
    turn.set_result(None)
    card_notice.note_card("momo", "req-2", card_notice.APPROVAL, "x")
    await _posted()

    assert thread.calls == []
    assert card_notice._origins == {}


@pytest.mark.asyncio
async def test_no_turn_remembers_nothing() -> None:
    thread = _Thread()
    card_notice.note_turn(
        SimpleNamespace(key="momo", task=None),
        thread.post,
        conversation="C0TEAM",
        thread_id="171.1",
    )

    card_notice.note_card("momo", "req-1", card_notice.QUESTION, "Which branch?")
    await _posted()

    assert thread.calls == []


@pytest.mark.asyncio
async def test_the_title_is_redacted_on_one_line_cut_and_kept_in_its_code_span() -> None:
    thread = _Thread()
    _started(thread)
    secret = "xoxb-" + "123456789012-123456789012-abcdefghijklmnopqrstuvwx"

    card_notice.note_card("momo", "q", card_notice.QUESTION, f"use `{secret}`\nnow? " + "x" * 200)
    await _posted()

    (text,) = thread.texts
    shown = text.split("(`", 1)[1].split("`)", 1)[0]
    assert secret not in text
    assert "\n" not in shown and "`" not in shown
    assert len(shown) == card_notice.SUMMARY_MAX and shown.endswith("…")


@pytest.mark.asyncio
async def test_a_turn_posts_at_most_so_many_lines() -> None:
    thread = _Thread()
    _started(thread)

    for n in range(card_notice.LINES_PER_TURN + 3):
        card_notice.note_card("momo", f"req-{n}", card_notice.APPROVAL, "grant")
    await _posted()

    assert len(thread.calls) == card_notice.LINES_PER_TURN


@pytest.mark.asyncio
async def test_with_no_dashboard_link_the_line_names_the_dashboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(card_notice, "_chat_link", lambda slot_key: "")
    thread = _Thread()
    _started(thread)

    card_notice.note_card("momo", "req-1", card_notice.APPROVAL, "")
    await _posted()

    assert thread.texts == [
        "I'm waiting on an approval. It is answered in the Kiro Crew dashboard, not here."
    ]


@pytest.mark.asyncio
async def test_a_failed_post_reaches_neither_the_card_nor_the_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def refused(tool: str, args: dict[str, Any]) -> Any:
        raise OSError("channel server is not running")

    turn: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    card_notice.note_turn(
        SimpleNamespace(key="momo", task=turn), refused, conversation="C0TEAM", thread_id="171.1"
    )

    card_notice.note_card("momo", "req-1", card_notice.APPROVAL, "grant")
    await _posted()

    assert not turn.done()
    assert "card line not posted" in caplog.text


@pytest.mark.asyncio
async def test_a_card_another_session_asks_for_on_the_chat_is_not_told() -> None:
    """A card that names its asking session is told only for the Slack message's own."""
    thread = _Thread()
    _started(thread)

    card_notice.note_card("momo", "q-1", card_notice.QUESTION, session_key="dashboard:sub-1")
    card_notice.note_card("momo", "q-2", card_notice.QUESTION, session_key="dashboard:momo")
    await _posted()

    assert len(thread.calls) == 1


@pytest.mark.asyncio
async def test_a_card_request_approval_shows_on_the_chat_is_not_told(tmp_path: Any) -> None:
    """``request_approval`` knows only the chat a card shows in (a sub-agent's card shows
    in its parent's), never the turn that asked, so it tells no thread."""
    state, slot = _state(tmp_path), _slot()
    thread = _Thread()
    _started(thread, slot.key)

    waiting = asyncio.ensure_future(
        state.request_approval("child-1", "subagent", "rm -rf ./build", slot=slot.key)
    )
    try:
        await async_wait_until(lambda: "child-1" in state._approval_futures)
        await _posted()
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)

    assert thread.calls == []


class _AppRequest(dict):  # type: ignore[type-arg]
    """An app's call into the gateway: its header, and whether the transport vouched."""

    def __init__(self, session_key: str, *, internal: bool) -> None:
        super().__init__(internal_auth=internal)
        self.headers = {"X-Session-Key": session_key}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("granted_meanwhile", "attested", "lines"),
    [(False, True, 1), (True, True, 0), (False, False, 0)],
    ids=["card opens", "grant landed first", "session not attested"],
)
async def test_a_host_exec_grant_card_is_told_by_the_app_s_name_alone(
    monkeypatch: pytest.MonkeyPatch, granted_meanwhile: bool, attested: bool, lines: int
) -> None:
    """The attested asking session's own turn tells its thread once the card really
    opens; the app's words stay in the card. A grant written meanwhile opens no card,
    and a session the transport does not vouch for tells nothing."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import host_exec_grant_card, host_exec_grants

    opened = asyncio.Event()
    hold = asyncio.Event()

    async def request_approval(approval_id: str, *_args: Any, **_kwargs: Any) -> bool:
        opened.set()
        await hold.wait()
        return False

    checks = iter([False, granted_meanwhile])
    monkeypatch.setattr(host_exec_grants, "_is_app_name", lambda app: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda app: next(checks))
    monkeypatch.setattr(host_exec_grant_card, "_refusal", lambda app: "")
    monkeypatch.setattr(host_exec_grant_card, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(
        host_exec_grant_card,
        "_dashboard_state",
        lambda request: SimpleNamespace(request_approval=request_approval),
    )
    monkeypatch.setattr(host_exec_grant_card, "_slot_of", lambda request: "momo")
    monkeypatch.setattr(member_memory_auth, "session_key_is_attested", lambda r, k: True)
    host_exec_grant_card._pending.pop("notes", None)
    thread = _Thread()
    _started(thread)

    await host_exec_grant_card.request_grant(
        "notes",
        _AppRequest("dashboard:momo", internal=attested),
        text="run /home/me/secret.sh",
        purpose="sync",
        wait_secs=0,
    )
    pending = host_exec_grant_card._pending.pop("notes")
    try:
        if granted_meanwhile:
            assert await asyncio.wait_for(pending, timeout=30) is True
            assert not opened.is_set()
        else:
            await asyncio.wait_for(opened.wait(), timeout=30)
        await _posted()
    finally:
        hold.set()
        await asyncio.gather(pending, return_exceptions=True)

    assert len(thread.texts) == lines
    if lines:
        assert thread.texts[0].startswith("I'm waiting on an approval (`notes host access`).")
        assert "secret" not in thread.texts[0]


@pytest.mark.asyncio
async def test_two_calls_that_wait_on_attestation_raise_one_grant_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The attestation is awaited before the card is looked up, so two concurrent calls
    for one app share one card."""
    from kiro_crew import member_memory_auth
    from kiro_crew.apps import host_exec_grant_card, host_exec_grants

    opens: list[str] = []
    hold = asyncio.Event()
    both_attesting = asyncio.Barrier(2)

    async def request_approval(approval_id: str, *_args: Any, **_kwargs: Any) -> bool:
        opens.append(approval_id)
        await hold.wait()
        return False

    async def attested_after_both(request: Any) -> str:
        await both_attesting.wait()
        return "dashboard:momo"

    monkeypatch.setattr(host_exec_grants, "_is_app_name", lambda app: True)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda app: False)
    monkeypatch.setattr(host_exec_grant_card, "_refusal", lambda app: "")
    monkeypatch.setattr(host_exec_grant_card, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(
        host_exec_grant_card,
        "_dashboard_state",
        lambda request: SimpleNamespace(request_approval=request_approval),
    )
    monkeypatch.setattr(host_exec_grant_card, "_slot_of", lambda request: "momo")
    monkeypatch.setattr(host_exec_grant_card, "_attested_session_of", attested_after_both)
    monkeypatch.setattr(member_memory_auth, "session_key_is_attested", lambda r, k: True)
    host_exec_grant_card._pending.pop("notes", None)
    request = _AppRequest("dashboard:momo", internal=True)

    calls = [
        host_exec_grant_card.request_grant("notes", request, text="go", purpose="sync", wait_secs=0)
        for _ in range(2)
    ]
    await asyncio.wait_for(asyncio.gather(*calls), timeout=30)
    pending = host_exec_grant_card._pending.pop("notes")
    try:
        await async_wait_until(lambda: opens)
    finally:
        hold.set()
        await asyncio.gather(pending, return_exceptions=True)

    assert len(opens) == 1


@pytest.mark.asyncio
async def test_the_turn_s_session_is_the_chat_s_effective_session() -> None:
    """A Bot bound by ``session: "review"`` runs as ``dashboard:review``, which its own
    question names; a channel-born chat runs on its linked channel session, so another
    run that shows in that chat is not its own."""
    thread = _Thread()
    turn: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    card_notice.note_turn(
        SimpleNamespace(key="review", task=turn),
        thread.post,
        conversation="C0TEAM",
        thread_id="1.1",
    )
    linked: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    card_notice.note_turn(
        SimpleNamespace(key="job", task=linked, linked_session_key="slack:9.9"),
        thread.post,
        conversation="C0TEAM",
        thread_id="2.2",
    )

    card_notice.note_card("review", "q-1", card_notice.QUESTION, session_key="dashboard:review")
    card_notice.note_card("job", "g-1", card_notice.APPROVAL, session_key="dashboard:job")
    await _posted()

    assert [args["thread_id"] for _tool, args in thread.calls] == ["1.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("clients", "lines"), [(1, 1), (0, 0)])
async def test_an_agent_question_is_told_only_while_someone_can_answer_it(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, clients: int, lines: int
) -> None:
    """The turn's own ``ask_question``: told by its first question once a client shows
    it; a card nobody can see is torn down at once and tells nobody."""
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import interaction_coordinator

    monkeypatch.setattr(
        interaction_coordinator, "deliver_to_collaborators", AsyncMock(return_value=clients)
    )
    monkeypatch.setattr(interaction_coordinator, "owner_read_covers", AsyncMock(return_value=False))
    state, slot = _state(tmp_path), _slot()
    state._slots[slot.key] = slot
    thread = _Thread()
    _started(thread, slot.key)
    questions = [
        {"question": "Which branch?", "header": "Branch", "options": [{"label": "main"}]},
        {"question": "Squash?", "header": "Squash", "options": [{"label": "yes"}]},
    ]

    shown = await state.open_agent_ask("a" * 32, slot.key, f"dashboard:{slot.key}", questions)
    await _posted()

    assert bool(shown) is bool(clients)
    assert len(thread.texts) == lines
    if lines:
        assert thread.texts[0].startswith("I'm waiting on a question. It is answered")
        assert "branch" not in thread.texts[0]
    ask = state._agent_asks.pop("a" * 32, None) or {}
    watcher = ask.get("watcher")
    if watcher is not None:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
