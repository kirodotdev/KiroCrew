"""Memory by role for the people the owner shares Slack access with.

A session a shared person drives is marked (``slack.turn_requester``), and the mark
keeps who drove it. While every one of them is a ``member`` (``slack.people``), the
session may look up memory and list lessons, and a turn a member's own message opened
may save a lesson as a stamped tip. A guest's session, and every unclear case, is
refused as before. A session Slack did not mark is the owner's and sees no change.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from body_stream_helpers import attach_body
from consolidation_lease_helpers import lease_aware_log

from kiro_crew import memory_fact_origin_gate as mfg
from kiro_crew import memory_kind_routing as mkr
from kiro_crew import memory_origin_gate as mog
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import shared_turn
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack import people, permission_store, turn_requester
from kiro_crew.vector_memory import VectorMemoryStore

OWNER = "U0OWNER000"
ANA = "U0ANA00001"
SAM = "U0SAM00002"
ANA_KEY = people.person_key(people.CHANNEL_SLACK, ANA)
SAM_KEY = people.person_key(people.CHANNEL_SLACK, SAM)
ANA_STAMP = {"id": ANA_KEY, "kind": "human", "name": "Ana"}

#: A dashboard chat a Slack thread is linked to, and a plain Slack thread.
LINKED = "dashboard:chat-ana"
THREAD_TS = "1797000000.000100"
PLAIN = f"slack:{THREAD_TS}"

REFUSED = (
    403,
    {
        "error": turn_requester.SHARED_TURN_REFUSAL,
        "code": turn_requester.SHARED_TURN_REFUSED_CODE,
    },
)

LOOK_UP = [("GET", "/api/memory/recall"), ("GET", "/api/lessons")]
SAVE = ("POST", "/api/lessons")
#: Closed to every role: change and remove, and the rest of the owner's data.
OWNER_ONLY = [
    ("PATCH", "/api/lessons"),
    ("DELETE", "/api/lessons"),
    ("GET", "/api/artifacts"),
    ("POST", "/api/spawn"),
    ("POST", shared_turn.HISTORY_ACCESS_PATH),
    ("GET", "/api/crew-sessions/read"),
]
MEMORY_ROUTES = [*LOOK_UP, SAVE, *OWNER_ONLY[:2], ("PUT", "/api/lessons/trigger")]


def _share(monkeypatch: pytest.MonkeyPatch, *ids: str, enabled: bool = True) -> SimpleNamespace:
    """Make *ids* the live shared list every Slack read sees."""
    cfg = SimpleNamespace(
        slack=SimpleNamespace(shared_access=SimpleNamespace(enabled=enabled, user_ids=list(ids)))
    )
    # The config every Slack read consults (``handler.slack_cfg``), as the gateway installs it.
    monkeypatch.setattr(slack_handler, "_orch_cfg", cfg)
    return cfg


@pytest.fixture
def ana_and_sam(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Ana is a member, Sam a guest with a line of his own and an ``everyone`` line."""
    cfg = _share(monkeypatch, ANA, SAM)
    assert people.set_role(ANA_KEY, people.ROLE_MEMBER, first_name="Ana") == people.OK
    assert people.set_role(SAM_KEY, people.ROLE_GUEST, first_name="Sam (docs)") == people.OK
    assert permission_store.set_lines(SAM_KEY, ["may ask for PRs in the docs repo"]) == people.OK
    assert permission_store.set_lines(people.EVERYONE, ["may ask about the code"]) == people.OK
    return cfg


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    log = MagicMock()
    monkeypatch.setattr(shared_turn, "sel", lambda: log)
    return log


def _app(*, gate: bool = True, internal: bool = True) -> web.Application:
    """Every path answers 200 and says whether a member writer reached it.

    ``gate=False`` leaves the shared-turn layers out: what a request gets where no
    session is ever judged.
    """

    @web.middleware
    async def _auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if internal:
            request["internal_auth"] = True
        return await handler(request)

    async def _ok(request: web.Request) -> web.Response:
        writer = request.get(shared_turn.MEMBER_WRITER)
        return web.json_response({"ok": True, "writer": writer[0] if writer else None})

    layers: list[Any] = [_auth]
    if gate:
        layers = [
            shared_turn.shared_turn_arrival_middleware,
            _auth,
            shared_turn.shared_turn_owner_data_middleware,
        ]
    app = web.Application(middlewares=layers)
    app.router.add_route("*", "/{tail:.*}", _ok)
    return app


