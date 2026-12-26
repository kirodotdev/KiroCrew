"""A Shared Crew teammate's turn in a session holds the owner's turn rights.

The decision record on teammates in a session:
in a session (a plain dashboard chat or a conductor chat) a teammate's turn is
marked ``_turn_teammate_sent`` and ``deny_override.turn_is_owners`` reads it as the
owner's, for YOLO, Trust, Always allow, Approve for me and deny-rule override cards.
A Bot's chat (``background_tasks.is_bot_slot``) keeps a teammate's turn a
teammate's, and ``_turn_owner_sent`` stays the machine owner's alone, so the
crew-scoped session read and ``crew=`` dispatch do too.

The teammate mark rides beside the owner mark through every seam the owner mark
crosses: ``test_every_owner_mark_site_carries_the_teammate_mark`` walks the
source, so a new seam that carries one and not the other fails here.
"""

from __future__ import annotations

import asyncio
import io
import tokenize
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from teammate_caller import TEAMMATE_INVITE, TEAMMATE_SUBJECT, enable_teammates, publish_teammate

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.deny_override import teammate_steer_keeps_rights, turn_is_owners

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"

#: Who sent a teammate's words (``turn_sender.Senders``): the admitted SSM guest.
WHO = (TEAMMATE_SUBJECT,)

#: Code names of the owner mark, each with the teammate name that must ride beside it.
_PAIRS = {
    "_steer_owner_origin": "_steer_teammate_origin",
    "directive_owner_origin": "directive_teammate_origin",
    "_directive_owner_origin": "_directive_teammate_origin",
}

#: Files that read the owner mark and deliberately NOT the teammate one, and why.
_OWNER_ONLY_READERS = {
    # The crew-scoped session read and `crew=` dispatch stay the owner's.
    "dashboard/handlers_instances_crew_reads.py",
    # A Slack shared-session mark: a channel's surface, unchanged.
    "slack/turn_requester.py",
    # A Bot's home-channel post in the host owner's own verified words: Bot messaging, never
    # a teammate's.
    "dashboard/session_deliver.py",
    # Owner-origin only names the opener; the teammate's is passed as owner_origin too.
    "dashboard/deny_override.py",
    # Session control's Continue: an agent or the gateway asks for it, never a person.
    "dashboard/session_control_parts/turn_control.py",
    # Crew API responses: a token caller, never a teammate's dashboard session.
    "dashboard/crew_api_responses.py",
}


def _code_names(path: Path) -> dict[str, int]:
    """How often each mark name appears as CODE in *path*: names and string keys, no comments."""
    counts: dict[str, int] = {}
    names = set(_PAIRS) | set(_PAIRS.values())
    tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
    prev_significant = None
    for tok in tokens:
        if tok.type == tokenize.NAME and tok.string in names:
            counts[tok.string] = counts.get(tok.string, 0) + 1
        elif tok.type == tokenize.STRING and prev_significant not in (None, tokenize.INDENT):
            # A quoted key (`item.get("_directive_owner_origin")`), never a docstring.
            word = tok.string.strip("\"'")
            if word in names:
                counts[word] = counts.get(word, 0) + 1
        if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT):
            prev_significant = tok.type
        else:
            prev_significant = None if tok.type == tokenize.NEWLINE else prev_significant
    return counts


def test_every_owner_mark_site_carries_the_teammate_mark() -> None:
    """Every module whose code carries the owner mark carries the teammate mark too.

    The steer maps are lockstep maps, popped together: there the counts must match.
    """
    missing: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        counts = _code_names(path)
        for owner, teammate in _PAIRS.items():
            if not counts.get(owner) or rel in _OWNER_ONLY_READERS:
                continue
            if not counts.get(teammate):
                missing.append(f"{rel}: {owner} without {teammate}")
            elif owner == "_steer_owner_origin" and counts[owner] != counts[teammate]:
                missing.append(f"{rel}: {counts[owner]} {owner} but {counts[teammate]} {teammate}")
    assert not missing, "\n".join(missing)


def test_every_call_that_passes_the_owner_mark_passes_the_teammate_mark() -> None:
    """Per call, not per module: a send, steer, queue or turn dispatch that names the
    owner mark names the teammate mark beside it, outside the owner-only readers."""
    import ast

    call_pairs = {
        "_directive_owner_origin": "_directive_teammate_origin",
        "directive_owner_origin": "directive_teammate_origin",
        "owner_origin": "teammate_origin",
    }
    missing: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        if rel in _OWNER_ONLY_READERS:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            names = {kw.arg for kw in node.keywords if kw.arg}
            for owner, teammate in call_pairs.items():
                if owner in names and teammate not in names:
                    missing.append(f"{rel}:{node.lineno}: {owner} without {teammate}")
    assert not missing, "\n".join(missing)


def test_the_walk_sees_the_seams_it_guards() -> None:
    """The walk is not vacuous: the known seams carry both marks."""
    for rel in (
        "dashboard/chat_delivery.py",
        "dashboard/chat_turn/steer_queue.py",
        "dashboard/chat_turn/queue_drain.py",
        "dashboard/slot_queue_repository.py",
        "dashboard/chat_api/chat_send.py",
    ):
        counts = _code_names(SRC / rel)
        assert (
            counts.get("_steer_teammate_origin")
            or counts.get("directive_teammate_origin")
            or (counts.get("_directive_teammate_origin"))
        ), rel


# -- the predicates ------------------------------------------------------------


def _slot(*, key: str = "chat-1", mode: str = "", owner: bool = False, teammate: bool = False):
    return SimpleNamespace(
        key=key,
        mode=mode,
        _turn_owner_sent=owner,
        _turn_teammate_sent=teammate,
        _turn_teammate_who=WHO if teammate else (),
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
    )


def test_a_teammates_turn_in_a_session_holds_the_owners_turn_rights() -> None:
    assert turn_is_owners(_slot(teammate=True)) is True
    assert turn_is_owners(_slot(owner=True)) is True
    assert turn_is_owners(_slot()) is False
    narrowed = _slot(teammate=True)
    narrowed._turn_channel_narrowed = True
    assert turn_is_owners(narrowed) is False, "a channel steer still narrows it"


