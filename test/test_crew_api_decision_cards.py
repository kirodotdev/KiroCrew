"""The owner's decision card routes: only the host owner lists, reads and answers a Bot's
decision cards, and an answer is the send the dashboard's own answer is."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (
    _add_routes,
    _answer,
    _decision_rows,
    _fields,
    _locked,
    _open,
    _store,
    env,
)
from test_crew_api_approvals import AS_OWNER, OWNER, _identity
from test_crew_api_events_sse import _Stream

from kiro_crew.dashboard import (
    chat_handlers,
    crew_api_app_chats,
)
from kiro_crew.dashboard import crew_api_chat_items as chat_items
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import (
    crew_api_chat_rows,
)
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import (
    crew_api_decision_card_events,
    crew_api_decision_cards,
)
from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import (
    decision_card_document,
    decision_card_images,
    decision_cards,
    decision_cards_gate,
    goal_reminder,
)
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog
from kiro_crew.dashboard.handlers import members_thread
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.dashboard.token_secret import _get_secret
from kiro_crew.shared_crew.attribution import MESSAGE_AUTHOR_META_KEY
from kiro_crew.shared_crew.identity import local_operator_principal
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until

__all__ = ["env"]

LIST = "/v1/crew/owner/decision-cards"
PLANTED = github_classic(seed=61)
FINAL = [
    {"id": "drop", "label": "Delete it", "final": True},
    {"id": "keep", "label": "Keep it"},
]
NOT_THE_OWNER = {
    "teammate": {"X-Test-User": "mate", "X-Test-Teammate": "mate@example.com"},
    "app": {"X-Test-User": "notely", "X-Test-App": "notely"},
    "internal": {"X-Test-Internal": "1"},
    "stranger": {"X-Test-User": "someone"},
}


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest_asyncio.fixture
async def api(env):
    """One gateway with the Crew API and the dashboard's own routes over one card store."""
    state, slot, other, turns, _frames, _app = env
    state.owner_id = OWNER
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    _add_routes(app)
    async with TestClient(TestServer(app)) as client:
        yield SimpleNamespace(client=client, state=state, slot=slot, other=other, turns=turns)


def _chat_of(slot: Any) -> str:
    key = crew_api_chat_rows.id_key(_get_secret())
    return crew_api_chat_rows.chat_id(key, str(slot_history_key(slot)))


async def _get(api: Any, path: str = LIST, **params: str) -> tuple[int, dict[str, Any]]:
    response = await api.client.get(path, params=params, headers=AS_OWNER)
    assert response.headers["Cache-Control"] == "no-store"
    return response.status, await response.json()


def _body(api: Any, rec: dict[str, Any], answer_id: str = "b", **extra: Any) -> dict[str, Any]:
    named = {"chat": _chat_of(api.slot), "open_id": rec["open_id"]}
    return {**named, "action": "choose", "answer_id": answer_id, **extra}


async def _post(api: Any, rec: dict[str, Any], body: Any, **headers: str) -> tuple[int, Any]:
    response = await api.client.post(
        f"{LIST}/{rec['card_id']}/answer", json=body, headers={**AS_OWNER, **headers}
    )
    assert response.headers["Cache-Control"] == "no-store"
    return response.status, await response.json()


def _code(body: dict[str, Any]) -> str:
    return body["error"]["code"]


# -- who ---------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("who", NOT_THE_OWNER)
@pytest.mark.parametrize("on", [True, False])
async def test_only_the_host_owner_reaches_a_card(api, monkeypatch, who, on):
    rec = await _open(api.state, api.slot)
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: on)
    for method, path in (
        ("GET", LIST),
        ("GET", f"{LIST}/{rec['card_id']}"),
        ("GET", f"{LIST}/{rec['card_id']}/pictures/x.webp"),
        ("POST", f"{LIST}/{rec['card_id']}/answer"),
    ):
        sent = {"json": _body(api, rec)} if method == "POST" else {}
        response = await api.client.request(method, path, headers=NOT_THE_OWNER[who], **sent)
        assert response.status == 403, (method, path)
        assert rec["title"] not in await response.text()
    assert not _decision_rows(api.slot)


async def _features(api: Any) -> dict[str, bool]:
    response = await api.client.get("/v1/crew/capabilities", headers=AS_OWNER)
    assert response.status == 200
    return (await response.json())["features"]


@pytest.mark.asyncio
async def test_off_is_a_422_and_the_store_is_not_loaded(api, monkeypatch):
    rec = await _open(api.state, api.slot)
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: False)

    async def never(state):
        raise AssertionError("the store was loaded")

    monkeypatch.setattr(decision_cards, "ready", never)
    answers = [await _get(api), await _get(api, f"{LIST}/{rec['card_id']}")]
    answers.append(await _post(api, rec, _body(api, rec)))
    assert [(status, _code(body)) for status, body in answers] == [
        (422, "capability_unavailable")
    ] * 3
    assert (await _features(api))["decision_cards"] is False


@pytest.mark.asyncio
async def test_the_owner_reads_the_feature_as_on(api):
    assert (await _features(api))["decision_cards"] is True