async def _call(method: str, path: str, session: str, **app_kw: Any) -> tuple[int, dict]:
    async with TestClient(TestServer(_app(**app_kw))) as client:
        resp = await client.request(method, path, headers={"X-Session-Key": session})
        return resp.status, await resp.json()


class _Turn:
    """A turn running on a session, opened by one Slack person's message (or nobody's)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self._done = asyncio.Event()
        self.task: asyncio.Task[Any] = asyncio.ensure_future(self._done.wait())

    def on_linked_slot(self, session: str, opener: str, *, typed: bool = True) -> "_Turn":
        """The turn of a dashboard chat a Slack thread is linked to, opened by *opener*'s message."""
        turn_requester.note_turn_requester(self.task, opener, typed=typed)
        state = SimpleNamespace(_slots={session: SimpleNamespace(key=session, task=self.task)})
        self._monkeypatch.setattr(slack_handler, "get_dashboard_state", lambda: state)
        return self

    def on_second_tab(self, session: str, opener: str, other_tab_task: Any = None) -> "_Turn":
        """The turn of the second of two tabs open on one conversation; the first holds *other_tab_task*."""
        turn_requester.note_turn_requester(self.task, opener, typed=True)
        first = SimpleNamespace(key="tab-1", linked_session_key=session, task=other_tab_task)
        second = SimpleNamespace(key="tab-2", linked_session_key=session, task=self.task)
        state = SimpleNamespace(_slots={"tab-1": first, "tab-2": second})
        self._monkeypatch.setattr(slack_handler, "get_dashboard_state", lambda: state)
        return self

    def on_slack_thread(self, thread_ts: str, opener: str) -> "_Turn":
        """The turn of a plain Slack thread, started by the router."""
        from kiro_crew.slack import events_queue, interactions

        orch = SimpleNamespace(_session_tasks={})
        events_queue._track_router_task(orch, thread_ts, self.task, thread_ts, opener)  # type: ignore[arg-type]
        self._monkeypatch.setattr(interactions, "_orch", orch, raising=False)
        return self

    async def end(self) -> None:
        self._done.set()
        await self.task


# ── A3: a session Slack did not mark ────────────────────────────────────────────


def _answer() -> dict:
    return {
        "history_entry": "x",
        "semantic": [
            {"key": "pref.reply_length", "value": "short", "confidence": 0.9},
            {"key": "project.ci.root_cause", "value": "clock skew", "confidence": 0.9},
            {"key": "user.role", "value": "maintainer", "confidence": 0.9},
        ],
        "episodic": [{"text": "fixed the clock skew", "tags": [], "importance": 0.5}],
        "lessons": [{"rule": "Check the exit code", "applies": "on_topic"}],
        "preferences_update": "# User Preferences\n\n- Keeps replies short\n",
    }