@pytest.mark.parametrize(
    ("slot", "teammate_origin", "expected"),
    [
        (_slot(owner=True), WHO, True),
        (_slot(teammate=True), WHO, True),
        (_slot(), WHO, False),
        (_slot(owner=True), (), False),
        (_slot(key="member-alpha", mode="member", owner=True), WHO, False),
    ],
    ids=["owner-turn", "teammate-turn", "no-rights", "not-a-teammate", "bot-chat"],
)
def test_a_teammates_steer_keeps_the_rights_only_in_a_session(
    slot, teammate_origin: tuple[str, ...], expected: bool
) -> None:
    assert teammate_steer_keeps_rights(slot, teammate_origin) is expected


def test_a_teammates_turn_never_makes_a_crew_read_or_a_crew_dispatch() -> None:
    from kiro_crew.dashboard.handlers.remote_dispatch_routes import owner_unverifiable_reason
    from kiro_crew.dashboard.handlers_instances_crew_reads import _slot_refusal

    teammate = SimpleNamespace(_turn_owner_sent=False, _turn_teammate_sent=True)
    assert _slot_refusal(teammate) is not None
    assert owner_unverifiable_reason(teammate)
    owner = SimpleNamespace(_turn_owner_sent=True, _turn_teammate_sent=False)
    assert _slot_refusal(owner) is None


# -- the runner: adopt at entry, never in a Bot's chat --------------------------


def _one_turn(state, slot, seen: list[tuple[bool, bool]]):
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    async def _stream(_msg):
        seen.append((slot._turn_owner_sent, slot._turn_teammate_sent))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bot", "user", "expected"),
    [(False, True, True), (True, True, False), (False, False, False)],
    ids=["session", "bot-chat", "not-user-sent"],
)
async def test_the_turn_takes_the_teammate_mark_only_in_a_session(
    tmp_path, monkeypatch, bot: bool, user: bool, expected: bool
) -> None:
    from test_acp_tool_identity import _stub_state

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    # The classifier the entry asks; a Bot's real thread needs its whole member setup.
    from kiro_crew.dashboard import background_tasks

    monkeypatch.setattr(background_tasks, "is_bot_slot", lambda s: bot and s is slot)
    seen: list[tuple[bool, bool]] = []
    _one_turn(state, slot, seen)

    await cr._run_chat(
        state, slot, "hello", _directive_user_origin=user, _directive_teammate_origin=WHO
    )
    assert seen == [(False, expected)], "never the owner mark, the teammate mark in a session"
    assert slot._turn_teammate_sent is False, "the mark ends with the turn"


# -- the delivery seam: steers, requeues, the drain ---------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bot", "keeps"), [(False, True), (True, False)], ids=["session", "bot-chat"]
)
async def test_a_teammates_steer_into_the_owners_turn_keeps_its_rights_in_a_session(
    bot: bool, keeps: bool
) -> None:
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("member-alpha" if bot else "chat-1")
    if bot:
        slot.mode = "member"
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    await chat_delivery.steer_into_running_turn(
        MagicMock(), slot, "go on", user_origin=True, owner_origin=False, teammate_origin=WHO
    )
    assert slot._turn_owner_sent is False, "a crew read stays the owner's"
    assert slot._turn_teammate_sent is keeps
    assert turn_is_owners(slot) is keeps
    assert slot._turn_foreign_steered is (not keeps)
    assert slot._wake_foreign_wrote is True, "the job wake stays marked (2026-12-20)"


@pytest.mark.asyncio
@pytest.mark.parametrize(("bot", "keeps"), [(False, True), (True, False)])
async def test_a_teammates_steer_into_a_turn_nobody_typed_keeps_its_mode_in_a_session(
    bot: bool, keeps: bool
) -> None:
    """A conductor's ``session_send`` turn follows the chat's Trust with no person's mark;
    a teammate's steer there leaves that as the owner's would, and adds no mark."""
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("member-alpha" if bot else "chat-1")
    if bot:
        slot.mode = "member"
    slot._turn_mode_opener = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    with patch("kiro_crew.dashboard.deny_override._crew_is_owners_alone", return_value=False):
        await chat_delivery.steer_into_running_turn(
            MagicMock(), slot, "go on", user_origin=True, owner_origin=False, teammate_origin=WHO
        )
    assert slot._turn_teammate_sent is False, "a turn nobody typed stays nobody's"
    assert slot._turn_foreign_steered is (not keeps)
    assert slot._wake_foreign_wrote is True, "the job wake stays marked"


@pytest.mark.asyncio
@pytest.mark.parametrize("teammate", [False, True])
async def test_a_requeued_steer_carries_the_teammate_mark(tmp_path, teammate: bool) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    text = "steer that never landed"
    slot._pending_steers.append(text)
    slot._steer_user_origin[text] = True
    slot._steer_channel_origin[text] = False
    slot._steer_owner_origin[text] = False
    slot._steer_teammate_origin[text] = WHO if teammate else ()
    slot._steer_admissions[text] = sc.containment_meta(state, slot)

    cr._requeue_unconsumed_steers(state, slot)

    (entry,) = slot._queue
    assert entry.get("_directive_teammate_origin", ()) == (WHO if teammate else ())
    assert entry.get("_directive_owner_origin", False) is False
    assert slot._steer_teammate_origin == {}, "popped in lockstep with the other maps"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marks", "owner", "teammate"),
    [
        (["owner", "owner"], True, False),
        (["owner", "teammate"], False, True),
        (["teammate", "teammate"], False, True),
        (["teammate", "none"], False, False),
    ],
)
async def test_the_drain_reduces_the_teammate_mark_over_every_entry(
    tmp_path, monkeypatch, marks: list[str], owner: bool, teammate: bool
) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.config import KiroCrewConfig

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    for index, mark in enumerate(marks):
        slot.queue_append(
            f"queued {index}",
            directive_user_origin=True,
            directive_owner_origin=mark == "owner",
            directive_teammate_origin=WHO if mark == "teammate" else (),
        )
    seen: list[tuple[bool, bool]] = []

    async def _run(_state, the_slot, _message, **kwargs):
        seen.append(
            (
                kwargs.get("_directive_owner_origin", False),
                kwargs.get("_directive_teammate_origin", ()) == WHO,
            )
        )

    monkeypatch.setattr(cr, "_run_chat", _run)
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = True
    with patch.object(KiroCrewConfig, "load", return_value=config):
        assert await cr._start_next_queued_turn(state, slot) is True
        await slot.task
    assert seen == [(owner, teammate)]