# -- list and read -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_list_gives_open_cards_page_by_page(api):
    recs = [await _open(api.state, api.slot, title=f"Card {n}?") for n in range(3)]
    status, body = await _get(api, limit="2")
    assert status == 200
    assert [c["id"] for c in body["data"]] == [r["card_id"] for r in recs[:2]]
    assert body["has_more"] is True and body["first_id"] == recs[0]["card_id"]
    _status, rest = await _get(api, after=body["last_id"])
    assert [c["id"] for c in rest["data"]] == [recs[2]["card_id"]] and rest["has_more"] is False
    for wrong in ({"limit": "0"}, {"limit": "101"}, {"limit": "x"}, {"after": "nope"}):
        status, refused = await _get(api, **wrong)
        assert (status, _code(refused)) == (400, "invalid_request")


@pytest.mark.asyncio
async def test_a_card_says_what_a_client_draws_and_nothing_internal(api):
    rec = await _open(api.state, api.slot, answers=FINAL, subtitle="Since May")
    _status, body = await _get(api)
    [card] = body["data"]
    assert card["chat"] == _chat_of(api.slot)
    assert (card["bot"], card["open_id"], card["subtitle"]) == ("ada", rec["open_id"], "Since May")
    assert card["answers"][0] == {
        "id": "drop",
        "label": "Delete it",
        "recommended": False,
        "final": True,
        "has_picture": False,
    }
    assert card["expires_at"] - card["created_at"] == decision_cards.CARD_TTL_SECS
    assert not {"slot", "session_key", "transcript", "status", "owner_kind"} & set(card)


@pytest.mark.asyncio
async def test_a_draft_does_not_exist_here(api):
    rec = await _open(api.state, api.slot)
    rec["status"], rec["opens_at"] = decision_cards.STATUS_DRAFT, rec["expires"]
    assert (await _get(api))[1]["data"] == []
    for status, body in (
        await _get(api, f"{LIST}/{rec['card_id']}"),
        await _get(api, f"{LIST}/{rec['card_id']}/pictures/x.webp"),
        await _post(api, rec, _body(api, rec)),
    ):
        assert (status, _code(body)) == (404, "decision_card_not_found")
    assert not api.turns


@pytest.mark.asyncio
async def test_a_card_being_answered_is_a_409(api):
    rec = await _open(api.state, api.slot)
    rec["status"] = decision_cards.STATUS_SENDING
    for path in ("", "/pictures/x.webp"):
        status, body = await _get(api, f"{LIST}/{rec['card_id']}{path}")
        assert (status, _code(body)) == (409, "decision_card_answering")


@pytest.mark.asyncio
async def test_a_picture_is_only_one_the_card_names(api):
    rec = await _open(api.state, api.slot)
    store = decision_cards.store_for(api.state)
    mine, theirs = "a" * 32 + ".webp", "b" * 32 + ".webp"
    store.pictures.folder.mkdir(parents=True, exist_ok=True)
    for name in (mine, theirs):
        (store.pictures.folder / name).write_bytes(b"RIFFxxxxWEBP")
    rec["images"] = [{"file": mine, "width": 4, "height": 3, "caption": "Now"}]
    rec["media"] = {"pictures": {"a": decision_card_images.REF + mine, "b": "data:image/png;x"}}
    _status, card = await _get(api, f"{LIST}/{rec['card_id']}")
    assert card["images"] == [{"name": mine, "width": 4, "height": 3, "caption": "Now"}]
    assert card["answer_pictures"] == {"a": {"name": mine}, "b": {"data_url": "data:image/png;x"}}
    found = await api.client.get(f"{LIST}/{rec['card_id']}/pictures/{mine}", headers=AS_OWNER)
    assert found.status == 200 and found.content_type == "image/webp"
    assert found.headers["Cache-Control"] == "no-store"
    status, body = await _get(api, f"{LIST}/{rec['card_id']}/pictures/{theirs}")
    assert (status, _code(body)) == (404, "decision_card_not_found")


# -- the page ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_plain_page_is_a_locked_document_with_no_link_to_press(api):
    page = '<p>See <a href="https://example.com/?a=1&amp;b=2">the run</a> &lt;now&gt;</p>'
    rec = await _open(api.state, api.slot, body_html=page)
    _status, card = await _get(api, f"{LIST}/{rec['card_id']}")
    html = card["page"]["html"]
    assert card["page"]["drawn"] is False
    assert f'http-equiv="Content-Security-Policy" content="{decision_card_document.POLICY}"' in html
    assert html.index("Content-Security-Policy") < html.index("<style>") < html.index("<body>")
    assert "href" not in html and "<a" not in html
    assert "the run (https://example.com/?a=1&amp;b=2) &lt;now&gt;</p>" in html


def test_a_drawn_page_keeps_its_drawing_under_the_same_lock():
    body = '<style>b{color:var(--accent)}</style><div class="x"><b>12</b></div>'
    look = {"surface": "#000000", "ink": "#ffffff", "muted": "#cccccc", "accent": "#ffaa00"}
    html = decision_card_document.whole_page({"body_html": body, "drawn": True, "look": look})
    assert html.endswith(f"<body>{body}")
    assert "--accent:#ffaa00" in html and "<script" not in html
    for rule in ("default-src 'none'", "connect-src 'none'", "form-action 'none'"):
        assert rule in decision_card_document.POLICY
    assert "script-src" not in decision_card_document.POLICY