async def _run_pass(monkeypatch: pytest.MonkeyPatch, rows: list[dict]) -> dict[str, Any]:
    """One history pass over *rows*; returns what each writer was handed."""
    from kiro_crew import consolidation_write_offload, executors

    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (rows, len(rows), 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = "# User Preferences\n"
    memory.read_projects.return_value = ""
    memory.write_preferences.return_value = True
    store = MagicMock()
    store.algorithm_version = "v1"
    store.get_all_semantic.return_value = []
    consolidator = HistoryConsolidator(
        log=log, memory=memory, sessions=None, vector_store=store, migrated=False
    )
    seen: dict[str, Any] = {"structured": [], "lessons": []}

    async def inline(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    async def fake_llm(prompt: str, **_: Any) -> dict:
        return _answer()

    monkeypatch.setattr(executors, "run_in_memory_background_pool", inline)
    # The other consolidation gates are pinned off, so a writer is handed exactly
    # what the shared-span gate returned.
    monkeypatch.setattr(mkr, "configured_kind_routing_mode", lambda: "off")
    monkeypatch.setattr(mog, "configured_mode", lambda: "off")
    monkeypatch.setattr(mfg, "configured_mode", lambda: "off")
    monkeypatch.setattr(
        consolidation_write_offload,
        "write_structured_memory",
        lambda _c, result, *a, **k: seen["structured"].append(result),
    )
    monkeypatch.setattr(
        consolidation_write_offload,
        "save_lessons",
        lambda _c, raw, *a, **k: seen["lessons"].append(raw),
    )
    with patch.object(consolidator, "_call_llm", side_effect=fake_llm):
        await consolidator._consolidate("k", include_history=True)
    seen["preferences"] = [call.args[0] for call in memory.write_preferences.call_args_list]
    return seen


def _typed(text: str, **fields: Any) -> dict:
    return {"role": "user", "content": text, "meta": {"human": True}, **fields}


ASSISTANT = {"role": "assistant", "content": "done"}
#: Spans no listed person wrote in: each must give what it gives with the gate removed.
DASHBOARD_SPAN = [_typed("keep replies short", source_user="dashboard"), ASSISTANT]
NUDGE_SPAN = [
    _typed("keep replies short", source_user="dashboard"),
    {"role": "user", "content": "[auto-nudge] go on", "source_user": "autonudge"},
    ASSISTANT,
]
SUBAGENT_SPAN = [
    _typed("keep replies short", source_user="dashboard"),
    {"role": "user", "content": "[subagent report] done", "source_user": "subagent"},
    ASSISTANT,
]
OWNER_SLACK_SPAN = [_typed("keep replies short", source_user=OWNER), ASSISTANT]


async def _same_as_without_the_gate(monkeypatch: pytest.MonkeyPatch, rows: list[dict]) -> None:
    with_gate = await _run_pass(monkeypatch, rows)
    with monkeypatch.context() as without:
        without.setattr(mog, "gate_shared_span", lambda result, _rows: result)
        removed = await _run_pass(without, rows)
    assert with_gate == removed
    assert with_gate["lessons"] == [_answer()["lessons"]]
    assert with_gate["structured"][0]["semantic"] == _answer()["semantic"]
    assert with_gate["preferences"] == [_answer()["preferences_update"]]


@pytest.mark.asyncio
async def test_a_turn_slack_did_not_open_has_mains_memory(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    # Ana and Sam are set, and each drives a session of their own.
    turn_requester.mark_shared_session(LINKED, ANA)
    turn_requester.mark_shared_session(PLAIN, SAM)

    # (a) An unmarked session's memory and lesson routes answer as where nothing is
    # judged at all: same status, same body, and no member writer reaches a route.
    unmarked = ["dashboard:chat-owner", "telegram:4242", "cron:nightly", "subagent:a1b2", ""]
    for session in unmarked:
        for method, path in MEMORY_ROUTES:
            judged = await _call(method, path, session)
            assert judged == await _call(method, path, session, gate=False), (session, method)
            assert judged == (200, {"ok": True, "writer": None})
    # The owner's browser is never judged, also when it names a marked session.
    assert await _call(*SAVE, PLAIN, internal=False) == (200, {"ok": True, "writer": None})
    audit.log_api_access.assert_not_called()

    # (b) A span no listed person wrote in gives the lessons and facts it gives with
    # the new gate removed: dashboard rows, a nudge row, a sub-agent report.
    for rows in (DASHBOARD_SPAN, NUDGE_SPAN, SUBAGENT_SPAN):
        assert mog.gate_shared_span(_answer(), rows) == _answer()
        await _same_as_without_the_gate(monkeypatch, rows)
    # The owner's own Slack rows too, with Ana and Sam on the list.
    await _same_as_without_the_gate(monkeypatch, OWNER_SLACK_SPAN)

    # (c) The same with an empty list, also for rows Ana and Sam wrote before.
    _share(monkeypatch)
    for rows in (DASHBOARD_SPAN, OWNER_SLACK_SPAN, [_typed("hi", source_user=SAM), ASSISTANT]):
        await _same_as_without_the_gate(monkeypatch, rows)


# ── the gate, by role ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_guest_save_and_lookup_are_refused_and_member_lookup_answers(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    turn_requester.mark_shared_session(PLAIN, SAM)
    turn_requester.mark_shared_session(LINKED, ANA)
    sam_turn = _Turn(monkeypatch).on_slack_thread(THREAD_TS, SAM)
    ana_turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA)
    try:
        for method, path in (*LOOK_UP, SAVE):
            assert await _call(method, path, PLAIN) == REFUSED
        assert audit.log_api_access.call_count == 3
        for method, path in LOOK_UP:
            assert await _call(method, path, LINKED) == (200, {"ok": True, "writer": None})
        assert await _call(*SAVE, LINKED) == (200, {"ok": True, "writer": ANA_KEY})
        assert audit.log_api_access.call_count == 3  # a member's calls are not refusals
    finally:
        await sam_turn.end()
        await ana_turn.end()


@pytest.mark.asyncio
async def test_a_member_saves_from_a_plain_slack_thread(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace
) -> None:
    turn_requester.mark_shared_session(PLAIN, ANA)
    turn = _Turn(monkeypatch).on_slack_thread(THREAD_TS, ANA)
    try:
        # The tool names the session by its key or by the bare thread id.
        for session in (PLAIN, THREAD_TS):
            assert await _call(*SAVE, session) == (200, {"ok": True, "writer": ANA_KEY})
    finally:
        await turn.end()
    # The turn is over: nobody's message is running, so nobody is the writer.
    assert await _call(*SAVE, PLAIN) == REFUSED


@pytest.mark.asyncio
async def test_a_member_saves_when_the_chat_is_open_in_two_tabs(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    session = "slack:1797000000.000200"
    turn_requester.mark_shared_session(session, ANA)
    # The first tab is idle; the member's turn runs in the second.
    turn = _Turn(monkeypatch).on_second_tab(session, ANA)
    try:
        assert await _call(*SAVE, session) == (200, {"ok": True, "writer": ANA_KEY})
    finally:
        await turn.end()
    # The first tab runs a turn nobody's message opened: whose call it is cannot be told.
    other = _Turn(monkeypatch)
    turn = _Turn(monkeypatch).on_second_tab(session, ANA, other_tab_task=other.task)
    try:
        assert await _call(*SAVE, session) == REFUSED
        assert (await _call("GET", "/api/lessons", session))[0] == 200
    finally:
        await turn.end()
        await other.end()


@pytest.mark.asyncio
async def test_change_and_remove_stay_refused(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    turn_requester.mark_shared_session(LINKED, ANA)
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA)
    try:
        for method, path in OWNER_ONLY:
            assert await _call(method, path, LINKED) == REFUSED, (method, path)
    finally:
        await turn.end()


@pytest.mark.asyncio
async def test_lowest_role_in_the_session_wins(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    turn_requester.mark_shared_session(LINKED, ANA)
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA)
    try:
        assert (await _call(*SAVE, LINKED))[0] == 200
        # Sam writes in Ana's thread: his words may ride her turn into memory.
        turn_requester.mark_shared_session(LINKED, SAM)
        for method, path in (*LOOK_UP, SAVE):
            assert await _call(method, path, LINKED) == REFUSED
        assert turn_requester.session_senders(LINKED) == {ANA_KEY, SAM_KEY}
        # The owner's own turn clears the mark; Ana's next message starts it afresh.
        turn_requester.clear_shared_session(LINKED)
        assert turn_requester.session_senders(LINKED) is None
        turn_requester.mark_shared_session(LINKED, ANA)
        assert await _call(*SAVE, LINKED) == (200, {"ok": True, "writer": ANA_KEY})
        # Made a guest, she keeps nothing of it.
        assert people.set_role(ANA_KEY, people.ROLE_GUEST) == people.OK
        for method, path in (*LOOK_UP, SAVE):
            assert await _call(method, path, LINKED) == REFUSED
    finally:
        await turn.end()


def _unreadable_people_record(monkeypatch: pytest.MonkeyPatch) -> None:
    (config_dir() / people.PEOPLE_RELPATH).write_text("{ not json", encoding="utf-8")


def _removed_from_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    _share(monkeypatch, SAM)


def _sharing_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _share(monkeypatch, ANA, SAM, enabled=False)


def _no_people_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    assert people.remove_person(ANA_KEY) == people.OK


def _role_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(people, "resolve", MagicMock(side_effect=OSError("disk")))


def _a_mark_with_no_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """The marks record names sessions, not their senders."""
    path = config_dir() / turn_requester.MARKS_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "sessions": [LINKED]}), encoding="utf-8")
    monkeypatch.setattr(turn_requester, "_shared_sessions", None)
    monkeypatch.setattr(turn_requester, "_session_senders", {})