def test_a_restored_entry_never_carries_the_teammate_mark() -> None:
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    (entry,) = sanitize_restored_queue(
        [{"id": "q1", "content": "hi", "_directive_teammate_origin": WHO}]
    )
    assert "_directive_teammate_origin" not in entry


# -- the routes ----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _teammates_admitted(_floor_monkeypatch):
    from kiro_crew.shared_crew import ssm_invites

    enable_teammates(_floor_monkeypatch)
    # The SSM guest the tests name holds a live invite, as an admitted one does.
    _floor_monkeypatch.setattr(
        ssm_invites, "_cache", {TEAMMATE_SUBJECT.partition(":")[2]: {"secret_sha256": "x"}}
    )


def _as_teammate(state) -> web.Application:
    @web.middleware
    async def _mw(request: web.Request, handler):
        publish_teammate(request)
        return await handler(request)

    app = _make_app(state)
    app.middlewares.insert(0, _mw)
    return app


@pytest.mark.asyncio
async def test_a_teammates_send_marks_its_dispatch_as_a_teammates(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    seen: list[dict] = []

    async def fake_run_chat(_st, _sl, _msg, **kwargs):
        seen.append(kwargs)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    async with TestClient(TestServer(_as_teammate(state))) as client:
        resp = await client.post("/api/chat?ws=1", json={"message": "hello", "slot": "s1"})
        assert resp.status == 200
    (kwargs,) = seen
    assert kwargs.get("_directive_owner_origin") is False
    assert kwargs.get("_directive_teammate_origin") == WHO, "who sent it rides beside the mark"


@pytest.mark.asyncio
async def test_the_owners_send_is_never_a_teammates(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    seen: list[dict] = []

    async def fake_run_chat(_st, _sl, _msg, **kwargs):
        seen.append(kwargs)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat?ws=1", json={"message": "hello", "slot": "s1"})
        assert resp.status == 200
    (kwargs,) = seen
    assert kwargs.get("_directive_owner_origin") is True
    assert kwargs.get("_directive_teammate_origin") == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bot", "owner_set"), [(False, True), (True, False)], ids=["session", "bot-chat"]
)
async def test_a_teammates_trust_is_owner_set_only_in_a_session(
    tmp_path, monkeypatch, bot: bool, owner_set: bool
) -> None:
    """Owner-set Trust is what lets Trust answer an override card (``_trust_owner_set``)."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    if bot:
        slot.mode = "member"
    async with TestClient(TestServer(_as_teammate(state))) as client:
        resp = await client.post("/api/chat/mode", json={"mode": "trust", "slot": "s1"})
        assert resp.status == 200, await resp.text()
    assert slot._trust is True
    assert bool(getattr(slot, "_trust_owner_set", False)) is owner_set


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo"])
async def test_a_teammates_mode_pick_keeps_the_job_wake_mark(tmp_path, monkeypatch, mode) -> None:
    from kiro_crew.dashboard import chat_yolo

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_CHAT)
    monkeypatch.setattr(chat_yolo, "pick_refused_off", lambda *_a: False)
    monkeypatch.setattr(chat_yolo, "arm", lambda *_a, **_kw: True)
    monkeypatch.setattr(chat_yolo, "live", lambda _s: True)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._wake_foreign_wrote = True
    async with TestClient(TestServer(_as_teammate(state))) as client:
        resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": "s1"})
        assert resp.status == 200, await resp.text()
    assert slot._wake_foreign_wrote is True
    if mode == "trust":
        assert slot._trust is True
        assert slot._trust_owner_set is True
    else:
        assert slot._mode_own_pick is True


def _mocked(state, *, teammate: bool, method: str = "POST", path: str = "/api/chat/mode"):
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["state"] = state
    request = make_mocked_request(method, path, app=app)
    if teammate:
        publish_teammate(request)
    else:
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = state.owner_id or "local-app"
    return request


def test_a_teammates_pick_is_the_owners_only_in_a_session(tmp_path) -> None:
    from kiro_crew.dashboard.chat_handlers import _teammate_outside_session

    state = _make_state(tmp_path)
    session = state.get_or_create_slot("s1")
    bot = state.get_or_create_slot("bot-1")
    bot.mode = "member"
    teammate = _mocked(state, teammate=True)
    assert _teammate_outside_session(teammate, session) is False
    assert _teammate_outside_session(teammate, bot) is True
    assert (
        _teammate_outside_session(teammate, None) is True
    ), "a gateway-wide pick stays the owner's"
    assert _teammate_outside_session(_mocked(state, teammate=False), bot) is False


def test_a_teammate_presses_all_chats_but_not_the_yolo_scope(tmp_path) -> None:
    from kiro_crew.dashboard import mode_scope

    state = _make_state(tmp_path)
    teammate = _mocked(state, teammate=True)
    assert mode_scope._owner_only(teammate, "all_chats_owner_only", teammate=True) is None
    refused = mode_scope._owner_only(teammate, "yolo_scope_owner_only")
    assert refused is not None and refused.status == 403
    owner = _mocked(state, teammate=False)
    assert mode_scope._owner_only(owner, "yolo_scope_owner_only") is None


@pytest.mark.asyncio
async def test_auth_me_gives_a_teammate_the_tables_owner_only_rows(tmp_path) -> None:
    import json

    from kiro_crew.dashboard.handlers.auth_refresh import api_auth_me

    state = _make_state(tmp_path)
    body = json.loads(
        (await api_auth_me(_mocked(state, teammate=True, method="GET", path="/api/auth/me"))).text
    )
    assert body["owner_ok"] is False
    # The table's answer: a teammate is refused only its owner-only rows.
    assert isinstance(body["owner_only_actions"], list) and body["owner_only_actions"]


def test_a_teammates_all_chats_press_is_audited_under_their_own_name(tmp_path) -> None:
    from teammate_caller import TEAMMATE_SUBJECT

    from kiro_crew.dashboard import mode_scope

    state = _make_state(tmp_path)
    assert mode_scope._press_caller(_mocked(state, teammate=True)) == (
        f"dashboard:all_chats:{TEAMMATE_SUBJECT}"
    )
    assert mode_scope._press_caller(_mocked(state, teammate=False)) == "dashboard:all_chats"


def test_a_teammates_rights_need_a_slot_a_person_drives(tmp_path) -> None:
    from kiro_crew.dashboard.deny_override import is_teammate_session

    state = _make_state(tmp_path)
    session = state.get_or_create_slot("s1")
    linked = state.get_or_create_slot("s2")
    linked._slack_linked = True
    bot = state.get_or_create_slot("bot-1")
    bot.mode = "member"
    assert is_teammate_session(session) is True
    assert is_teammate_session(linked) is False, "a Slack-linked chat is not a session"
    assert is_teammate_session(bot) is False
    assert is_teammate_session(None) is False
    archive = state.get_or_create_slot("s3")
    archive.executor = "remote"
    assert is_teammate_session(archive) is False, "a relay archive is read-only"
    cron_run = state.get_or_create_slot("s4")
    cron_run.cron_run_read_only = True
    assert is_teammate_session(cron_run) is False, "a reopened cron run is read-only"


@pytest.mark.asyncio
async def test_a_teammates_steer_answers_no_card_in_a_slack_linked_chat() -> None:
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._slack_linked = True
    slot._turn_user_sent = True
    slot._turn_owner_sent = True
    client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    client.steer = AsyncMock(return_value=None)
    slot._acp_client = client
    with patch.object(chat_delivery, "reject_approvals_superseded_by_steer") as rejected:
        await chat_delivery.steer_into_running_turn(
            MagicMock(), slot, "go on", user_origin=True, owner_origin=False, teammate_origin=WHO
        )
    rejected.assert_not_called()
    assert slot._turn_teammate_sent is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setup", "refused"),
    [("session", False), ("slack", True), ("bot", True), ("none", True)],
)
async def test_a_teammate_presses_all_chats_only_from_a_session(
    tmp_path, monkeypatch, setup: str, refused: bool
) -> None:
    import json

    from kiro_crew.dashboard import chat_handlers, mode_scope

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    if setup == "slack":
        slot._slack_linked = True
    elif setup == "bot":
        slot.mode = "member"
    request = _mocked(state, teammate=True, path="/api/chat/all-chats-mode")
    body = {"mode": "trust", "slot": "s1" if setup != "none" else ""}

    async def _body(_request):
        return body, None

    reached: list[str] = []

    async def _press(*_a, **_k):
        reached.append("press")
        return web.json_response({"ok": True})

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
    monkeypatch.setattr(mode_scope, "_press_all_chats", _press)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    resp = await mode_scope.api_all_chats_mode(request)
    if refused:
        assert resp.status == 403
        assert json.loads(resp.text)["code"] == "all_chats_owner_only"
        assert reached == []
    else:
        assert reached == ["press"]


def test_the_slot_row_says_where_a_teammate_holds_the_controls(tmp_path) -> None:
    """The picker reads ``teammate_session`` off the row; it matches the server's rule."""
    state = _make_state(tmp_path)
    session = state.get_or_create_slot("s1")
    linked = state.get_or_create_slot("s2")
    linked._slack_linked = True
    bot = state.get_or_create_slot("bot-1")
    bot.mode = "member"
    assert state.serialize_slot(session)["teammate_session"] is True
    assert state.serialize_slot(linked)["teammate_session"] is False
    assert state.serialize_slot(bot)["teammate_session"] is False


def test_a_restored_slot_that_may_be_a_bots_worker_is_not_a_session_until_read(tmp_path) -> None:
    """After a restart the worker set is empty: an unread worker record keeps the rights refused."""
    from kiro_crew.dashboard.deny_override import is_teammate_session
    from kiro_crew.dashboard.state_parts import bot_worker_cap
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.members_parts.member_sessions import _slot_part

    state = _make_state(tmp_path)
    worker = state.get_or_create_slot("w1")
    worker.agent = MATE_WORKER_AGENT
    plain = state.get_or_create_slot("p1")
    assert is_teammate_session(worker) is False
    assert state.serialize_slot(worker)["teammate_session"] is False
    assert is_teammate_session(plain) is True
    # Once its record is read and it is not a Bot's worker, it is a session again.
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    key = _slot_part(slot_history_key(worker))
    bot_worker_cap._RECORDS_READ.add(key)
    try:
        assert is_teammate_session(worker) is True
    finally:
        bot_worker_cap._RECORDS_READ.discard(key)


def test_a_worker_minted_here_is_known_at_once(tmp_path) -> None:
    """``note_new_worker`` reads its record beside the mint, so it is never unresolved."""
    from types import SimpleNamespace as _NS

    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.state_parts import bot_worker_cap
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.members_parts.member_sessions import _slot_part

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("w2")
    slot.agent = MATE_WORKER_AGENT
    key = slot_history_key(slot)
    assert bot_worker_cap.worker_identity_unresolved(slot) is True
    bot_worker_cap.note_new_worker(key, _NS(selection_kind="", member_id="", template_id=""))
    try:
        assert bot_worker_cap.worker_identity_unresolved(slot) is False
    finally:
        bot_worker_cap._RECORDS_READ.discard(_slot_part(key))
        bot_worker_cap._BOT_SESSIONS.pop(_slot_part(key), None)


def test_a_session_a_bot_opened_on_another_template_is_not_a_teammates(tmp_path) -> None:
    """A child a Bot's worker opens on any template runs as the Bot (``_BOT_SESSIONS``)."""
    from types import SimpleNamespace as _NS

    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.deny_override import is_teammate_session
    from kiro_crew.dashboard.state_parts import bot_worker_cap
    from kiro_crew.members_parts.member_sessions import _slot_part

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("child-1")
    slot.agent = "kirocrew-worker"
    key = slot_history_key(slot)
    assert is_teammate_session(slot) is True
    bot_worker_cap.note_new_worker(key, _NS(selection_kind="", member_id="bot-a", template_id=""))
    try:
        assert is_teammate_session(slot) is False
    finally:
        bot_worker_cap._RECORDS_READ.discard(_slot_part(key))
        bot_worker_cap._BOT_SESSIONS.pop(_slot_part(key), None)


@pytest.mark.asyncio
async def test_a_teammates_card_trust_is_audited_under_their_own_name(
    tmp_path, monkeypatch
) -> None:
    import json as _json

    from teammate_caller import TEAMMATE_SUBJECT

    from kiro_crew.dashboard.chat_api import slot_approval

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._wake_foreign_wrote = True
    state.sessions.set_approval_policy = MagicMock()
    import asyncio as _asyncio

    fut = _asyncio.get_running_loop().create_future()
    meta = _json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    slot.register_approval("req-1", fut, slot.append("permission", "Tool", meta))
    calls: list[dict] = []
    audit = MagicMock()
    audit.log_api_access.side_effect = lambda **kw: calls.append(kw)
    monkeypatch.setattr(slot_approval, "sel", lambda: audit, raising=False)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: audit, raising=False)
    body = {
        "action": "trust",
        "request_id": "req-1",
        "origin": "native",
        "request_mid": slot.approval_instance("req-1"),
    }
    async with TestClient(TestServer(_as_teammate(state))) as client:
        resp = await client.post("/api/chat/slots/s1/approve", json=body)
        assert resp.status == 200, await resp.text()
    callers = {c.get("caller") for c in calls if "tool_approval:trust" in str(c.get("operation"))}
    assert callers == {f"dashboard:s1:{TEAMMATE_SUBJECT}"}
    assert slot._wake_foreign_wrote is True
    assert slot._trust_owner_set is True