@pytest.mark.parametrize("look", [None, {"surface": "#000000", "ink": "#ffffff"}])
def test_a_page_paints_the_cards_surface_behind_it(look):
    html = decision_card_document.whole_page({"body_html": "<p>Hi</p>", "look": look})
    assert f"--surface:{(look or decision_card_document._PLAIN)['surface']};" in html
    shared = decision_card_document._PAGE_CSS
    assert f"{shared}html{{background-color:var(--surface)}}" in html


# -- the answer --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_answer_is_the_row_the_dashboards_answer_is(api):
    mine, theirs = await _open(api.state, api.slot), await _open(api.state, api.slot)
    assert await _post(api, mine, _body(api, mine)) == (
        200,
        {
            "object": "decision_card.answer",
            "card_id": mine["card_id"],
            "state": "answered",
            "already": False,
        },
    )
    sent = await api.client.post("/api/chat?ws=1", json=_answer(api.slot, theirs), headers=AS_OWNER)
    assert sent.status == 200
    a, b = _decision_rows(api.slot)
    assert a["content"] == b["content"]
    own = {"mid", "sendId", "decisionCardId", "decisionCardOpen", "ts"}
    assert {k: v for k, v in a["meta"].items() if k not in own} == {
        k: v for k, v in b["meta"].items() if k not in own
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "text"),
    [
        ({"action": "reply", "text": "Use C"}, "Use C"),
        ({"action": "decline"}, "Not answered"),
    ],
)
async def test_a_typed_reply_and_a_decline(api, said, text):
    rec = await _open(api.state, api.slot)
    named = {"chat": _chat_of(api.slot), "open_id": rec["open_id"]}
    assert (await _post(api, rec, {**named, **said}))[0] == 200
    [row] = _decision_rows(api.slot)
    assert text in row["content"]


@pytest.mark.asyncio
async def test_a_final_answer_needs_confirm_final(api):
    rec = await _open(api.state, api.slot, answers=FINAL)
    for extra in ({}, {"confirm_final": False}):
        status, body = await _post(api, rec, _body(api, rec, "drop", **extra))
        assert (status, _code(body)) == (400, "decision_final_unconfirmed")
    assert (await _get(api))[1]["data"] and not _decision_rows(api.slot)
    status, _said = await _post(api, rec, _body(api, rec, "drop", confirm_final=True))
    assert status == 200 and len(_decision_rows(api.slot)) == 1


@pytest.mark.asyncio
async def test_the_same_answer_again_is_a_yes_and_another_is_refused(api):
    rec = await _open(api.state, api.slot)
    key = {"Idempotency-Key": "k-1"}  # not read, so not refused either
    assert (await _post(api, rec, _body(api, rec), **key))[0] == 200
    status, again = await _post(api, rec, _body(api, rec), **key)
    assert (status, again["already"]) == (200, True)
    status, other = await _post(api, rec, _body(api, rec, "a"))
    assert (status, _code(other)) == (409, "decision_card_answered")
    assert len(_decision_rows(api.slot)) == 1
    # Once the store let the card go, the chat still says it.
    store = decision_cards.store_for(api.state)
    await _locked(store, store.finish, rec["card_id"])
    status, again = await _post(api, rec, _body(api, rec))
    assert (status, again["already"]) == (200, True)
    assert len(_decision_rows(api.slot)) == 1


@pytest.mark.asyncio
async def test_one_of_two_answers_at_once_wins(api):
    rec = await _open(api.state, api.slot)
    dashboard = api.client.post("/api/chat?ws=1", json=_answer(api.slot, rec), headers=AS_OWNER)
    sent, (status, _said) = await asyncio.gather(dashboard, _post(api, rec, _body(api, rec, "a")))
    assert sorted([sent.status, status]) == [200, 409]
    assert len(_decision_rows(api.slot)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong", ["chat", "open_id"])
async def test_a_card_of_another_chat_or_open_is_not_found(api, wrong):
    rec = await _open(api.state, api.slot)
    other = {"chat": _chat_of(api.other), "open_id": "0" * 32}[wrong]
    status, body = await _post(api, rec, _body(api, rec, **{wrong: other}))
    assert (status, _code(body)) == (404, "decision_card_not_found")
    assert not _decision_rows(api.slot) and not _decision_rows(api.other)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"action": "approve"},
        {"action": "reply"},
        {"text": "both"},
        {"open_id": 3},
        {"confirm_final": "yes"},
        {"when_busy": "stop"},
        {"when_busy": []},
        {"answer_id": " "},
    ],
)
async def test_a_body_that_does_not_fit_is_a_400(api, change):
    rec = await _open(api.state, api.slot)
    status, body = await _post(api, rec, _body(api, rec, **change))
    assert (status, _code(body)) == (400, "invalid_request")
    assert not _decision_rows(api.slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["choose", "reply"])
async def test_an_action_without_the_field_it_takes_is_a_400(api, action):
    rec = await _open(api.state, api.slot)
    sent = _body(api, rec, action=action)
    del sent["answer_id"]
    status, body = await _post(api, rec, sent)
    assert (status, _code(body)) == (400, "invalid_request")
    assert not _decision_rows(api.slot)
    status, _ = await _post(api, rec, _body(api, rec))
    assert status == 200, "the card stayed open"