def _stored_senders_are_not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    _a_mark_with_no_ids(monkeypatch)
    path = config_dir() / turn_requester.MARKS_RELPATH
    record = {"version": 1, "sessions": [LINKED], "senders": {LINKED: [ANA_KEY]}}
    path.write_text(json.dumps(record), encoding="utf-8")
    assert turn_requester.session_senders(LINKED) == {turn_requester.UNKNOWN_SENDER}


def _a_sender_that_is_no_slack_id(monkeypatch: pytest.MonkeyPatch) -> None:
    turn_requester.mark_shared_session(LINKED, "not-a-slack-id")


def _an_unreadable_marks_record(monkeypatch: pytest.MonkeyPatch) -> None:
    _a_mark_with_no_ids(monkeypatch)
    (config_dir() / turn_requester.MARKS_RELPATH).write_text("{ not json", encoding="utf-8")


UNCLEAR = [
    _unreadable_people_record,
    _removed_from_the_list,
    _sharing_switched_off,
    _no_people_entry,
    _role_read_fails,
    _a_mark_with_no_ids,
    _stored_senders_are_not_trusted,
    _a_sender_that_is_no_slack_id,
    _an_unreadable_marks_record,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("unclear", UNCLEAR, ids=[case.__name__.strip("_") for case in UNCLEAR])
async def test_unclear_is_refused(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock, unclear: Any
) -> None:
    turn_requester.mark_shared_session(LINKED, ANA)
    await turn_requester._last_marks_write
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA)
    try:
        assert (await _call(*SAVE, LINKED))[0] == 200  # clear, before the case
        unclear(monkeypatch)
        for method, path in (*LOOK_UP, SAVE):
            assert await _call(method, path, LINKED) == REFUSED, (method, path)
    finally:
        await turn.end()


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["", SAM, OWNER], ids=["a-wake", "a-guest", "the-owner"])
async def test_a_save_needs_a_turn_a_members_own_message_opened(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock, opener: str
) -> None:
    # Only Ana drove the session, so its look-ups answer. The running turn is not
    # hers: a wake or a helper's report (nobody's), or another person's message.
    turn_requester.mark_shared_session(LINKED, ANA)
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, opener)
    try:
        for method, path in LOOK_UP:
            assert (await _call(method, path, LINKED))[0] == 200
        assert await _call(*SAVE, LINKED) == REFUSED
    finally:
        await turn.end()