def test_a_worker_whose_record_could_not_be_read_stays_unresolved(tmp_path) -> None:
    """A revive that read no record (``None``) never marks the slot a session."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.state_parts import bot_worker_cap
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("w3")
    slot.agent = MATE_WORKER_AGENT
    bot_worker_cap.note_new_worker(slot_history_key(slot), None)
    assert bot_worker_cap.worker_identity_unresolved(slot) is True


def test_a_teammates_text_in_a_session_is_not_outside_text(tmp_path) -> None:
    """In a session a teammate's words open a turn that takes the chat's mode; in a
    Bot's chat they do not (``deny_override.opener_is_outside``)."""
    from kiro_crew.dashboard.deny_override import opener_is_outside

    state = _make_state(tmp_path)
    session = state.get_or_create_slot("s1")
    bot = state.get_or_create_slot("bot-1")
    bot.mode = "member"

    def turn(slot, entries=()):
        return SimpleNamespace(
            slot=slot,
            _directive_user_origin=True,
            _directive_owner_origin=False,
            _directive_teammate_origin=() if entries else WHO,
            _queued_entries=entries,
        )

    entry = {
        "_directive_user_origin": True,
        "_directive_owner_origin": False,
        "_directive_teammate_origin": WHO,
    }
    assert opener_is_outside(turn(session)) is False
    assert opener_is_outside(turn(session, (entry,))) is False
    assert opener_is_outside(turn(bot)) is True, "a Bot's chat keeps a teammate's text outside"
    assert opener_is_outside(turn(bot, (entry,))) is True
    another = {**entry, "_directive_teammate_origin": ()}
    assert opener_is_outside(turn(session, (entry, another))) is True, "one outside entry is enough"