@pytest.mark.asyncio
async def test_a_body_that_is_no_object_and_an_answer_the_card_has_not(api):
    rec = await _open(api.state, api.slot)
    status, body = await _post(api, rec, [1])
    assert (status, _code(body)) == (400, "invalid_request")
    status, body = await _post(api, rec, _body(api, rec, "zz"))
    assert (status, _code(body)) == (400, "decision_answer_invalid")
    assert not _decision_rows(api.slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["open", "closed chat", "taken", "gone"])
@pytest.mark.parametrize(
    "reserved",
    [decision_cards_gate.TYPED_ANSWER_ID, decision_cards_gate.DECLINED_ANSWER_ID],
)
async def test_choose_takes_no_reserved_answer_id(api, monkeypatch, reserved, state):
    rec = await _open(api.state, api.slot)
    store = decision_cards.store_for(api.state)
    body = _body(api, rec, reserved)
    if state == "closed chat":
        api.state._slots.pop(api.slot.key)
    elif state != "open":
        assert (await _post(api, rec, _body(api, rec)))[0] == 200
    if state == "gone":
        await _locked(store, store.finish, rec["card_id"])
    rows, turns = len(_decision_rows(api.slot)), len(api.turns)

    async def never(*args, **kwargs):
        raise AssertionError("the chat was opened")

    monkeypatch.setattr(members_thread, "open_member_thread", never)
    status, refused = await _post(api, rec, body)
    assert (status, _code(refused)) == (400, "decision_answer_invalid")
    assert (len(_decision_rows(api.slot)), len(api.turns)) == (rows, turns)
    if state in ("open", "closed chat"):
        assert store.get_open(rec["card_id"]) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("when_busy", ["steer", "queue", None])
async def test_when_busy_is_the_dashboards_steer_flag(api, monkeypatch, when_busy):
    rec = await _open(api.state, api.slot)
    seen: dict[str, Any] = {}

    async def kept(request):
        seen.update(await request.json())
        return web.json_response({"ok": True})

    monkeypatch.setattr(chat_handlers, "api_chat", kept)
    extra = {} if when_busy is None else {"when_busy": when_busy}
    assert (await _post(api, rec, _body(api, rec, **extra)))[0] == 200
    assert seen.get("steer") is (None if when_busy == "queue" else True)


@pytest.mark.asyncio
async def test_a_chat_that_is_not_open_is_opened_for_an_open_card_only(api, monkeypatch):
    rec = await _open(api.state, api.slot)
    body = _body(api, rec)
    opened: list[str] = []
    gone = api.state._slots.pop(api.slot.key)

    async def open_it(state, slug, **kwargs):
        opened.append(slug)
        state._slots[gone.key] = gone
        return web.json_response({"slot_key": gone.key})

    monkeypatch.setattr(members_thread, "open_member_thread", open_it)
    assert len((await _get(api))[1]["data"]) == 1  # listed while its chat is closed
    wrong = {**body, "open_id": "0" * 32}
    assert (await _post(api, rec, wrong))[0] == 404 and opened == []
    assert (await _post(api, rec, body))[0] == 200 and opened == ["ada"]
    assert len(_decision_rows(gone)) == 1


# -- who answered ------------------------------------------------------------------------


def _items_of(slot: Any, **who: Any) -> list[dict[str, Any]]:
    rows = [r for r in slot.messages if r["role"] == "user"]
    return chat_items._items(rows, b"k" * 32, "h", **who)


@pytest.mark.asyncio
async def test_the_chats_item_says_which_card_and_what(api):
    rec = await _open(api.state, api.slot)
    assert (await _post(api, rec, _body(api, rec)))[0] == 200
    [item] = _items_of(api.slot)
    said = item["crew"]["decision_card"]
    assert {k: v for k, v in said.items() if k != "answered_by"} == {
        "card_id": rec["card_id"],
        "open_id": rec["open_id"],
        "title": "Which page?",
        "action": "choose",
        "answer_id": "b",
        "label": "Go with B",
    }
    [hidden] = _items_of(api.slot, teammate=True)
    assert "decision_card" not in hidden["crew"]
    row = next(r for r in api.slot.messages if r["role"] == "user")
    row["meta"][crew_api_app_chats.GRANT_META_KEY] = "g1"
    [app] = _items_of(api.slot, grant="g1")
    assert "decision_card" not in app["crew"]


def _answer_row(face: dict[str, Any], **meta: Any) -> dict[str, Any]:
    marks = {"decisionCardId": "c" * 32, "decisionCardOpen": "d" * 32, "decisionCardFace": face}
    return {"role": "user", "content": "hi", "meta": {**marks, **meta}}


@pytest.mark.parametrize("owner", [True, False])
def test_the_items_card_texts_are_redacted(owner):
    face = {"title": f"Use {PLANTED}?", "chosen": "a", "answers": [{"id": "a", "label": PLANTED}]}
    said = chat_items._decision_card(_answer_row(face), owner)
    assert said is not None and PLANTED not in json.dumps(said)


def test_the_item_names_the_stamped_author_or_no_one():
    face = {"title": "Which?", "chosen": "_declined", "answers": []}
    author = local_operator_principal(OWNER)
    row = _answer_row(face, **{MESSAGE_AUTHOR_META_KEY: author.to_dict()})
    said = chat_items._decision_card(row, False)
    assert said is not None and said["answered_by"]["id"] == author.id
    assert (said["action"], said["answer_id"], said["label"]) == ("decline", None, None)
    unsigned = chat_items._decision_card(_answer_row(face), False)
    assert unsigned is not None and unsigned["answered_by"] is None
    assert chat_items._decision_card({"role": "user", "content": "hi", "meta": {}}, False) is None