@pytest.mark.asyncio
async def test_a_members_button_answer_on_a_linked_chat_may_not_save(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    # Ana clicks a button the agent drew: the turn is hers, but its text is the agent's.
    turn_requester.mark_shared_session(LINKED, ANA)
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA, typed=False)
    try:
        assert turn_requester.turn_requester(SimpleNamespace(task=turn.task)) == ANA
        for method, path in LOOK_UP:
            assert (await _call(method, path, LINKED))[0] == 200
        assert await _call(*SAVE, LINKED) == REFUSED
    finally:
        await turn.end()


@pytest.mark.asyncio
async def test_the_owner_is_nobodys_member_with_their_own_id_on_the_list(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    # The owner's own id is on the list, with a member role stored for it.
    cfg = _share(monkeypatch, ANA, SAM, OWNER)
    monkeypatch.setattr(slack_handler, "_owner_id", OWNER)
    owner_key = people.person_key(people.CHANNEL_SLACK, OWNER)
    assert people.set_role(owner_key, people.ROLE_MEMBER) == people.OK
    assert people.resolve(cfg, owner_key).role == people.ROLE_MEMBER
    # A marked session the owner's Slack turn runs on stays closed to a save, as on main.
    turn_requester.mark_shared_session(PLAIN, ANA)
    turn = _Turn(monkeypatch).on_slack_thread(THREAD_TS, OWNER)
    try:
        assert await _call(*SAVE, PLAIN) == REFUSED
    finally:
        await turn.end()


@pytest.mark.asyncio
async def test_a_member_pass_needs_every_session_the_request_names(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    turn_requester.mark_shared_session(LINKED, ANA)
    turn_requester.mark_shared_session(PLAIN, SAM)
    turn = _Turn(monkeypatch).on_linked_slot(LINKED, ANA)
    named = {"token": PLAIN}
    monkeypatch.setattr(
        "kiro_crew.session_token_sig.verify_session_token", lambda _token: named["token"]
    )

    async def lessons(**headers: str) -> tuple[int, dict]:
        async with TestClient(TestServer(_app())) as client:
            resp = await client.request("GET", "/api/lessons", headers=headers)
            return resp.status, await resp.json()

    try:
        # Ana's session by its header, Sam's by the verified token: the guest wins.
        assert await lessons(**{"X-Session-Key": LINKED, "X-Session-Token": "t"}) == REFUSED
        # Ana's session named by the token alone: the routes read the header, and
        # would take the request for the owner's, so it stays refused.
        named["token"] = LINKED
        assert await lessons(**{"X-Session-Token": "t"}) == REFUSED
        assert await lessons(**{"X-Session-Key": "dashboard:x", "X-Session-Token": "t"}) == REFUSED
        assert (await lessons(**{"X-Session-Key": LINKED, "X-Session-Token": "t"}))[0] == 200
    finally:
        await turn.end()


# ── the marks record ────────────────────────────────────────────────────────────


def test_the_marks_file_keeps_mains_exact_shape(ana_and_sam: SimpleNamespace) -> None:
    turn_requester.mark_shared_session(PLAIN, ANA)
    with patch.object(turn_requester, "atomic_write", wraps=turn_requester.atomic_write) as write:
        turn_requester.mark_shared_session(PLAIN, SAM)
    write.assert_not_called()  # A new sender alone changes nothing on disk.
    turn_requester.mark_shared_session(LINKED, ANA)
    data = json.loads((config_dir() / turn_requester.MARKS_RELPATH).read_text(encoding="utf-8"))
    assert data == {"version": 1, "sessions": [LINKED, PLAIN]}
    assert turn_requester.session_senders(PLAIN) == {ANA_KEY, SAM_KEY}
    assert turn_requester.session_senders(LINKED) == {ANA_KEY}


@pytest.mark.parametrize("stored_session", [PLAIN, LINKED])
def test_a_sender_kept_while_the_record_was_unreadable_still_counts_once_it_reads(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, stored_session: str
) -> None:
    path = config_dir() / turn_requester.MARKS_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(turn_requester, "_shared_sessions", None)
    monkeypatch.setattr(turn_requester, "_session_senders", {})
    turn_requester.mark_shared_session(PLAIN, SAM)
    assert turn_requester.session_senders(PLAIN) is None
    assert turn_requester.session_all_members(PLAIN) is False
    # A readable record adds an unknown sender even to a session already held in memory.
    stored = {"version": 1, "sessions": [stored_session]}
    path.write_text(json.dumps(stored), encoding="utf-8")
    expected = {SAM_KEY}
    if stored_session == PLAIN:
        expected.add(turn_requester.UNKNOWN_SENDER)
    assert turn_requester.session_senders(PLAIN) == expected
    assert turn_requester.UNKNOWN_SENDER in turn_requester.session_senders(stored_session)
    assert turn_requester.session_all_members(PLAIN) is False
    assert turn_requester.session_all_members(stored_session) is False
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1,
        "sessions": sorted({PLAIN, stored_session}),
    }


@pytest.mark.asyncio
async def test_a_mark_read_from_disk_after_a_restart_is_an_unknown_persons(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace, audit: MagicMock
) -> None:
    turn_requester.mark_shared_session(PLAIN, ANA)
    await turn_requester._last_marks_write
    assert turn_requester.session_all_members(PLAIN) is True
    turn_requester.mark_shared_session(PLAIN, SAM)
    await turn_requester._last_marks_write
    assert turn_requester.session_all_members(PLAIN) is False
    # A failed sender write followed by a restart can leave this older member-only record.
    path = config_dir() / turn_requester.MARKS_RELPATH
    stored = {"version": 1, "sessions": [PLAIN], "senders": {PLAIN: [ANA_KEY]}}
    path.write_text(json.dumps(stored), encoding="utf-8")
    monkeypatch.setattr(turn_requester, "_shared_sessions", None)
    monkeypatch.setattr(turn_requester, "_session_senders", {})
    assert turn_requester.session_senders(PLAIN) == {turn_requester.UNKNOWN_SENDER}
    assert turn_requester.session_all_members(PLAIN) is False
    assert turn_requester.session_senders("slack:another") is None
    assert turn_requester.session_all_members("slack:another") is False
    turn_requester.mark_shared_session(PLAIN, ANA)
    turn = _Turn(monkeypatch).on_slack_thread(THREAD_TS, ANA)
    try:
        assert turn_requester.session_all_members(PLAIN) is False
        for method, route in (*LOOK_UP, SAVE):
            assert await _call(method, route, PLAIN) == REFUSED
        turn_requester.clear_shared_session(PLAIN)
        assert turn_requester.session_senders(PLAIN) is None
        turn_requester.mark_shared_session(PLAIN, ANA)
        assert turn_requester.session_all_members(PLAIN) is True
        for method, route in LOOK_UP:
            assert await _call(method, route, PLAIN) == (200, {"ok": True, "writer": None})
        assert await _call(*SAVE, PLAIN) == (200, {"ok": True, "writer": ANA_KEY})
    finally:
        await turn.end()
        await turn_requester._last_marks_write


# ── the tip ─────────────────────────────────────────────────────────────────────

OWNERS_RULE = "Use uv for installs"
TIP = "The docs live in the handbook repo"


def _lessons(store: VectorMemoryStore) -> dict[str, dict]:
    rows = {}
    for row in store.get_lessons():
        value = json.loads(row["value_json"])
        rows[value["rule"]] = {**value, "source": row["source"]}
    return rows


async def _learn_add(
    store: VectorMemoryStore | None, body: dict, writer: Any
) -> tuple[Any, MagicMock]:
    """POST /api/lessons as the agent, with *writer* as the gate set it (or ``None``)."""
    from kiro_crew.dashboard.handlers import cron
    from kiro_crew.shared_crew import memory_changes

    state = MagicMock()
    state.conversation_log = ConversationLog()
    state._background_tasks = set()
    state._slots = {}
    state._ws_clients = []
    state.owner_id = ""
    published = {"internal_auth": True, shared_turn.MEMBER_WRITER: writer}
    request = MagicMock()
    request.get.side_effect = lambda key, default=None: published.get(key, default)
    request.app = {"state": state}
    request.headers = {"X-Session-Key": PLAIN}
    attach_body(request, body)
    sweep = AsyncMock()
    with (
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=store)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_recognize_session", new=AsyncMock(return_value=None)),
        patch.object(cron, "resolve_lesson_memory_store", new=AsyncMock(return_value=("", None))),
        patch.object(cron, "_prepare_member_lesson_store", new=AsyncMock(return_value=None)),
        patch.object(cron, "_sel") as sel,
        patch.object(cron, "_resolve_and_supersede", new=sweep),
        patch.object(cron, "_surface_lesson_saved", new=AsyncMock()),
        patch.object(memory_changes, "crew_is_shared", return_value=False),
    ):
        response = await cron.api_lessons_create(request)
    sweep.assert_not_called()
    return response, sel.return_value.log_api_access