async def _press_plan(state, *, teammate: bool, monkeypatch) -> list[str]:
    """The chats an All chats press from session ``s1`` applies to, as the route runs it."""
    from kiro_crew.dashboard import chat_handlers, mode_scope, yolo_migration

    request = _mocked(state, teammate=teammate, path="/api/chat/all-chats-mode")

    async def _body(_request):
        return {"mode": "trust", "slot": "s1"}, None

    reached: list[list[str]] = []

    async def _apply(_state, _mode, _pressed, *, plan, **_kw):
        reached.append(sorted(slot.key for slot, _ in plan))
        return len(plan)

    async def _write(_mode, **_kw):
        return True

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    monkeypatch.setattr(yolo_migration, "cancel", lambda **_k: True)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    monkeypatch.setattr(mode_scope, "_write_default", _write)
    monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
    resp = await mode_scope.api_all_chats_mode(request)
    assert resp.status == 200, resp.text
    (plan,) = reached
    return plan


@pytest.mark.asyncio
async def test_a_teammates_all_chats_press_reaches_exactly_the_owners_chats(
    tmp_path, monkeypatch
) -> None:
    """The maintainer's ruling: a teammate's press in a session changes exactly the
    chats the owner's press does. A Bot's own chat, a session a Bot opened (it follows
    its creator), app, scheduled, channel and Slack chats stay out for both. A session a
    Bot opened whose mode a person then picked by hand has lost the inherited-mode mark
    (``child-1`` here) and is reached by both."""
    from types import SimpleNamespace as _NS

    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.state_parts import bot_worker_cap
    from kiro_crew.members_parts.member_sessions import _slot_part

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    state.get_or_create_slot("owners-other")
    # A Bot's worker whose mode the owner picked by hand: no inherited-mode mark.
    child = state.get_or_create_slot("child-1")
    child.agent = "kirocrew-worker"
    state.get_or_create_slot("bot-thread")._member_approval_seeded = True
    state.get_or_create_slot("cron-chat")._origin = "cron"
    state.get_or_create_slot("slack-chat")._slack_linked = True
    state.get_or_create_slot("app-chat")._app = "some-app"
    # What session_create gives a session a Bot opens: its creator's mode, inherited.
    state.get_or_create_slot("bot-opened")._posture_inherited = True
    key = slot_history_key(child)
    bot_worker_cap.note_new_worker(key, _NS(selection_kind="", member_id="bot-a", template_id=""))
    try:
        owners = await _press_plan(state, teammate=False, monkeypatch=monkeypatch)
        teammates = await _press_plan(state, teammate=True, monkeypatch=monkeypatch)
    finally:
        bot_worker_cap._RECORDS_READ.discard(_slot_part(key))
        bot_worker_cap._BOT_SESSIONS.pop(_slot_part(key), None)
    assert teammates == owners
    assert owners == ["child-1", "owners-other", "s1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("named", "revoked", "saved"),
    [
        ("s1", False, True),
        ("s1", True, False),
        ("bot-1", False, False),
        ("", False, False),
        ("gone", False, False),
    ],
    ids=["session", "revoked", "bot-chat", "no-session", "unknown"],
)
async def test_a_teammate_saves_the_new_chat_default_only_from_a_session(
    tmp_path, named: str, revoked: bool, saved: bool
) -> None:
    """A teammate saves the new-chat default alone, as the owner does, only from a
    session and while their access stands, audited under their own name."""
    from kiro_crew.dashboard.handlers import files as files_mod
    from kiro_crew.shared_crew import ssm_invites

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    state.get_or_create_slot("bot-1").mode = "member"
    if revoked:
        ssm_invites._cache.pop(TEAMMATE_INVITE)  # type: ignore[union-attr]
    app = _as_teammate(state)
    app.router.add_put("/api/dashboard/config-test", files_mod.api_dashboard_config)
    body: dict = {"default_approval_mode": "trust"}
    if named:
        body["slot"] = named
    audits: list[dict] = []
    sel = MagicMock()
    sel.log_api_access.side_effect = lambda **kw: audits.append(kw)
    with (
        patch("kiro_crew.config.loader.config_path", return_value=path),
        patch("kiro_crew.sel.sel", return_value=sel),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.put("/api/dashboard/config-test", json=body)
            answer = await resp.json()
    if saved:
        assert resp.status == 200, answer
        assert '"trust"' in path.read_text(encoding="utf-8")
        (audit,) = [a for a in audits if a["operation"].startswith("default_approval_mode")]
        assert audit["caller"] == f"dashboard:default_approval_mode:{TEAMMATE_SUBJECT}"
        assert audit["resources"] == "s1"
    else:
        assert resp.status == 403
        assert answer["code"] == "default_approval_mode_owner_only"
        assert "default_approval_mode" not in path.read_text(encoding="utf-8")


def test_a_continue_after_the_owners_regenerate_keeps_a_teammates_request_in_mode(
    tmp_path,
) -> None:
    """A teammate's prompt in a session, the owner's Regenerate of it, a Stop, then a
    Continue: the Continue still takes the chat's mode. An outside replay still marks
    the row outside (``outside_text.note_row``)."""
    from teammate_caller import TEAMMATE_ALIAS, TEAMMATE_INVITE

    from kiro_crew.dashboard import outside_text
    from kiro_crew.dashboard.archived_prefix import request_marks
    from kiro_crew.shared_crew.attribution import author_stamp
    from kiro_crew.shared_crew.identity import ssm_principal

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    author = author_stamp(ssm_principal(TEAMMATE_INVITE, TEAMMATE_ALIAS))
    row = {"role": "user", "content": "do it", "meta": {"author": author}}

    def outside(rows) -> bool:
        return request_marks(reversed(rows), "", SimpleNamespace(key="s")).is_outside()

    assert outside([row]) is True, "an unmarked row reads its author"

    def turn(*, teammate: bool, owner: bool, outside: bool = False):
        slot._turn_teammate_sent = teammate
        slot._turn_teammate_who = WHO if teammate else ()
        return SimpleNamespace(
            slot=slot,
            _directive_user_origin=True,
            _directive_owner_origin=owner,
            _directive_teammate_origin=WHO if teammate else (),
            _outside_text=outside,
            _queued_entries=(),
        )

    outside_text.note_row(turn(teammate=True, owner=False), row)  # the teammate's prompt
    outside_text.note_row(turn(teammate=False, owner=True), row)  # the owner's Regenerate
    # Stop changes no row; the Continue reads the request it continues.
    assert outside([row]) is False
    outside_text.note_row(turn(teammate=False, owner=False, outside=True), row)
    assert outside([row]) is True, "an outside replay still says so"


@pytest.mark.parametrize("teammate", [False, True])
def test_a_teammates_approve_for_me_press_is_audited_under_their_own_name(
    monkeypatch, teammate: bool
) -> None:
    """The Approve for me switch names who pressed it, as a mode pick does."""
    from aiohttp.test_utils import TestClient, TestServer
    from teammate_caller import TEAMMATE_SUBJECT

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_effort
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

    callers: list[str] = []

    def _deny(*, caller, **_kw):
        callers.append(caller)
        return web.json_response({"ok": False}, status=403)

    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(chat_handlers, "approve_for_me_offered_on", lambda _slot: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(chat_handlers, "approve_for_me_permitted", lambda: False)
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
    monkeypatch.setattr(chat_handlers, "_deny_approval_mode", _deny)
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    slot = _ChatSlot("test")
    state = MagicMock()
    state._slots = {slot.key: slot}
    state.sessions.get_provider = MagicMock(return_value=None)
    state._approve_for_me_keys = set()

    @web.middleware
    async def _who(request: web.Request, handler):
        if teammate:
            publish_teammate(request)
        else:
            request["app"] = ""
            request["is_dashboard_user"] = True
            request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_who])
    app["state"] = state
    app.router.add_post(
        "/api/chat/slots/{slot}/approve-for-me", chat_handlers.api_chat_slot_approve_for_me
    )

    async def _run() -> int:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/test/approve-for-me", json={"enabled": True})
            return resp.status

    assert asyncio.run(_run()) == 403
    expected = (
        f"dashboard:approve_for_me:{TEAMMATE_SUBJECT}" if teammate else "dashboard:approve_for_me"
    )
    assert callers == [expected]