# -- events ------------------------------------------------------------------------------


@pytest.fixture
def stream(api, tmp_path, monkeypatch) -> InstanceLog:
    log = InstanceLog(directory=tmp_path / "instance")
    monkeypatch.setattr(instance_events, "gateway_instance_log", lambda: log)
    list_events.serve(api.state)
    return log


async def _told(api: Any, stream: InstanceLog) -> list[tuple[str, dict[str, Any]]]:
    while (task := turn_events._NEWEST.get(api.state)) is not None and not task.done():
        await await_until(task, what="the queued event lines")
    lines = stream.events_after(OWNER_STREAM, 0, 1000)["events"]
    return [(e["type"], e["data"]) for e in lines if e["type"].startswith("decision_card.")]


@pytest.mark.asyncio
async def test_a_card_is_told_when_it_opens_and_how_it_ended(api, stream):
    store = decision_cards.store_for(api.state)
    recs = [await _open(api.state, api.slot, title=f"Secret {n}?") for n in range(3)]
    await decision_cards.publish(api.state)
    await decision_cards.publish(api.state)  # nothing changed: nothing more is told
    assert (await _post(api, recs[0], _body(api, recs[0])))[0] == 200
    await store.withdraw_saved(recs[1]["card_id"], api.slot.key)
    await decision_cards.publish(api.state)
    live = store.get(recs[2]["card_id"])  # the first request read the store from its file
    assert live is not None
    live["expires"] = 0
    await decision_cards.publish(api.state)
    told = await _told(api, stream)
    chat = _chat_of(api.slot)
    ids = [{"chat": chat, "card_id": r["card_id"], "open_id": r["open_id"]} for r in recs]
    assert told == [("decision_card.requested", one) for one in ids] + [
        ("decision_card.resolved", {**one, "state": state})
        for one, state in zip(ids, ("answered", "withdrawn", "expired"), strict=True)
    ]
    assert "Secret" not in json.dumps(told)


@pytest.mark.asyncio
async def test_a_refused_answers_card_is_told_open_again(api, stream):
    store = decision_cards.store_for(api.state)
    rec = await _open(api.state, api.slot)
    await decision_cards.publish(api.state)
    await decision_cards.publish(api.state, lambda: store.reserve(rec["card_id"]))
    await decision_cards.publish(api.state, lambda: store.release(rec["card_id"], renew=True))
    told = await _told(api, stream)
    assert [kind for kind, _ in told] == [
        "decision_card.requested",
        "decision_card.resolved",
        "decision_card.requested",
    ]
    assert told[2][1]["open_id"] == rec["open_id"] != told[0][1]["open_id"]


@pytest.mark.asyncio
async def test_a_change_after_the_stop_keeps_the_streams_marker(api, stream):
    await _open(api.state, api.slot)
    await decision_cards.publish(api.state)
    assert not crew_api_decision_card_events.unfinished(api.state)
    list_events.stop(api.state)
    await _open(api.state, api.slot)
    await decision_cards.publish(api.state)
    assert crew_api_decision_card_events.unfinished(api.state)
    assert len(await _told(api, stream)) == 1


@pytest.mark.asyncio
async def test_a_card_read_back_at_a_start_is_told_when_it_leaves(api, stream, tmp_path):
    rec = await _open(api.state, api.slot)
    assert await decision_cards.store_for(api.state).flush()
    api.state._decision_card_store = again = _store(tmp_path)
    await again.warm()
    assert await again.withdraw_saved(rec["card_id"], api.slot.key)
    await decision_cards.publish(api.state)
    assert [(k, d["state"]) for k, d in await _told(api, stream)] == [
        ("decision_card.resolved", "withdrawn")
    ]


@pytest.mark.asyncio
async def test_a_draft_a_restart_opens_is_told_once(api, stream, tmp_path):
    """Its open neighbour was told before the restart and is not told again."""
    draft, _ = [await _open(api.state, api.slot, title=f"{n}?") for n in range(2)]
    store = decision_cards.store_for(api.state)
    async with store.changing():
        draft["status"], draft["opens_at"] = decision_cards.STATUS_DRAFT, draft["expires"]
        store._change(draft["card_id"])
    assert await store.flush()
    for _ in range(2):  # the second restart reads it back as open
        api.state._decision_card_store = _store(tmp_path)
        await decision_cards.settle_sending(api.state)
        await decision_cards.settle_sending(api.state)
    assert len((await _get(api))[1]["data"]) == 2
    assert [(k, d["card_id"]) for k, d in await _told(api, stream)] == [
        ("decision_card.requested", draft["card_id"])
    ]


EVENTS = "/v1/crew/events"
REQUESTED, RESOLVED = "decision_card.requested", "decision_card.resolved"
CLOSED = "chat.closed"
IDS = {"chat": "chat_" + "1" * 32, "card_id": "c" * 32, "open_id": "d" * 32}


async def _write(api: Any, *kinds: str) -> None:
    """One line of each of *kinds* on the owner's stream, numbered from 1."""
    data = {
        REQUESTED: IDS,
        RESOLVED: {**IDS, "state": "answered"},
        CLOSED: {"chat": IDS["chat"]},
    }
    log = api.client.app[CONVERSATIONS_KEY].instance
    for kind in kinds:
        await asyncio.to_thread(log.announce, kind, None, keys=(OWNER_STREAM,), **data[kind])