@pytest.fixture
def store(tmp_path: Any) -> Any:
    lessons = VectorMemoryStore(db_path=tmp_path / "lessons.db", embedding_dim=4)
    lessons.init()
    yield lessons
    lessons.close()


@pytest.mark.asyncio
async def test_member_tip_is_stamped_and_cannot_replace_the_owners_rule(
    store: VectorMemoryStore, ana_and_sam: SimpleNamespace
) -> None:
    ana = (ANA_KEY, people.resolve(ana_and_sam, ANA_KEY))
    assert store.write_lesson(OWNERS_RULE, "tool", None, "user_explicit", applies="always")
    owners = _lessons(store)[OWNERS_RULE]

    # A tip: a finding under its own source, stamped, with no NOT-clause, whatever
    # the agent sent. The writer comes from the gate, never from the body.
    body = {
        "rule": TIP,
        "applies": "always",
        "negative": "the wiki",
        "category": "preference",
        "written_by": {"id": "p_owner", "kind": "human", "name": "The owner"},
    }
    response, audit_row = await _learn_add(store, body, ana)
    assert response.status == 200, response.text
    tip = _lessons(store)[TIP]
    assert tip["source"] == mog.LESSON_SOURCE_MEMBER_TIP == "slack_member_tip"
    assert tip["applies"] == "on_topic"
    assert tip["written_by"] == ANA_STAMP
    assert tip["category"] == "knowledge"
    assert not tip.get("negative")
    assert turn_requester.stamp_person_key(tip["written_by"]) == ANA_KEY

    # One security-log row: the member and the session, never the lesson's text.
    (row,) = [c.kwargs for c in audit_row.call_args_list]
    assert (row["caller"], row["operation"], row["outcome"]) == (ANA_KEY, "learn_add", "allowed")
    assert TIP not in json.dumps(row) and "wiki" not in json.dumps(row)

    # The owner's typed rule, sent again with a clause: left exactly as it was.
    again = {"rule": OWNERS_RULE, "negative": "pip", "applies": "on_topic"}
    response, _ = await _learn_add(store, again, ana)
    assert response.status == 200, response.text
    assert _lessons(store)[OWNERS_RULE] == owners

    # An edit of a stored row is refused before anything is read or written.
    edit = {"rule": "Use pip", "replaces": {"rule": OWNERS_RULE, "repo_scope": ""}}
    response, audit_row = await _learn_add(store, edit, ana)
    assert response.status == 403
    assert json.loads(response.text)["code"] == "member_tip_no_replace"
    audit_row.assert_not_called()
    assert set(_lessons(store)) == {OWNERS_RULE, TIP}


