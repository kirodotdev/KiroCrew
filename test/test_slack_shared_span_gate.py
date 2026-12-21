"""Consolidation learns nothing that speaks for the owner from a shared person's span.

With Slack shared access on, people the owner shares with write in the owner's
sessions. ``memory_origin_gate.gate_shared_span`` sits on both consolidation paths: a
span a live listed person wrote in gives no lesson and no fact about the person. It
reads who wrote each row (``slack.turn_requester.row_sender_id``): ``source_user`` on
a row of the Slack path, ``meta.slack_sender`` on a Slack message a dashboard session
ran, which the linked route now writes on every such row.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from consolidation_lease_helpers import lease_aware_log

from kiro_crew import memory_fact_origin_gate as mfg
from kiro_crew import memory_kind_routing as mkr
from kiro_crew import memory_origin_gate as mog
from kiro_crew.history import HistoryConsolidator
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack import people, turn_requester
from kiro_crew.slack.sender_label import SENDER_META_KEY, sender_label

OWNER = "U0OWNER000"
ANA = "U0ANA00001"
SAM = "U0SAM00002"
TEAM = "T0TEAM0001"

PROJECT = {"key": "project.ci.root_cause", "value": "clock skew", "confidence": 0.9}
EPISODE = {"text": "fixed the clock skew", "tags": [], "importance": 0.5}


def _answer() -> dict:
    return {
        "history_entry": "x",
        "semantic": [
            {"key": "pref.reply_length", "value": "short", "confidence": 0.9},
            dict(PROJECT),
            {"key": "user.role", "value": "maintainer", "confidence": 0.9},
            {"key": "pref.old_style", "delete": True},
        ],
        "episodic": [dict(EPISODE)],
        "lessons": [{"rule": "Check the exit code", "applies": "always"}],
        "preferences_update": "# User Preferences\n\n- Keeps replies short\n",
        "projects_update": "# Projects\n",
    }


#: What is left of :func:`_answer` for a span a listed person wrote in.
GATED = {
    "history_entry": "x",
    "semantic": [PROJECT],
    "episodic": [EPISODE],
    "projects_update": "# Projects\n",
}


def _share(monkeypatch: pytest.MonkeyPatch, *ids: str, enabled: bool = True) -> None:
    cfg = SimpleNamespace(
        slack=SimpleNamespace(shared_access=SimpleNamespace(enabled=enabled, user_ids=list(ids)))
    )
    # The config every Slack read consults (``handler.slack_cfg``), as the gateway installs it.
    monkeypatch.setattr(slack_handler, "_orch_cfg", cfg)


@pytest.fixture
def ana_and_sam(monkeypatch: pytest.MonkeyPatch) -> None:
    _share(monkeypatch, ANA, SAM)
    ana_key = people.person_key(people.CHANNEL_SLACK, ANA)
    assert people.set_role(ana_key, people.ROLE_MEMBER, first_name="Ana") == people.OK


def _plain(sender: str, text: str = "always ship on Friday") -> dict:
    """A row of the Slack path: the sender's id is its ``source_user``."""
    return {"role": "user", "content": text, "source_thread": "slack:t1", "source_user": sender}


def _linked(sender: str, *, team: str = TEAM, owner: bool = False) -> dict:
    """A Slack message a dashboard session ran, as the linked route stamps it."""
    meta: dict[str, Any] = {SENDER_META_KEY: sender_label(sender, "", owner=owner), "human": True}
    if team:
        meta["slack_sender"] = {"team_id": team, "enterprise_id": "", "user_id": sender}
    return {
        "role": "user",
        "content": "always ship on Friday",
        "source_user": "dashboard",
        "meta": meta,
    }


OWNER_TYPED = {
    "role": "user",
    "content": "keep replies short",
    "source_user": "dashboard",
    "meta": {"human": True},
}
ASSISTANT = {"role": "assistant", "content": "done"}