@pytest.mark.asyncio
async def test_a_revoked_teammates_all_chats_press_is_refused(tmp_path, monkeypatch) -> None:
    import json

    from kiro_crew.dashboard import chat_handlers, mode_scope
    from kiro_crew.shared_crew import ssm_invites

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    ssm_invites._cache.pop(TEAMMATE_INVITE)  # type: ignore[union-attr]
    request = _mocked(state, teammate=True, path="/api/chat/all-chats-mode")

    async def _body(_request):
        return {"mode": "trust", "slot": "s1"}, None

    press = AsyncMock()
    monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
    monkeypatch.setattr(mode_scope, "_press_all_chats", press)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True)
    resp = await mode_scope.api_all_chats_mode(request)
    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "all_chats_owner_only"
    press.assert_not_called()


@pytest.mark.asyncio
async def test_a_teammates_all_chats_press_revoked_while_it_waits_writes_nothing(
    tmp_path, monkeypatch
) -> None:
    """Their access was checked before the press waited on the All chats lock; a revoke
    meanwhile is checked again at the write (``deny_override.teammate_still_acting``)."""
    from kiro_crew.dashboard import chat_handlers, mode_scope, yolo_migration
    from kiro_crew.shared_crew import ssm_invites

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    request = _mocked(state, teammate=True, path="/api/chat/all-chats-mode")

    async def _body(_request):
        return {"mode": "trust", "slot": "s1"}, None

    wrote: list[str] = []

    async def _write(mode, **_kw):
        wrote.append(mode)
        return True

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    monkeypatch.setattr(yolo_migration, "cancel", lambda **_k: True)
    monkeypatch.setattr(mode_scope, "_write_default", _write)
    lock = mode_scope._all_chats_lock(state)
    await lock.acquire()
    press = asyncio.ensure_future(mode_scope.api_all_chats_mode(request))
    await asyncio.sleep(0)
    for _ in range(20):
        await asyncio.sleep(0)
    ssm_invites._cache.pop(TEAMMATE_INVITE)  # type: ignore[union-attr]
    lock.release()
    resp = await press
    assert resp.status == 403, resp.text
    assert wrote == []