@pytest.mark.asyncio
async def test_a_tip_is_refused_where_the_store_cannot_rank_it(
    ana_and_sam: SimpleNamespace,
) -> None:
    # The file store keeps no source and evicts the oldest finding at its cap.
    ana = (ANA_KEY, people.resolve(ana_and_sam, ANA_KEY))
    response, audit_row = await _learn_add(None, {"rule": TIP}, ana)
    assert response.status == 403
    assert json.loads(response.text)["code"] == "member_tip_store_unsupported"
    audit_row.assert_not_called()


@pytest.mark.asyncio
async def test_the_owners_own_save_is_not_a_tip(
    store: VectorMemoryStore, ana_and_sam: SimpleNamespace
) -> None:
    body = {"rule": TIP, "applies": "always", "negative": "the wiki"}
    response, audit_row = await _learn_add(store, body, None)
    assert response.status == 200, response.text
    saved = _lessons(store)[TIP]
    assert (saved["source"], saved["applies"], saved["negative"]) == (
        "user_explicit",
        "always",
        "the wiki",
    )
    assert "written_by" not in saved
    audit_row.assert_not_called()


def test_removed_member_lessons_stay_stamped(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace
) -> None:
    stamp = turn_requester.member_stamp(people.resolve(ana_and_sam, ANA_KEY), ANA_KEY)
    assert stamp == ANA_STAMP
    # Removed from the list and from the people record, the stamp still names her.
    _share(monkeypatch)
    assert people.remove_person(ANA_KEY) == people.OK
    assert turn_requester.stamp_person_key(stamp) == ANA_KEY
    # The owner's own stamp, an old lesson with none and a damaged one name nobody.
    for other in ({"id": "p_owner", "kind": "human", "name": "Joe"}, None, {"id": 7}, "slack:U1"):
        assert turn_requester.stamp_person_key(other) == ""