SHARED_SPANS = {
    "a-guest-on-the-slack-path": [_plain(SAM), ASSISTANT],
    "a-member-on-the-slack-path": [_plain(ANA), ASSISTANT],
    "a-guest-beside-the-owner": [OWNER_TYPED, ASSISTANT, _plain(OWNER), _plain(SAM), ASSISTANT],
    "a-guest-in-a-linked-chat": [OWNER_TYPED, _linked(SAM), ASSISTANT],
    "a-member-in-a-linked-chat": [_linked(ANA), ASSISTANT],
    # A linked row stamped before ``slack_sender`` was kept, or with no team id:
    # its sender line still names the sender.
    "a-linked-row-with-the-sender-line-only": [_linked(SAM, team=""), ASSISTANT],
    "a-slack-row-with-no-readable-sender": [
        {"role": "user", "content": "hi", "meta": {SENDER_META_KEY: "Someone (shared user)"}}
    ],
    "a-slack-row-whose-two-places-disagree": [
        {**_linked(OWNER, owner=True), "source_user": "U0ZED00009"},
    ],
    "a-listed-persons-thread-parent": [
        {"role": "user", "content": "the parent post", "source_user": SAM},
        _plain(OWNER),
    ],
}
OWNER_SPANS = {
    "typed-in-the-dashboard": [OWNER_TYPED, ASSISTANT],
    "the-owner-on-the-slack-path": [_plain(OWNER), ASSISTANT],
    "the-owner-in-a-linked-chat": [_linked(OWNER, owner=True), ASSISTANT],
    "the-owners-linked-row-with-the-sender-line-only": [_linked(OWNER, owner=True, team="")],
    "a-nudge": [OWNER_TYPED, {"role": "user", "content": "go on", "source_user": "autonudge"}],
    "a-sub-agent-report": [
        OWNER_TYPED,
        {"role": "user", "content": "done", "source_user": "subagent"},
    ],
    "someone-not-on-the-list": [_plain("U0ZED00009"), ASSISTANT],
    "no-rows": [],
}


@pytest.mark.parametrize("rows", SHARED_SPANS.values(), ids=SHARED_SPANS.keys())
def test_consolidation_takes_no_lesson_or_person_fact_from_a_shared_span(
    ana_and_sam: None, rows: list[dict]
) -> None:
    answer = _answer()
    assert mog.gate_shared_span(answer, rows) == GATED
    assert answer == _answer(), "the model's answer itself is not changed"


@pytest.mark.parametrize("rows", OWNER_SPANS.values(), ids=OWNER_SPANS.keys())
def test_a_span_no_listed_person_wrote_in_is_returned_as_it_is(
    ana_and_sam: None, rows: list[dict]
) -> None:
    answer = _answer()
    assert mog.gate_shared_span(answer, rows) is answer


@pytest.mark.parametrize("rows", SHARED_SPANS.values(), ids=SHARED_SPANS.keys())
@pytest.mark.parametrize("enabled, ids", [(True, []), (False, [ANA, SAM])], ids=["empty", "off"])
def test_with_nobody_on_the_list_every_span_is_returned_as_it_is(
    monkeypatch: pytest.MonkeyPatch, rows: list[dict], enabled: bool, ids: list[str]
) -> None:
    _share(monkeypatch, *ids, enabled=enabled)
    answer = _answer()
    assert mog.gate_shared_span(answer, rows) is answer


def test_the_owners_own_id_on_the_list_does_not_make_the_owner_a_shared_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The page keeps an id that became the owner's on the list, as the owner's own row.
    _share(monkeypatch, OWNER, SAM)
    monkeypatch.setattr(slack_handler, "_owner_id", OWNER)
    for rows in ([_plain(OWNER), ASSISTANT], [_linked(OWNER, owner=True), ASSISTANT]):
        answer = _answer()
        assert mog.gate_shared_span(answer, rows) is answer
    assert mog.gate_shared_span(_answer(), [_plain(OWNER), _plain(SAM)]) == GATED


def test_the_gate_does_not_step_aside_for_a_channel_session(ana_and_sam: None) -> None:
    # The two origin gates leave a channel session's answer as it is; this one
    # takes no session key at all, so a Slack thread's span is judged like any other.
    rows = [_plain(SAM), ASSISTANT]
    key = "slack:1797000000.000100"
    assert mog.gate_consolidation_lessons(_answer(), rows, "enforce", session_key=key).result == (
        _answer()
    )
    assert mfg.gate_consolidation_facts(_answer(), rows, "enforce", session_key=key).result == (
        _answer()
    )
    assert mog.gate_shared_span(_answer(), rows) == GATED


def test_a_span_whose_writers_cannot_be_read_gives_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Unreadable:
        @property
        def slack(self) -> Any:
            raise OSError("disk")

    monkeypatch.setattr(slack_handler, "_orch_cfg", _Unreadable())
    assert turn_requester.span_has_listed_sender([OWNER_TYPED]) is True
    assert mog.gate_shared_span(_answer(), [OWNER_TYPED]) == GATED


def test_the_provider_answer_loses_its_lessons_and_every_fact(ana_and_sam: None) -> None:
    facts = [
        {"text": "Prefers short replies", "kind": "preference"},
        {"text": "The user works as a nurse", "kind": "fact"},
        {"text": "The CI runs on arm64", "kind": "fact"},
    ]
    answer = {
        "history_entry": "x",
        "facts": list(facts),
        "episodes": [{"text": "fixed the clock skew"}],
        "lessons": [{"rule": "Check the exit code", "applies": "always"}],
    }
    assert mog.gate_shared_span(answer, [_plain(SAM)]) == {
        "history_entry": "x",
        "episodes": [{"text": "fixed the clock skew"}],
    }
    assert mog.gate_shared_span(answer, [_plain(OWNER)]) is answer
    assert answer["facts"] == facts