@pytest.mark.asyncio
async def test_a_teammates_default_save_revoked_while_it_waits_writes_nothing(
    tmp_path, monkeypatch
) -> None:
    """Checked again under the config lock, right before the write."""
    from kiro_crew.dashboard.handlers import files as files_mod
    from kiro_crew.shared_crew import ssm_invites

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    app = _as_teammate(state)
    app.router.add_put("/api/dashboard/config-test", files_mod.api_dashboard_config)
    from kiro_crew.dashboard.handlers import agents as agents_mod

    real_lock = agents_mod._get_config_lock

    class _RevokingLock:
        async def __aenter__(self):
            ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
            return await real_lock().__aenter__()

        async def __aexit__(self, *exc):
            return await real_lock().__aexit__(*exc)

    monkeypatch.setattr(agents_mod, "_get_config_lock", lambda: _RevokingLock())
    with patch("kiro_crew.config.loader.config_path", return_value=path):
        async with TestClient(TestServer(app)) as client:
            resp = await client.put(
                "/api/dashboard/config-test", json={"default_approval_mode": "trust", "slot": "s1"}
            )
            answer = await resp.json()
    assert resp.status == 403, answer
    assert "default_approval_mode" not in path.read_text(encoding="utf-8")


def test_a_teammates_pick_ends_at_its_next_fence_once_their_access_ends(tmp_path) -> None:
    """The pick's own fence (``Pick.is_newest``), which its writes ask after each wait,
    also asks the teammate recheck, so a revoke during a pick's save ends it there."""
    from kiro_crew.dashboard import mode_scope

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    admitted = [True]
    pick = mode_scope.begin_pick(state, slot, own=True, still=lambda: admitted[0])
    assert pick.is_newest() is True
    admitted[0] = False
    assert pick.is_newest() is False
    every = mode_scope.begin_pick(state, None, still=lambda: admitted[0])
    assert every.is_newest() is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "off"])
async def test_a_teammates_all_chats_press_revoked_while_it_plans_writes_nothing(
    tmp_path, monkeypatch, mode
) -> None:
    """After the lock the press still waits (the old-YOLO move, its plan, the config
    lock): a revoke there leaves the default and every chat as they were."""
    from kiro_crew.dashboard import chat_handlers, mode_scope, yolo_migration
    from kiro_crew.shared_crew import ssm_invites

    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    request = _mocked(state, teammate=True, path="/api/chat/all-chats-mode")

    async def _body(_request):
        return {"mode": mode, "slot": "s1"}, None

    def _cancel_then_revoke(still=None, undo=None) -> bool:
        ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
        return True

    wrote: list[str] = []
    applied: list[str] = []

    async def _write(m, still=None, expected=None, audit=None):
        if still is None or still():
            wrote.append(m)
            return True
        return None

    async def _apply(*_a, **_kw):
        applied.append("x")
        return 0

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _body)
    monkeypatch.setattr(mode_scope.chat_yolo, "scope", lambda: mode_scope.chat_yolo.SCOPE_OFF)
    monkeypatch.setattr("kiro_crew.approval_mode_policy.session_mode_permitted", lambda _m: True)
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *_a: False)
    monkeypatch.setattr(yolo_migration, "cancel", _cancel_then_revoke)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    monkeypatch.setattr(mode_scope, "_write_default", _write)
    monkeypatch.setattr(mode_scope, "apply_all_chats", _apply)
    resp = await mode_scope.api_all_chats_mode(request)
    assert resp.status == 403, resp.text
    assert wrote == [] and applied == []


@pytest.mark.asyncio
async def test_a_teammates_default_save_whose_session_closed_while_it_waits_writes_nothing(
    tmp_path, monkeypatch
) -> None:
    """The session the save was admitted from is the one checked at the write: closed
    meanwhile (or replaced by another chat of that name), nothing is written."""
    from kiro_crew.dashboard.handlers import agents as agents_mod
    from kiro_crew.dashboard.handlers import files as files_mod

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    app = _as_teammate(state)
    app.router.add_put("/api/dashboard/config-test", files_mod.api_dashboard_config)
    real_lock = agents_mod._get_config_lock

    class _ClosingLock:
        async def __aenter__(self):
            state._slots.pop("s1", None)
            state.get_or_create_slot("s1")  # a new chat under the same name
            return await real_lock().__aenter__()

        async def __aexit__(self, *exc):
            return await real_lock().__aexit__(*exc)

    monkeypatch.setattr(agents_mod, "_get_config_lock", lambda: _ClosingLock())
    with patch("kiro_crew.config.loader.config_path", return_value=path):
        async with TestClient(TestServer(app)) as client:
            resp = await client.put(
                "/api/dashboard/config-test", json={"default_approval_mode": "trust", "slot": "s1"}
            )
            answer = await resp.json()
    assert resp.status == 403, answer
    assert "default_approval_mode" not in path.read_text(encoding="utf-8")