async def _events(api: Any, **params: str) -> tuple[list[tuple[int, str]], dict[str, Any]]:
    response = await api.client.get(EVENTS, params=params, headers=AS_OWNER)
    assert response.status == 200
    page = await response.json()
    return [(e["seq"], e["type"]) for e in page["events"]], page


async def _sse(api: Any, since: int) -> _Stream:
    response = await api.client.get(
        EVENTS,
        params={"since": str(since)},
        headers={**AS_OWNER, "Accept": "text/event-stream"},
    )
    assert response.status == 200
    return _Stream(response)


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_a_poll_gives_no_card_event_while_the_preview_is_off(api, monkeypatch, on):
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: on)
    kinds = [REQUESTED, CLOSED, RESOLVED, CLOSED, REQUESTED]
    await _write(api, *kinds)
    sent = [(n, k) for n, k in enumerate(kinds, 1) if on or k == CLOSED]
    got, page = await _events(api, since="0")
    assert got == sent
    assert (page["latest_seq"], page["has_more"]) == (5, False)
    assert set(page) == {"events", "latest_seq", "oldest_seq", "has_more"}
    got, page = await _events(api, since="0", limit="1")
    assert got == sent[:1] and page["has_more"] is True
    got, page = await _events(api, since=str(got[0][0]))
    assert got == sent[1:]


@pytest.mark.asyncio
async def test_a_long_poll_waits_past_the_card_events_left_out(api, monkeypatch):
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: False)
    await _write(api, REQUESTED, RESOLVED)
    waits = api.client.app[CONVERSATIONS_KEY].events.waits
    asked = asyncio.ensure_future(_events(api, since="0", wait="30"))
    await async_wait_until(lambda: asked.done() or waits == {"owner": 1})
    assert not asked.done()
    await _write(api, CLOSED)
    got, page = await await_until(asked, what="the waiting request")
    assert got == [(3, CLOSED)] and page["latest_seq"] == 3


@pytest.mark.asyncio
async def test_the_preview_is_read_only_for_a_page_with_a_card_event(api, monkeypatch):
    def never(cfg=None):
        raise AssertionError("the preview was read")

    monkeypatch.setattr(decision_cards_gate, "enabled", never)
    await _write(api, CLOSED)
    assert (await _events(api, since="0"))[0] == [(1, CLOSED)]


@pytest.mark.asyncio
async def test_a_stream_moves_past_card_events_while_the_preview_is_off(api, monkeypatch):
    on = False
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: on)
    await _write(api, REQUESTED, CLOSED, RESOLVED)
    stream = await _sse(api, 0)
    assert await stream.frame() == "id: 0"
    event = await stream.event()
    assert (event["seq"], event["type"]) == (2, CLOSED)
    assert await stream.frame() == "id: 3"
    await _write(api, REQUESTED)
    assert await stream.frame() == "id: 4"
    await _write(api, CLOSED)
    assert (await stream.event())["seq"] == 5
    on = True  # the open stream reads the preview again
    await _write(api, RESOLVED)
    event = await stream.event()
    assert (event["seq"], event["type"]) == (6, RESOLVED)
    stream.response.close()


@pytest.mark.asyncio
async def test_a_stream_gives_every_event_while_the_preview_is_on(api):
    await _write(api, REQUESTED, CLOSED, RESOLVED)
    stream = await _sse(api, 0)
    assert await stream.frame() == "id: 0"
    got = [(e["seq"], e["type"]) for e in await stream.events(3)]
    assert got == [(1, REQUESTED), (2, CLOSED), (3, RESOLVED)]
    stream.response.close()


@pytest.mark.asyncio
async def test_has_more_counts_no_card_event_while_the_preview_is_off(api, monkeypatch):
    """Nothing but hidden card events after a page: the page is the last one."""
    on = False
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: on)
    await _write(api, CLOSED, CLOSED, REQUESTED, RESOLVED)
    got, page = await _events(api, since="0", limit="2")
    assert got == [(1, CLOSED), (2, CLOSED)] and page["has_more"] is False
    assert (await _events(api, since="0", limit="1"))[1]["has_more"] is True
    assert (await _events(api, since="2", limit="0"))[1]["has_more"] is False
    on = True
    assert (await _events(api, since="0", limit="2"))[1]["has_more"] is True
    assert (await _events(api, since="2", limit="0"))[1]["has_more"] is True


@pytest.mark.asyncio
async def test_a_page_reads_the_stream_file_once_whatever_it_leaves_out(api, monkeypatch):
    monkeypatch.setattr(decision_cards_gate, "enabled", lambda cfg=None: False)
    await _write(api, REQUESTED, CLOSED, RESOLVED, CLOSED)
    log = api.client.app[CONVERSATIONS_KEY].instance
    real, reads = log._lines, []
    monkeypatch.setattr(log, "_lines", lambda key: reads.append(key) or real(key))
    got, page = await _events(api, since="0", limit="1")
    assert got == [(2, CLOSED)] and page["has_more"] is True
    assert reads == [OWNER_STREAM]


