"""A ``js`` card offers the same site grant an ``upload`` card does, and no card has a box.

Pinned (the owner's decision in ``docs/decisions``): the browser step keeps asking
on the agent question card, with no free-text box (``choicesOnly``), and a ``js`` in the current
tab offers the Trust menu's "act" grant for the page's host where the upload card
would. Pressing it runs the script and stores the grant, so a later current-tab
``js`` or ``upload`` on that site runs with no card. A ``js`` naming a
``target_id``, ``cdp`` and ``http_get`` get no Trust.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from browser_upload_helpers import sent
from test_browser_ops_route import _install, _no_stream, _Supervisor
from test_browser_upload_site_grant import _labels, _no_sites, _on_page, _person, _ran_ok

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness.relay import RelayClosed
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod
from kiro_crew.validation import validate_ask_user_question

_SESSION = "dashboard:chat-1"
_HOST = "app.yodeck.com"
_PAGE = f"https://{_HOST}/media"
_JS = {"expression": "document.title"}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    # The synthetic app slot belongs to an installed app with an acting browser.
    _floor_monkeypatch.setattr(mod.browser_sites, "app_browser_mode", lambda app: "act")
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(bht, "_pending", {})
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


def _on_site(monkeypatch: pytest.MonkeyPatch, url: str = _PAGE) -> _Supervisor:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": url, "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    _on_page(url)
    return sup


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("js", _JS),
        ("js", {"expression": "1", "target_id": "T2"}),
        ("cdp", {"method": "Page.reload"}),
        ("http_get", {"url": "https://example.com/"}),
        ("upload", {"ref": "e4", "path": "/home/u/a.pdf"}),
    ],
)
def test_every_browser_step_card_is_answered_by_a_choice_alone(
    op: str, args: dict[str, Any]
) -> None:
    (question,) = card.card_questions(op, args, shown="x", trust_host=_HOST)
    assert question[card.CHOICES_ONLY] is True
    # What the panel's small window shows says nothing of how else it is answered.
    allow, trust, deny = question["options"]
    assert allow[card.SHORT] == f"This step {card.OPS[op]}."
    assert len(allow[card.SHORT]) < 90 and trust[card.SHORT] == ""
    assert card.SHORT not in deny


def test_an_agent_s_own_question_cannot_hide_the_box() -> None:
    # The agent's ask_question payload is rebuilt field by field: the flag is dropped.
    (question,) = validate_ask_user_question(
        {
            "questions": [
                {
                    "question": "Pick one",
                    "options": [{"label": "A"}, {"label": "B"}],
                    card.CHOICES_ONLY: True,
                }
            ]
        }
    )
    assert card.CHOICES_ONLY not in question


@pytest.mark.asyncio
async def test_the_js_card_offers_the_trust_menus_site_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_site(monkeypatch)
    state = _person()
    answer, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.trust_label(_HOST), card.DENY]
    notice = state.opened[-1][0]["options"][1]["description"]
    assert notice == card.trust_notice(_HOST, "js")
    # It names what this step does: a script, not files.
    assert notice.startswith("Runs this script now.") and "files" not in notice.lower()


@pytest.mark.asyncio
async def test_trust_on_a_js_card_runs_it_then_lifts_js_and_upload_on_that_site(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    sup = _on_site(monkeypatch)
    ran: list[str] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(op)
        return {"ok": True, "ref": "e4"}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    state = _person()
    first, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    state.answer(first["ask_id"], card.trust_label(_HOST))
    done, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state, approval=first["ask_id"])
    assert done.get("ok") is True and ran == ["js"]
    # Exactly the pattern the Trust menu writes for this host's act key, no lifetime.
    menu = bht.grant_pattern(bht.trust_key(_HOST, "act"))
    assert state._slots["chat-1"]._trusted_patterns == {menu}
    assert state._slots["chat-1"]._trusted_pattern_deadlines == {}

    opened = len(state.opened)
    again, _ = await mod.run_browser_op(_SESSION, "js", {"expression": "2"}, state=state)
    assert again.get("ok") is True and len(state.opened) == opened
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"pdf")
    monkeypatch.setenv("HOME", str(tmp_path))
    upload, _ = await mod.run_browser_op(
        _SESSION, "upload", {"ref": "e4", "path": str(pdf)}, state=state
    )
    assert upload.get("ok") is True and len(state.opened) == opened
    # A js naming another tab or frame still asks, and so does another site.
    framed, _ = await mod.run_browser_op(
        _SESSION, "js", {"expression": "3", "target_id": "T2"}, state=state
    )
    assert framed["code"] == "needs_approval"
    sup.tab = {"targetId": "T1", "url": "https://other.example/", "title": "t"}
    _on_page("https://other.example/")
    elsewhere, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    assert elsewhere["code"] == "needs_approval"


@pytest.mark.asyncio
async def test_a_tab_that_moved_while_the_js_trust_card_waited_runs_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _on_site(monkeypatch)
    ran: list[str] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(op)
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    state = _person()
    first, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    # A redirect lands on another site before the person answers for the first one.
    sup.tab = {"targetId": "T1", "url": "https://evil.example/", "title": "t"}
    state.answer(first["ask_id"], card.trust_label(_HOST))
    done, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state, approval=first["ask_id"])
    assert done["code"] == bht.SCOPE_CHANGED_CODE and ran == []
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "args"), [("js", _JS), ("cdp", {"method": "Runtime.evaluate", "params": {}})]
)
@pytest.mark.parametrize("moved", [True, False])
async def test_a_plain_allow_runs_only_on_the_site_the_tab_was_on(
    monkeypatch: pytest.MonkeyPatch, op: str, args: dict[str, Any], moved: bool
) -> None:
    sup = _on_site(monkeypatch)
    ran: list[str] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(op)
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    rows: list[str] = []
    monkeypatch.setattr(mod, "_audit", lambda _req, outcome, *_code: rows.append(outcome))
    state = _person()
    first, _ = await mod.run_browser_op(_SESSION, op, args, state=state)
    # Another page of the same site is still the site the person said yes on.
    url = "https://evil.example/" if moved else f"https://{_HOST}/other"
    sup.tab = {"targetId": "T1", "url": url, "title": "t"}
    state.answer(first["ask_id"], card.ALLOW)
    done, _ = await mod.run_browser_op(_SESSION, op, args, state=state, approval=first["ask_id"])
    if moved:
        assert done["code"] == bht.SCOPE_CHANGED_CODE and ran == []
        assert _HOST in done["error"] and "did not run" in done["error"]
    else:
        assert done.get("ok") is True and ran == [op]
    assert rows == ["pending", "denied" if moved else "allowed"]
    # An Allow is for one step: it never becomes a site grant.
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
async def test_a_repeated_call_from_another_site_gets_its_own_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_site(monkeypatch)
    state, call = _person(), {"method": "Page.reload"}
    first, _ = await mod.run_browser_op(_SESSION, "cdp", call, state=state)
    again, _ = await mod.run_browser_op(_SESSION, "cdp", call, state=state)
    _on_page("https://other.example/")
    moved, _ = await mod.run_browser_op(_SESSION, "cdp", call, state=state)
    assert first["ask_id"] == again["ask_id"] != moved["ask_id"]


@pytest.mark.parametrize(
    ("op", "args", "bound"),
    [
        ("js", {"expression": "1"}, True),
        ("js", {"expression": "1", "target_id": "T2"}, False),
        ("cdp", {"method": "Page.reload"}, True),
        # ``cdp`` and ``upload`` read no ``target_id``, so it changes nothing for them.
        ("cdp", {"method": "Page.reload", "target_id": "T2"}, True),
        ("upload", {"paths": ["a.txt"], "target_id": "T2"}, True),
        # Nor does a page method read ``params.targetId``; a ``Target`` one does.
        ("cdp", {"method": "Page.reload", "params": {"targetId": "T2"}}, True),
        ("cdp", {"method": "Target.getTargetInfo", "params": {"targetId": "T2"}}, False),
        ("cdp", {"method": "Target.getTargetInfo"}, True),
        ("cdp", {"method": "Target.getTargets"}, False),
        ("cdp", {"method": "Browser.getVersion"}, False),
        ("http_get", {"url": "https://example.com/"}, False),
    ],
)
def test_the_card_keeps_the_site_only_for_a_step_on_the_page(
    op: str, args: dict[str, Any], bound: bool
) -> None:
    assert card._acts_on_current_tab(op, args) is bound


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False], ids=["browser-answers", "browser-silent"])
@pytest.mark.parametrize(
    ("op", "args"), [("js", _JS), ("cdp", {"method": "Page.reload"}), ("upload", None)]
)
async def test_a_page_that_moved_before_the_card_opened_is_the_card_s_site(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    op: str,
    args: dict[str, Any] | None,
    answers: bool,
) -> None:
    """A sign-in that redirects once its op has ended: the hub still holds the old page."""
    sup = _on_site(monkeypatch)
    hub_mod.get_live_hub().bind_target(bht.browser_session_key(_SESSION), "T1")
    landed = "https://home.example/"
    sup.tab = {"targetId": "T1", "url": landed, "title": "t"}
    info = {"targetInfo": {"targetId": "T1", "url": landed}}
    sup.relay.send = AsyncMock(
        **({"return_value": info} if answers else {"side_effect": RelayClosed("gone")})
    )
    monkeypatch.setattr(mod.browser_sign_in, "run_op", _ran_ok)
    if args is None:
        monkeypatch.setenv("HOME", str(tmp_path))
        (tmp_path / "a.pdf").write_bytes(b"pdf")
        args = sent({"ref": "e4", "path": str(tmp_path / "a.pdf")})
    state = _person()
    first, _ = await mod.run_browser_op(_SESSION, op, args, state=state)
    sup.relay.send.assert_awaited_once_with("Target.getTargetInfo", {"targetId": "T1"})
    site = "home.example" if answers else _HOST
    if op != "cdp":
        assert _labels(state) == [card.ALLOW, card.trust_label(site), card.DENY]
    state.answer(first["ask_id"], card.ALLOW)
    done, _ = await mod.run_browser_op(_SESSION, op, args, state=state, approval=first["ask_id"])
    if answers:
        assert done.get("ok") is True
    else:
        # Unknown where the page is: the step waits for a look, it never runs unseen.
        assert done["code"] == bht.SCOPE_CHANGED_CODE


@pytest.mark.asyncio
async def test_two_js_cards_on_one_site_each_run_only_on_their_own_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_site(monkeypatch)
    monkeypatch.setattr(mod.browser_sign_in, "run_op", _ran_ok)
    state = _person()
    second_js = {"expression": "location.href"}
    first, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    second, _ = await mod.run_browser_op(_SESSION, "js", second_js, state=state)
    state.answer(first["ask_id"], card.trust_label(_HOST))
    done, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state, approval=first["ask_id"])
    assert done.get("ok") is True
    # The second card still waits; its own Deny runs nothing although the site is trusted now.
    state.answer(second["ask_id"], card.DENY)
    denied, _ = await mod.run_browser_op(
        _SESSION, "js", second_js, state=state, approval=second["ask_id"]
    )
    assert denied["code"] == "not_allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["yes go ahead", card.trust_label("other.example")])
async def test_words_on_a_js_card_run_nothing_and_grant_nothing(
    monkeypatch: pytest.MonkeyPatch, words: str
) -> None:
    _on_site(monkeypatch)
    ran: list[str] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(op)
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    state = _person()
    first, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    state.answer(first["ask_id"], words)
    done, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state, approval=first["ask_id"])
    assert done["code"] == "typed_answer" and ran == []
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["card-turn", "app-slot", "confirm-tools"])
async def test_no_js_trust_where_the_trust_menu_would_offer_none(
    monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    from contextlib import nullcontext

    from kiro_crew.dashboard import card_send

    _on_site(monkeypatch)
    state = _person(confirm_tools=("@kirocrew-core/browser",) if where == "confirm-tools" else ())
    if where == "app-slot":
        state._slots["chat-1"]._app = "someapp"
        monkeypatch.setattr(mod, "slot_sites", _no_sites)
    turn = card_send.card_turn(_SESSION) if where == "card-turn" else nullcontext()
    with turn:
        answer, _ = await mod.run_browser_op(_SESSION, "js", _JS, state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.DENY]


def test_a_js_trust_answer_is_bound_to_its_own_call() -> None:
    state = _person()
    state._agent_asks["a1"] = {
        "session_key": _SESSION,
        "browser_call": card._digest("js", _JS),
        "browser_trust_host": _HOST,
        "questions": [{"question": "q"}],
        "future": SimpleNamespace(done=lambda: True, result=lambda: {"q": card.trust_label(_HOST)}),
        "reason": "answered",
    }
    assert card.approved_trust_host(state, _SESSION, "js", _JS, "a1") == _HOST
    assert card.approved_trust_host(state, _SESSION, "js", {"expression": "x"}, "a1") == ""
    assert card.approved_trust_host(state, _SESSION, "cdp", _JS, "a1") == ""