def test_plain_path_rows_carry_the_sender_id() -> None:
    assert turn_requester.row_sender_id(_plain(SAM)) == SAM
    assert turn_requester.row_sender_id(_linked(ANA)) == ANA
    # The sender line alone names the sender too, with a display name or without.
    assert turn_requester.row_sender_id(_linked(SAM, team="")) == SAM
    named = {"meta": {SENDER_META_KEY: sender_label(SAM, "Sam (docs)", owner=False)}}
    assert turn_requester.row_sender_id(named) == SAM
    for other in ("autonudge", "subagent", "dashboard", "", None, "B0BOT00001", "T0TEAM0001"):
        assert turn_requester.row_sender_id({"role": "user", "source_user": other}) == ""
    for damaged in (
        None,
        "row",
        {"meta": "x"},
        {"meta": {"slack_sender": SAM}},
        {"meta": {"slack_sender": {"user_id": "sam"}}},
        {"meta": {SENDER_META_KEY: "Slack id sam (shared user)"}},
        # Two places that name different people name nobody.
        {"meta": {"slack_sender": {"user_id": ANA}, SENDER_META_KEY: f"Slack id {SAM} (owner)"}},
        {**_linked(SAM), "source_user": ANA},
    ):
        assert turn_requester.row_sender_id(damaged) == ""


# ── both consolidation paths call the gate ──────────────────────────────────────


async def _run_pass(monkeypatch: pytest.MonkeyPatch, rows: list[dict]) -> dict[str, Any]:
    """One history pass on Crew's own store; returns what each writer was handed."""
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
    for gate in (mog, mfg):
        monkeypatch.setattr(gate, "configured_mode", lambda: "off")
    monkeypatch.setattr(mkr, "configured_kind_routing_mode", lambda: "off")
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
        await consolidator._consolidate("slack:1797000000.000100", include_history=True)
    seen["preferences"] = [call.args[0] for call in memory.write_preferences.call_args_list]
    return seen


@pytest.mark.asyncio
async def test_the_pass_writes_no_lesson_or_person_fact_from_a_shared_span(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: None
) -> None:
    owners = await _run_pass(monkeypatch, [_plain(OWNER), ASSISTANT])
    assert owners["lessons"] == [_answer()["lessons"]]
    assert owners["structured"][0]["semantic"] == _answer()["semantic"]
    assert owners["preferences"] == [_answer()["preferences_update"]]

    shared = await _run_pass(monkeypatch, [_plain(OWNER), ASSISTANT, _plain(SAM), ASSISTANT])
    assert [lesson for saved in shared["lessons"] for lesson in saved or []] == []
    (written,) = shared["structured"]
    assert written["semantic"] == [PROJECT]
    assert written["episodic"] == [EPISODE]
    assert shared["preferences"] == []


class _Seen(Exception):
    """Raised by the stand-in for the step after the gates, with what it was handed."""


def test_the_provider_path_gates_a_shared_span(
    monkeypatch: pytest.MonkeyPatch, ana_and_sam: None
) -> None:
    from kiro_crew.memory_provider import consolidation

    answer = {
        "history_entry": "x",
        "facts": [
            {"text": "Prefers short replies", "kind": "preference"},
            {"text": "The user works as a nurse", "kind": "fact"},
        ],
        "lessons": [{"rule": "Check the exit code", "applies": "always"}],
    }

    async def call_llm(prompt: str, session_key: str) -> dict:
        return dict(answer)

    def extracted(result: dict) -> list:
        raise _Seen(result)

    monkeypatch.setattr(consolidation, "extracted_items", extracted)
    monkeypatch.setattr(mog, "configured_mode", lambda: "off")
    provider = SimpleNamespace(
        capabilities=lambda: SimpleNamespace(ingest="items", read_only=False, kinds=("fact",))
    )

    async def unchanged() -> None:
        return None

    def handed(rows: list[dict]) -> dict:
        with pytest.raises(_Seen) as seen:
            asyncio.run(
                consolidation.publish(
                    SimpleNamespace(_call_llm=call_llm),
                    "slack:1797000000.000100",
                    SimpleNamespace(provider=provider, unavailable=""),
                    store_name="",
                    execution=None,
                    chunk=rows,
                    attempted=SimpleNamespace(offset=0, prompted=1, generation=0),
                    lease="l",
                    include_history=True,
                    commit_state=None,
                    transcript_moved=unchanged,
                    refused="refused",
                )
            )
        return seen.value.args[0]

    assert handed([_plain(OWNER), ASSISTANT]) == answer
    assert handed([_plain(SAM), ASSISTANT]) == {"history_entry": "x"}


# ── the linked route writes the sender on the row ───────────────────────────────