@pytest.mark.asyncio
async def test_a_card_whose_time_runs_out_during_a_write_is_told_as_expired(
    api, stream, monkeypatch
):
    store = decision_cards.store_for(api.state)
    recs = [await _open(api.state, api.slot, title=f"{n}?") for n in range(2)]
    await decision_cards.publish(api.state)
    real = store.flush

    async def slow(**kwargs):
        done = await real(**kwargs)
        for rec in recs:
            rec["expires"] = 0  # after the sweep, before the readers are told
        return done

    monkeypatch.setattr(store, "flush", slow)
    await decision_cards.publish(api.state, lambda: store.reserve(recs[1]["card_id"]))
    told = {d["card_id"]: d.get("state") for _kind, d in await _told(api, stream)}
    assert told == {recs[0]["card_id"]: "expired", recs[1]["card_id"]: "answered"}


# -- what an answer leaves beside it --------------------------------------------------------


def _failing_write(monkeypatch, store: Any) -> tuple[asyncio.Event, asyncio.Event]:
    """The next write of *store* stops, then fails: ``(it began, let it fail)``."""
    began, go = asyncio.Event(), asyncio.Event()
    real = store.flush

    async def fails(**kwargs):
        monkeypatch.setattr(store, "flush", real)
        began.set()
        await go.wait()
        raise decision_cards.CardError(503, "checkpoint_failed", "no room")

    monkeypatch.setattr(store, "flush", fails)
    return began, go


async def _opened_again(api: Any, rec: dict[str, Any]) -> dict[str, Any]:
    """The card of *rec* as its Bot opens it again under the same id."""
    store = decision_cards.store_for(api.state)
    again, created = await store.open_saved(
        slot_key=api.slot.key,
        owner_kind="bot",
        owner_name=api.slot.agent,
        session_key=rec["session_key"],
        fields=_fields(),
        card_id=rec["card_id"],
    )
    assert created and again["open_id"] != rec["open_id"]
    return again


@pytest.mark.asyncio
@pytest.mark.parametrize("now", ["open", "taken"])
async def test_a_retry_for_an_earlier_open_is_told_what_that_open_got(api, now):
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot))
    assert (await _post(api, rec, _body(api, rec)))[0] == 200
    await _locked(store, store.finish, rec["card_id"])
    again = dict(await _opened_again(api, rec))
    if now == "taken":
        await _locked(store, store.reserve, rec["card_id"])
        assert await store.flush()
    status, said = await _post(api, rec, _body(api, rec))
    assert (status, said.get("already")) == (200, True)
    status, said = await _post(api, rec, _body(api, rec, "a"))
    assert (status, _code(said)) == (409, "decision_card_answered")
    assert len(_decision_rows(api.slot)) == 1
    if now == "open":
        assert (await _post(api, again, _body(api, again, open_id="0" * 32)))[0] == 404
        status, said = await _post(api, again, _body(api, again))
        assert (status, said["already"]) == (200, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("now", ["open", "taken", "answered", "withdrawn"])
@pytest.mark.parametrize("state", ["written", "requeued"])
async def test_an_earlier_opens_answer_no_turn_read_is_no_answer(api, now, state):
    """A stop dropped the steered answer and the card opened again: its row stays."""
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot))
    assert (await _post(api, rec, _body(api, rec)))[0] == 200
    _decision_rows(api.slot)[0]["meta"].update(steer=True, steerState=state)
    await _locked(store, store.finish, rec["card_id"])
    again = dict(await _opened_again(api, rec))
    if now == "answered":
        assert (await _post(api, again, _body(api, again)))[0] == 200
    if now == "taken":
        await _locked(store, store.reserve, rec["card_id"])
        assert await store.flush()
    elif now != "open":
        await _locked(store, store.finish, rec["card_id"])
    for answer in ("b", "a"):
        status, said = await _post(api, rec, _body(api, rec, answer))
        assert (status, _code(said)) == (404, "decision_card_not_found")
    # A turn that took it makes it the answer, and so does one that still waits.
    _decision_rows(api.slot)[0]["meta"]["steerState"] = "consumed"
    status, said = await _post(api, rec, _body(api, rec))
    assert (status, said.get("already")) == (200, True)


@pytest.mark.asyncio
async def test_only_the_open_being_answered_is_told_so(api):
    """The Bot took the card back unanswered and opened it again: the old open is over."""
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot))
    assert await store.withdraw_saved(rec["card_id"], api.slot.key)
    again = dict(await _opened_again(api, rec))
    await _locked(store, store.reserve, rec["card_id"])
    assert await store.flush()
    status, said = await _post(api, rec, _body(api, rec))
    assert (status, _code(said)) == (404, "decision_card_not_found")
    status, said = await _post(api, again, _body(api, again))
    assert (status, _code(said)) == (409, "decision_card_answering")


@pytest.mark.asyncio
async def test_an_earlier_opens_answer_still_on_its_way_is_not_a_yes(api):
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot))
    assert (await _post(api, rec, _body(api, rec)))[0] == 200
    await _locked(store, store.finish, rec["card_id"])
    await _opened_again(api, rec)
    store.answering.add((rec["card_id"], rec["open_id"]))
    status, said = await _post(api, rec, _body(api, rec))
    assert (status, _code(said)) == (409, "decision_card_answering")