def test_a_steer_ends_the_runs_following_and_notes_the_late_redirect() -> None:
    """Both halves of ending a run's following (``stop_following_chat_mode``): the
    run's own flag and its taken-back pre-steer mark, and main's late-answer redirect."""
    from kiro_crew.dashboard.deny_override import stop_following_chat_mode

    redirected: list[bool] = []
    late = SimpleNamespace(note_redirected=lambda: redirected.append(True))
    info = SimpleNamespace(
        _deny_follows_chat_mode=True, _pre_steer=(("ssm:x",), True), _late_approvals=late
    )
    state = SimpleNamespace(subagents=SimpleNamespace(_agents={"r1": info}))
    stop_following_chat_mode(state, "r1")
    assert info._deny_follows_chat_mode is False
    assert info._pre_steer == (("ssm:x",), False)
    assert redirected == [True]


def _cancelled_sync(*_a, **_k):
    raise asyncio.CancelledError  # gateway shutdown, after the file was replaced


@pytest.mark.asyncio
async def test_a_teammates_default_save_cancelled_after_the_write_keeps_its_audit(
    tmp_path, monkeypatch
) -> None:
    """The attributed record belongs to the write that landed: a cancel during the
    directory sync, after the file is replaced, still names the teammate."""
    from kiro_crew.dashboard.handlers import files as files_mod

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    app = _as_teammate(state)
    app.router.add_put("/api/dashboard/config-test", files_mod.api_dashboard_config)
    monkeypatch.setattr(files_mod, "fsync_dir", _cancelled_sync)
    audits: list[dict] = []
    sel = MagicMock()
    sel.log_api_access.side_effect = lambda **kw: audits.append(kw)
    with (
        patch("kiro_crew.config.loader.config_path", return_value=path),
        patch("kiro_crew.sel.sel", return_value=sel),
    ):
        async with TestClient(TestServer(app)) as client:
            try:
                await client.put(
                    "/api/dashboard/config-test",
                    json={"default_approval_mode": "trust", "slot": "s1"},
                )
            except Exception:  # noqa: BLE001 -- the cancelled handler answers nothing
                pass
    assert '"trust"' in path.read_text(encoding="utf-8")
    (audit,) = [a for a in audits if a["operation"] == "default_approval_mode:trust"]
    assert audit["caller"] == f"dashboard:default_approval_mode:{TEAMMATE_SUBJECT}"


@pytest.mark.asyncio
async def test_an_all_chats_default_cancelled_after_the_write_keeps_its_audit(
    tmp_path, monkeypatch
) -> None:
    """The press's record is made by the writer once the file is replaced, so a cancel
    during the directory sync still leaves it."""
    from kiro_crew import atomic_write
    from kiro_crew.dashboard import mode_scope

    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(atomic_write, "fsync_dir", _cancelled_sync)
    recorded: list[str] = []
    with (
        patch("kiro_crew.config.loader.config_path", return_value=path),
        patch("kiro_crew.config.loader_locations.config_path", return_value=path),
        pytest.raises(asyncio.CancelledError),
    ):
        await mode_scope._write_default("trust", audit=lambda: recorded.append("trust"))
    assert recorded == ["trust"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "normal"])
async def test_a_teammates_pick_revoked_while_its_body_is_read_changes_nothing(
    tmp_path, monkeypatch, mode
) -> None:
    """Revoked during the body read, the pick is no owner's pick and no admitted one:
    it ends at its first fence, so neither Trust nor the chat's mode is written."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.shared_crew import ssm_invites

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._trust = mode == "normal"
    real = chat_handlers.read_bounded_json

    async def _revoked_while_read(request):
        ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
        return await real(request)

    monkeypatch.setattr(chat_handlers, "read_bounded_json", _revoked_while_read)
    async with TestClient(TestServer(_as_teammate(state))) as client:
        resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": "s1"})
    assert resp.status == 403, await resp.text()
    assert slot._trust is (mode == "normal")


@pytest.mark.asyncio
async def test_a_teammates_default_save_refused_after_the_drop_puts_the_move_back(
    tmp_path, monkeypatch
) -> None:
    """Revoked between the old-YOLO move's drop and the config write: 403, the default
    unchanged, and the move pending again as it was."""
    from kiro_crew import kept_grants
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.dashboard.handlers import agents as agents_mod
    from kiro_crew.dashboard.handlers import files as files_mod
    from kiro_crew.shared_crew import ssm_invites

    def commit(_rec, _kind, _body, **kw):
        kw["publish"]()
        return True

    monkeypatch.setattr(kept_grants, "boot_verdict", lambda: "")
    monkeypatch.setattr(kept_grants, "read_record", lambda *_a: {"apply": True, "notice": False})
    monkeypatch.setattr(kept_grants, "commit_then_publish", commit)
    for name, value in (("_cached", None), ("_pressed", False), ("_drop_unsaved", False)):
        monkeypatch.setattr(yolo_migration, name, value)
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    state = _make_state(tmp_path)
    state.get_or_create_slot("s1")
    app = _as_teammate(state)
    app.router.add_put("/api/dashboard/config-test", files_mod.api_dashboard_config)
    real_lock = agents_mod._get_config_lock

    class _RevokingLock:
        async def __aenter__(self):
            ssm_invites._cache.pop(TEAMMATE_INVITE, None)  # type: ignore[union-attr]
            return await real_lock().__aenter__()

        async def __aexit__(self, *exc):
            return await real_lock().__aexit__(*exc)

    monkeypatch.setattr(agents_mod, "_get_config_lock", lambda: _RevokingLock())
    with patch("kiro_crew.config.loader.config_path", return_value=path):
        async with TestClient(TestServer(app)) as client:
            resp = await client.put(
                "/api/dashboard/config-test", json={"default_approval_mode": "trust", "slot": "s1"}
            )
    assert resp.status == 403
    assert "default_approval_mode" not in path.read_text(encoding="utf-8")
    assert yolo_migration.pending() is True