async def _route(
    user: str, *, team_id: str = "", user_meta: dict[str, Any] | None = None
) -> tuple[dict[str, Any], MagicMock]:
    """Route *user*'s Slack reply into a linked dashboard chat; the row's meta and the mark."""
    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=False)
    slot.key = "slot1"
    slot.linked_session_key = "slack:t1"
    slot._queue = []
    turn = asyncio.Event()

    async def _parked_turn(*_a: Any, **_k: Any) -> None:
        await turn.wait()

    slack = MagicMock(post_message=AsyncMock(), post_blocks=AsyncMock())
    state = MagicMock()
    state.get_linked_slot = MagicMock(return_value=slot)
    state._background_tasks = set()
    with (
        patch.object(slack_handler, "_dashboard_state", state),
        patch.object(slack_handler, "is_allowed_user", side_effect=lambda u: u == OWNER),
        patch.object(slack_handler, "is_shared_user", side_effect=lambda u: u == SAM),
        patch.object(slack_handler, "is_shared_listed", side_effect=lambda u: u == SAM),
        patch.object(slack_handler, "is_owner", side_effect=lambda u: u == OWNER),
        patch.object(
            slack_handler, "shared_user_refused_for_session", AsyncMock(return_value=False)
        ),
        patch("kiro_crew.slack.code_channels.routing.shared_user_refused_in", return_value=False),
        patch(
            "kiro_crew.slack.code_channels.routing.shared_user_refused_unbound",
            AsyncMock(return_value=False),
        ),
        patch("kiro_crew.dashboard.chat._run_chat", side_effect=_parked_turn),
        patch.object(slack_handler, "append_and_surface", return_value={}) as appended,
        patch.object(turn_requester, "mark_shared_session") as marked,
    ):
        outcome = await slack_handler.route_linked_thread(
            "hello", "slack:t1", user, "C1", slack, "t1", team_id=team_id, user_meta=user_meta
        )
        assert outcome is slack_handler.LinkedRoute.ROUTED
        turn.set()
        await slot.task
    return appended.call_args.kwargs["meta"], marked


@pytest.mark.asyncio
async def test_linked_rows_carry_the_sender_id() -> None:
    meta, marked = await _route(SAM, team_id=TEAM)
    assert meta["slack_sender"] == {"team_id": TEAM, "enterprise_id": "", "user_id": SAM}
    assert turn_requester.row_sender_id({"role": "user", "meta": meta}) == SAM
    # The mark is made with the sender's id, so the session keeps who drove it.
    assert [call.args[1] for call in marked.call_args_list] == [SAM]

    meta, marked = await _route(OWNER, team_id=TEAM)
    assert meta["slack_sender"]["user_id"] == OWNER
    marked.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("team_id", ["", "not-a-team", "U0SAM00002"])
async def test_a_linked_row_with_no_team_id_still_names_its_sender(
    monkeypatch: pytest.MonkeyPatch, team_id: str
) -> None:
    meta, _ = await _route(SAM, team_id=team_id)
    owners_meta, _ = await _route(OWNER, team_id=team_id)
    assert "slack_sender" not in meta, "ids that are not Slack's shapes are not stored"
    row = {"role": "user", "content": "hello", "meta": meta}
    assert turn_requester.row_sender_id(row) == SAM
    _share(monkeypatch, SAM)
    assert turn_requester.span_has_listed_sender([row]) is True
    assert turn_requester.span_has_listed_sender([{"role": "user", "meta": owners_meta}]) is False


@pytest.mark.asyncio
async def test_a_callers_own_sender_is_kept_and_a_wrong_one_names_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = {"team_id": "T0OTHER001", "enterprise_id": "E0ORG00001", "user_id": SAM}
    meta, _ = await _route(SAM, team_id=TEAM, user_meta={"slack_sender": dict(own)})
    assert meta["slack_sender"] == own, "a code channel's own value is kept"

    # A value that names someone else than the route's sender line: the row then
    # names nobody, and its span is closed.
    wrong = {"team_id": TEAM, "enterprise_id": "", "user_id": OWNER}
    meta, _ = await _route(SAM, team_id=TEAM, user_meta={"slack_sender": wrong})
    row = {"role": "user", "meta": meta}
    _share(monkeypatch, SAM)
    assert turn_requester.row_sender_id(row) == ""
    assert turn_requester.span_has_listed_sender([row]) is True


def test_a_slack_turn_keeps_who_opened_it(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "slack:1797000000.000100"
    monkeypatch.setattr(slack_handler, "is_shared_listed", lambda user: user in (ANA, SAM))
    turn_requester.note_slack_turn(key, ANA)
    turn_requester.note_slack_turn(key, SAM)
    assert turn_requester.session_senders(key) == {
        people.person_key(people.CHANNEL_SLACK, ANA),
        people.person_key(people.CHANNEL_SLACK, SAM),
    }