@pytest.mark.asyncio
async def test_a_final_answer_to_a_taken_card_asks_for_no_confirmation(api):
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot, answers=FINAL))
    await _locked(store, store.reserve, rec["card_id"])
    assert await store.flush()
    status, body = await _post(api, rec, _body(api, rec, "drop"))
    assert (status, _code(body)) == (409, "decision_card_answering")
    await _locked(store, store.release, rec["card_id"])
    assert (await _post(api, rec, _body(api, rec, "keep")))[0] == 200
    status, body = await _post(api, rec, _body(api, rec, "drop"))
    assert (status, _code(body)) == (409, "decision_card_answered")


@pytest.mark.asyncio
async def test_no_unconfirmed_final_answer_is_sent_when_the_others_write_fails(api, monkeypatch):
    """The card was taken when the request came, and is open again by the time it is judged."""
    store = decision_cards.store_for(api.state)
    rec = dict(await _open(api.state, api.slot, answers=FINAL))
    assert await store.flush()
    began, go = _failing_write(monkeypatch, store)
    first = asyncio.ensure_future(_post(api, rec, _body(api, rec, "keep")))
    await await_until(began, what="the first answer's write")
    second = asyncio.ensure_future(_post(api, rec, _body(api, rec, "drop")))
    await async_wait_until(lambda: bool(store.open_lock._waiters))
    go.set()
    assert (await await_until(first, what="the first answer"))[0] == 503
    status, body = await await_until(second, what="the second answer")
    assert (status, _code(body)) == (400, "decision_final_unconfirmed")
    assert not _decision_rows(api.slot) and store.get_open(rec["card_id"]) is not None


@pytest.mark.asyncio
async def test_the_send_itself_refuses_an_unconfirmed_final_answer(api, monkeypatch):
    """Past the route's own look: another answer may take the card, and fail, after it."""
    rec = await _open(api.state, api.slot, answers=FINAL)
    store = decision_cards.store_for(api.state)
    monkeypatch.setattr(crew_api_decision_cards, "_unconfirmed", lambda *a: False)
    status, body = await _post(api, rec, _body(api, rec, "drop"))
    assert (status, _code(body)) == (400, "decision_final_unconfirmed")
    assert not _decision_rows(api.slot) and store.get_open(rec["card_id"]) is not None


async def _bound_card(api: Any, monkeypatch: Any) -> dict[str, Any]:
    """A card of *ada*'s chat, which is on disk and is not open."""
    binding = {"member": "ada", "slot_key": api.slot.key, "memory_store": ""}
    monkeypatch.setattr(members_thread.members_mod, "read_dm_binding", lambda slug: binding)
    api.slot.append("assistant", "On it.")
    assert api.state.flush_slot_now(api.slot)
    rec = await _open(api.state, api.slot)
    key = str(slot_history_key(api.slot))
    rec["transcript"] = await decision_cards.transcript_of(api.state, key)
    assert rec["transcript"]
    api.state._slots.pop(api.slot.key)
    return rec


@pytest.mark.asyncio
async def test_a_closed_chat_comes_back_with_its_messages_for_an_answer(api, monkeypatch):
    rec = await _bound_card(api, monkeypatch)
    assert (await _post(api, rec, _body(api, rec)))[0] == 200
    back = api.state._slots[api.slot.key]
    assert back.messages[0]["content"] == "On it." and len(_decision_rows(back)) == 1


@pytest.mark.asyncio
async def test_a_card_of_a_deleted_chat_makes_no_chat_and_goes(api, stream, monkeypatch):
    rec = await _bound_card(api, monkeypatch)
    await decision_cards.publish(api.state)
    key = str(slot_history_key(api.slot))
    assert await asyncio.to_thread(api.state.conversation_log.delete_session, key)
    status, body = await _post(api, rec, _body(api, rec))
    assert (status, _code(body)) == (404, "decision_card_not_found")
    assert api.slot.key not in api.state._slots
    assert not await asyncio.to_thread(api.state.conversation_log.has_log, key)
    assert (await _get(api))[1]["data"] == []
    assert [d.get("state") for _kind, d in await _told(api, stream)] == [None, "withdrawn"]


@pytest.mark.asyncio
async def test_a_chat_that_cannot_be_loaded_keeps_its_card_and_makes_no_chat(api, monkeypatch):
    rec = await _bound_card(api, monkeypatch)

    async def no_load(state, slot_key):
        return "load failed"

    monkeypatch.setattr(goal_reminder, "_load_thread", no_load)
    status, body = await _post(api, rec, _body(api, rec))
    assert (status, _code(body)) == (503, "instance_unavailable")
    assert api.slot.key not in api.state._slots
    assert decision_cards.store_for(api.state).get_open(rec["card_id"]) is not None


@pytest.mark.asyncio
async def test_a_closed_chat_is_opened_when_the_cards_withdrawal_fails(api, monkeypatch):
    rec = await _bound_card(api, monkeypatch)
    store = decision_cards.store_for(api.state)
    assert await store.flush()
    began, go = _failing_write(monkeypatch, store)
    out = asyncio.ensure_future(
        store.withdraw_saved(rec["card_id"], rec["slot"], rec["transcript"])
    )
    await await_until(began, what="the withdrawal's write")
    asked = asyncio.ensure_future(_post(api, rec, _body(api, rec)))
    await async_wait_until(lambda: bool(store.open_lock._waiters))
    go.set()
    with pytest.raises(decision_cards.CardError):
        await await_until(out, what="the withdrawal")
    assert (await await_until(asked, what="the answer"))[0] == 200