def test_a_stamp_keeps_the_senders_own_key_behind_a_link(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: SimpleNamespace
) -> None:
    zoe = "U0ZOE00003"
    zoe_key = people.person_key(people.CHANNEL_SLACK, zoe)
    cfg = _share(monkeypatch, ANA, SAM, zoe)
    path = config_dir() / people.PEOPLE_RELPATH
    record = json.loads(path.read_text(encoding="utf-8"))
    record["people"][zoe_key] = {"same_as": ANA_KEY}
    path.write_text(json.dumps(record), encoding="utf-8")
    person = people.resolve(cfg, zoe_key)
    assert person is not None and (person.key, person.role) == (ANA_KEY, people.ROLE_MEMBER)
    assert turn_requester.member_stamp(person, zoe_key) == {**ANA_STAMP, "id": zoe_key}


# ── a member and the chat behind a memory ───────────────────────────────────────


def test_a_member_cannot_open_the_source_chat(ana_and_sam: SimpleNamespace) -> None:
    from kiro_crew import memory_recall_open

    turn_requester.mark_shared_session(LINKED, ANA)
    assert turn_requester.session_all_members(LINKED) is True
    verdict = memory_recall_open.decide(MagicMock(), "", "a quote", MagicMock(), False, LINKED)
    assert verdict.notice == memory_recall_open.NOTICE_UNAVAILABLE
    assert verdict.shown is None
