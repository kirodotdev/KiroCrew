"""A person's "act" site grant covers ``upload`` on that host (``browser_card_ask``).

Pinned: an act grant on the chat's current host lets ``upload`` run with no card,
and the op route still checks the bound tab's real host first; a read grant, an
act grant on another host, and ``cdp``/``http_get`` keep the card. "Trust all
tools" or YOLO lets ``upload`` run with no card on any host, and a file the strict
sandbox hides still goes on the card.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest
from browser_upload_helpers import card_ctx, sent
from test_browser_card_ask import _State
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import windows
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod

_SESSION = "dashboard:chat-1"
_UPLOAD = {"ref": "e4", "path": "/home/u/a.pdf"}


#: A file in a folder the strict sandbox hides; not a sensitive path, so a card sends it.
_HIDDEN = "~/.docker/u2-fixture.json"


@pytest.fixture(autouse=True)
def _files(tmp_path: Any, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # The card expands each entry as the op would, so the files must be real.
    home = tmp_path / "home"
    (home / ".docker").mkdir(parents=True)
    (home / ".docker" / "u2-fixture.json").write_bytes(b"{}")
    (home / "a.pdf").write_bytes(b"pdf")
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))
    _floor_monkeypatch.setitem(_UPLOAD, "path", str(home / "a.pdf"))


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    from unittest.mock import MagicMock

    # The synthetic app slot belongs to an installed app with an acting browser.
    _floor_monkeypatch.setattr(mod.browser_sites, "app_browser_mode", lambda app: "act")
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(bht, "_pending", {})
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


def _granted(host: str, cls: str) -> _State:
    state = _State()
    pattern = bht.grant_pattern(bht.trust_key(host, cls))
    state._slots["chat-1"] = SimpleNamespace(
        key="chat-1", _trusted_patterns={pattern}, _trusted_pattern_deadlines={}
    )
    return state


def _on_page(url: str) -> None:
    hub_mod.get_live_hub()._session(bht.browser_session_key(_SESSION)).url = url


@pytest.mark.asyncio
async def test_an_act_grant_on_the_host_lets_upload_run_with_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert state.opened == []
    assert answer.get("code") not in ("needs_approval", bht.SCOPE_CHANGED_CODE)
    # The route took the note and checked the real tab before the op ran.
    assert ("current_tab", {}) in sup.calls
    assert bht._pending == {}


@pytest.mark.asyncio
async def test_a_tab_that_left_the_granted_host_gets_no_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://evil.example/", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == bht.SCOPE_CHANGED_CODE and state.opened == []
    assert not [h for h, _kw in sup.calls if h in ("set_files", "chooser_files", "drag")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "cls", "op", "args"),
    [
        ("app.example", "read", "upload", _UPLOAD),
        ("other.example", "act", "upload", _UPLOAD),
        ("app.example", "act", "js", {"expression": "1", "target_id": "T2"}),
        ("app.example", "act", "cdp", {"method": "Page.reload"}),
        ("app.example", "act", "http_get", {"url": "https://app.example/"}),
    ],
)
async def test_the_card_stays_without_an_act_grant_on_this_host(
    monkeypatch: pytest.MonkeyPatch, host: str, cls: str, op: str, args: dict[str, Any]
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted(host, cls)
    _on_page("https://app.example/form")
    posted = sent(args) if op == "upload" else args
    answer, _ = await mod.run_browser_op(_SESSION, op, posted, state=state)
    assert answer["code"] == "needs_approval" and len(state.opened) == 1


def test_the_grant_check_keeps_no_state_and_skips_an_app_slot() -> None:
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    assert card.site_grant_host(state, _SESSION, "upload", _UPLOAD) == "app.example"
    assert card.site_grant_host(state, _SESSION, "cdp", {"method": "Page.reload"}) == ""
    assert bht._pending == {}
    state._slots["chat-1"]._app = "someapp"
    assert card.site_grant_host(state, _SESSION, "upload", _UPLOAD) == ""


@pytest.mark.asyncio
async def test_a_busy_browser_leaves_nothing_behind_for_the_next_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    # The test holds the chat's window lock, so every wait times out at once.
    monkeypatch.setattr(mod.browser_windows, "LOCK_WAIT_S", 0)
    lock = windows.window_lock(mod.live_session_key(_SESSION))
    await lock.acquire()
    try:
        for _ in range(bht._PER_SESSION_CAP + 1):
            answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
            assert answer["code"] == "browser_busy"
    finally:
        lock.release()
    assert bht._pending == {}
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert state.opened == [] and answer.get("code") != "needs_approval"


@pytest.mark.asyncio
async def test_on_an_app_slot_a_person_s_grant_does_not_lift_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    state._slots["chat-1"]._app = "someapp"
    _on_page("https://app.example/form")
    monkeypatch.setattr(mod, "slot_sites", _no_sites)
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == "needs_approval" and len(state.opened) == 1


async def _no_sites(*_a: Any, **_k: Any) -> tuple[str, ...]:
    return ()


@pytest.mark.asyncio
async def test_a_strict_hidden_path_on_a_grant_goes_to_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    ran: list[bool] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(ctx.upload_strict)
        return {"ok": False, "code": "needs_card", "error": "hidden"}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    args = {"ref": "e4", "path": _HIDDEN}
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
    assert ran == [True] and answer["code"] == "needs_approval" and len(state.opened) == 1
    assert state.opened[0][0]["options"][0]["description"] == card.HIDDEN_NOTICE
    # The person's Allow then runs it on the card's terms, with no grant in play.
    state.answer(answer["ask_id"], card.ALLOW)
    await mod.run_browser_op(_SESSION, "upload", sent(args), state=state, approval=answer["ask_id"])
    assert ran == [True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("turned_away", ["needs_card", bht.SCOPE_CHANGED_CODE])
async def test_a_turned_away_upload_does_not_use_up_the_run_budget(
    monkeypatch: pytest.MonkeyPatch, turned_away: str
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    monkeypatch.setattr(mod, "_run_limits", lambda: (0, 1, 0))
    answers = iter([{"ok": False, "code": turned_away}, {"ok": True, "ref": "e4"}])

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        return next(answers)

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    # The chat's own route call: only that one counts against ``browser.run``.
    caller = {"user": "person"}
    args = {"ref": "e4", "path": _HIDDEN}
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state, caller=caller)
    if turned_away == "needs_card":
        assert first["code"] == "needs_approval"
        state.answer(first["ask_id"], card.ALLOW)
        ran, _ = await mod.run_browser_op(
            _SESSION, "upload", sent(args), state=state, caller=caller, approval=first["ask_id"]
        )
    else:
        # The tab left the host after staging; the agent repeats the same call.
        assert first["code"] == bht.SCOPE_CHANGED_CODE
        ran, _ = await mod.run_browser_op(
            _SESSION, "upload", sent(args), state=state, caller=caller
        )
    assert ran["ok"] is True


def test_the_upload_card_says_an_act_grant_and_trust_cover_it() -> None:
    notice = card.card_notice("upload")
    # Under trust or YOLO an upload has no card, so its card names only the site choice.
    assert notice.endswith("It asks each time unless you trust this site.")
    assert "YOLO" not in notice
    # The card names no Trust menu: the upload card offers the grant itself.
    assert "Trust menu" not in notice and "Trust menu" not in card.card_notice("js")
    assert "even if you trust all tools" not in card.card_notice("cdp")


def _trusted(**attrs: Any) -> _State:
    class _Yolo(_State):
        def is_yolo_active(self) -> bool:
            return bool(attrs.get("yolo"))

        def yolo_reaches(self, slot: Any) -> bool:
            return True

    state = _Yolo()
    state._slots["chat-1"] = SimpleNamespace(
        key="chat-1",
        _trusted_patterns=set(),
        _trusted_pattern_deadlines={},
        _trust=bool(attrs.get("trust")),
    )
    return state


def _person(confirm_tools: tuple[str, ...] = ()) -> _State:
    """A person's dashboard slot with no grant yet, under a read hooks config."""
    state = _State()
    state._slots["chat-1"] = SimpleNamespace(
        key="chat-1", _trusted_patterns=set(), _trusted_pattern_deadlines={}
    )
    # The operator's confirm list the Trust menu's eligibility reads: empty unless given.
    config = SimpleNamespace(confirm_tools=list(confirm_tools), confirm_tools_unknown=False)
    state.context_builder = SimpleNamespace(  # type: ignore[attr-defined]
        hooks=SimpleNamespace(_config=config)
    )
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("attrs", [{"trust": True}, {"yolo": True}], ids=["trust", "yolo"])
async def test_trust_or_yolo_lets_upload_run_with_no_card_on_any_host(
    monkeypatch: pytest.MonkeyPatch, attrs: dict[str, bool]
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://other.example/", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _trusted(**attrs)
    _on_page("https://other.example/")
    seen: list[tuple[bool, str]] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        seen.append((ctx.upload_strict, ctx.approved_host))
        return {"ok": True, "ref": "e4"}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert state.opened == [] and answer.get("ok") is True
    # No card, so the strict sandbox's hidden folders stay fenced; no host to recheck.
    assert seen == [(True, "")]


@pytest.mark.asyncio
async def test_a_strict_hidden_path_under_trust_still_goes_to_the_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _trusted(trust=True, yolo=True)
    _on_page("https://app.example/form")
    ran: list[bool] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        ran.append(ctx.upload_strict)
        if ctx.upload_strict:
            return {"ok": False, "code": "needs_card", "error": "hidden"}
        return {"ok": True, "ref": "e4"}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    args = {"ref": "e4", "path": _HIDDEN}
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
    assert ran == [True] and answer["code"] == "needs_approval" and len(state.opened) == 1
    # Its card says why it asks although the chat trusts all tools.
    assert state.opened[0][0]["options"][0]["description"] == card.HIDDEN_NOTICE
    # The person's Allow then sends it on the card's terms.
    state.answer(answer["ask_id"], card.ALLOW)
    done, _ = await mod.run_browser_op(
        _SESSION, "upload", sent(args), state=state, approval=answer["ask_id"]
    )
    assert ran == [True, False] and done.get("ok") is True


def _labels(state: _State) -> list[str]:
    return [o["label"] for o in state.opened[-1][0]["options"]]


async def _ran_ok(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
    """The op as it answers when it ran: the files went to the page."""
    return {"ok": True, "ref": "e4"}


@pytest.mark.asyncio
async def test_the_upload_card_offers_the_trust_menus_site_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == "needs_approval"
    # The label names everything the act grant lets run unasked, scripts included.
    label = "Trust app.yodeck.com for this chat: read, click, type, upload and run scripts"
    assert _labels(state) == [card.ALLOW, label, card.DENY]
    assert card.trust_label("app.yodeck.com") == label
    # Its help text names the same site and scope as the label, in plain words.
    notice = state.opened[-1][0]["options"][1]["description"]
    assert notice == card.trust_notice("app.yodeck.com")
    assert "until this chat ends" in notice.lower()
    for word in ("js", "card", "sandbox"):
        assert word not in notice.split()


@pytest.mark.asyncio
async def test_choosing_it_runs_the_step_and_stores_the_trust_menus_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    monkeypatch.setattr(mod.browser_sign_in, "run_op", _ran_ok)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], card.trust_label("app.yodeck.com"))
    ran, _ = await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    assert ran.get("ok") is True
    # Exactly the pattern the Trust menu's trust_command writes for this host's act key.
    menu = bht.grant_pattern(bht.trust_key("app.yodeck.com", "act"))
    assert state._slots["chat-1"]._trusted_patterns == {menu}
    assert state._slots["chat-1"]._trusted_pattern_deadlines == {}

    # The next upload on that site runs with no card...
    opened = len(state.opened)
    again, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert len(state.opened) == opened and again.get("code") != "needs_approval"
    # ...and another site still asks.
    sup.tab = {"targetId": "T1", "url": "https://other.example/", "title": "t"}
    _on_page("https://other.example/")
    elsewhere, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert elsewhere["code"] == "needs_approval" and len(state.opened) == opened + 1


@pytest.mark.asyncio
async def test_a_tab_that_moved_while_the_trust_card_waited_gets_no_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    # A redirect lands on another site before the person answers for app.yodeck.com.
    sup.tab = {"targetId": "T1", "url": "https://evil.example/", "title": "t"}
    state.answer(first["ask_id"], card.trust_label("app.yodeck.com"))
    ran, _ = await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    assert ran["code"] == bht.SCOPE_CHANGED_CODE
    assert not [h for h, _kw in sup.calls if h in ("set_files", "chooser_files", "drag")]
    # The step was refused at the tab's re-check, so the answer stored no grant.
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "label",
    [
        pytest.param(card.trust_label("app.yodeck.com"), id="trust-answer"),
        pytest.param(card.ALLOW, id="plain-allow"),
    ],
)
async def test_a_yes_holds_the_upload_to_its_site_after_staging(
    monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    # The op re-reads the tab after staging against this host (upload.py), with the
    # card's files and no strict-path screening (an approval leaves upload_strict off).
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    seen: list[tuple[str, bool]] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        seen.append((ctx.approved_host, ctx.upload_strict))
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], label)
    await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    assert seen == [("app.yodeck.com", False)]


@pytest.mark.asyncio
async def test_the_site_grant_is_audited_and_pushed_to_the_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sel",
        lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw)),
    )
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    monkeypatch.setattr(mod.browser_sign_in, "run_op", _ran_ok)
    state = _person()
    pushes: list[bool] = []
    state.push_slots_update = lambda: pushes.append(True)  # type: ignore[attr-defined]
    _on_page("https://app.yodeck.com/media")
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], card.trust_label("app.yodeck.com"))
    await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    granted = [r for r in rows if r.get("operation") == card.TRUST_SITE_OPERATION]
    assert len(granted) == 1
    assert granted[0]["resources"] == "app.yodeck.com" and granted[0]["outcome"] == "granted"
    assert granted[0]["caller"] == _SESSION
    assert pushes == [True]


@pytest.mark.asyncio
async def test_a_plain_allow_records_no_site_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sel",
        lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw)),
    )
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert card.approved_trust_host(state, _SESSION, "upload", _UPLOAD, first["ask_id"]) == ""
    state.answer(first["ask_id"], card.ALLOW)
    await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    assert not [r for r in rows if r.get("operation") == card.TRUST_SITE_OPERATION]
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
async def test_a_trust_answer_for_another_host_grants_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], card.trust_label("evil.example"))
    ran, _ = await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    # Not a choice this card offered: refused as typed words, so nothing runs.
    assert ran["ok"] is False and ran["code"] == "typed_answer"
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("cdp", {"method": "Page.reload"}),
        ("http_get", {"url": "https://app.yodeck.com/"}),
        # A js naming a tab or frame may reach another site: no grant lifts it.
        ("js", {"expression": "1", "target_id": "T2"}),
    ],
)
async def test_no_site_grant_is_offered_where_one_would_not_apply(
    monkeypatch: pytest.MonkeyPatch, op: str, args: dict[str, Any]
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    answer, _ = await mod.run_browser_op(_SESSION, op, args, state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.DENY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pattern",
    ["@kirocrew-core/browser", "@kirocrew-core/*", "browser"],
    ids=["ref", "server", "tool"],
)
async def test_an_operator_confirm_pattern_naming_the_tool_offers_no_site_grant(
    monkeypatch: pytest.MonkeyPatch, pattern: str
) -> None:
    # The operator wants every such call put to a person: the Trust menu offers no
    # grant for it, and neither does the card.
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person(confirm_tools=(pattern,))
    _on_page("https://app.yodeck.com/media")
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.DENY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refused",
    [
        {"ok": False, "code": "popup_opened"},
        {"ok": False, "code": "url_blocked"},
        {"ok": False, "code": "not_file_input"},
        {"ok": True, "popup_closed": "https://app.yodeck.com/pick"},
    ],
    ids=["popup", "browsing-denied", "op-refused", "popup-closed-under-op"],
)
async def test_a_trust_answer_whose_step_did_not_run_stores_no_grant(
    monkeypatch: pytest.MonkeyPatch, refused: dict[str, Any]
) -> None:
    # Only a step that ran on the named host turns the answer into a grant.
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        return dict(refused)

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], card.trust_label("app.yodeck.com"))
    ran, _ = await mod.run_browser_op(
        _SESSION, "upload", sent(_UPLOAD), state=state, approval=first["ask_id"]
    )
    assert state._slots["chat-1"]._trusted_patterns == set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "op", "args"),
    [
        pytest.param("dashboard:chat-2", "upload", None, id="other-session"),
        pytest.param(_SESSION, "snapshot", {}, id="non-card-op"),
        pytest.param(_SESSION, "upload", {"ref": "e9", "path": "/x"}, id="other-call"),
    ],
)
async def test_a_trust_answer_grants_nothing_to_another_call(
    monkeypatch: pytest.MonkeyPatch, session: str, op: str, args: dict[str, Any] | None
) -> None:
    # The answer is bound to the call its card was opened for: another session, an
    # op that never reaches the card check, or other arguments take no grant from it.
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.yodeck.com/media", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    monkeypatch.setattr(mod.browser_sign_in, "run_op", _ran_ok)
    state = _person()
    state._slots["chat-2"] = SimpleNamespace(
        key="chat-2", _trusted_patterns=set(), _trusted_pattern_deadlines={}
    )
    _on_page("https://app.yodeck.com/media")
    hub_mod.get_live_hub()._session(
        bht.browser_session_key("dashboard:chat-2")
    ).url = "https://app.yodeck.com/media"
    first, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    state.answer(first["ask_id"], card.trust_label("app.yodeck.com"))
    call = _UPLOAD if args is None else args
    assert card.approved_trust_host(state, session, op, call, first["ask_id"]) == ""
    await mod.run_browser_op(session, op, dict(call), state=state, approval=first["ask_id"])
    for key in ("chat-1", "chat-2"):
        assert state._slots[key]._trusted_patterns == set()


@pytest.mark.asyncio
async def test_an_unreadable_confirm_list_offers_no_site_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    state.context_builder = SimpleNamespace(hooks=SimpleNamespace(_config=None))  # type: ignore[attr-defined]
    _on_page("https://app.yodeck.com/media")
    await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert _labels(state) == [card.ALLOW, card.DENY]


@pytest.mark.asyncio
async def test_a_dashboard_card_s_turn_is_offered_no_site_grant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.dashboard import card_send

    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    _on_page("https://app.yodeck.com/media")
    with card_send.card_turn(_SESSION):
        answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.DENY]


@pytest.mark.asyncio
async def test_an_app_slot_is_offered_no_site_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _person()
    state._slots["chat-1"]._app = "someapp"
    _on_page("https://app.yodeck.com/media")
    monkeypatch.setattr(mod, "slot_sites", _no_sites)
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(_UPLOAD), state=state)
    assert answer["code"] == "needs_approval"
    assert _labels(state) == [card.ALLOW, card.DENY]


def test_the_card_marks_a_folder_and_a_pattern(tmp_path: Any) -> None:
    (tmp_path / "pics").mkdir()
    (tmp_path / "a.png").write_bytes(b"a")
    shown = card.card_questions(
        "upload",
        {
            "ref": "e4",
            "via": "drop",
            "path": [str(tmp_path / "a.png"), str(tmp_path / "pics"), str(tmp_path / "*.png")],
        },
    )[0]["question"]
    lines = shown.splitlines()
    assert lines[0] == "upload into e4 (drops on it):"
    assert lines[1] == str(tmp_path / "a.png")
    assert lines[2].endswith("(folder: every file inside except hidden files and links)")
    assert lines[3].endswith("(pattern: every matching file)")
    point = card.card_questions("upload", {"x": 40, "y": 60, "via": "drop", "path": "/a"})
    assert point[0]["question"].startswith(
        "upload into the point (40, 60) on the page (drops on it):"
    )


def test_an_app_s_approved_sites_never_cover_upload() -> None:
    from kiro_crew.apps import browser_sites

    call = SimpleNamespace(
        identity_trusted=True,
        mcp_server="kirocrew-core",
        mcp_tool="browser",
        raw_params={"op": "upload", "args": _UPLOAD},
    )
    facts = SimpleNamespace(
        app="someapp", session_key="dashboard:chat-1", call=call, canonical_mcp_name=True
    )
    assert browser_sites.gate_grants(facts) is False


@pytest.mark.asyncio
async def test_the_card_text_is_built_off_the_event_loop() -> None:
    import threading

    seen: list[bool] = []
    real = card._shown

    def _record(op: str, args: dict) -> str:
        seen.append(threading.current_thread() is threading.main_thread())
        return real(op, args)

    state = _State()
    try:
        card._shown = _record  # type: ignore[assignment]
        await card.open_card(state, _SESSION, "upload", _UPLOAD, card_ctx(_UPLOAD))
    finally:
        card._shown = real  # type: ignore[assignment]
    assert seen and not any(seen)


@pytest.mark.asyncio
async def test_the_route_hands_the_op_its_governance_read_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _granted("app.example", "act")
    _on_page("https://u/")
    got: list[Any] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        got.append(ctx.read_allowed)
        return {"ok": True}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    state._slots["chat-1"].agent = "researcher"
    asked: list[tuple[str, ...]] = []

    def _permitted(*call: str) -> bool:
        asked.append(call)
        return False

    monkeypatch.setattr(mod, "_read_permitted", _permitted)
    await mod.run_browser_op(_SESSION, "snapshot", {}, state=state)
    # Named as the tool gate names the caller: its agent and app narrow the profile.
    assert got and got[0]("/x") is False and asked == [(_SESSION, "researcher", "", "/x")]


def test_an_unevaluable_read_check_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.platform import governance_profiles

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no ceiling")

    monkeypatch.setattr(governance_profiles, "governance_permits", _boom)
    assert mod._read_permitted(_SESSION, "", "", "/x") is False


@pytest.mark.asyncio
async def test_the_card_lists_the_files_and_its_allow_sends_only_those(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    photos = tmp_path / "photos"
    photos.mkdir()
    for name in ("a.png", "b.png"):
        (photos / name).write_bytes(b"12")
    got: list[Any] = []

    async def _op(op: str, args: dict, ctx: Any, supervisor: Any, *_caller: Any) -> dict:
        got.append(ctx.upload_groups)
        return {"ok": True, "ref": "e4"}

    monkeypatch.setattr(mod.browser_sign_in, "run_op", _op)
    args = {"ref": "e4", "path": str(photos), "via": "drop"}
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
    assert answer["code"] == "needs_approval" and got == []
    question = state.opened[0][0]["question"]
    a, b = os.path.join("photos", "a.png"), os.path.join("photos", "b.png")
    assert question.splitlines()[-1] == f"Sends 2 files, 4 B: {a}, {b}"
    # A file that lands in the folder after the card is not what the person allowed.
    (photos / "c.png").write_bytes(b"3")
    state.answer(answer["ask_id"], card.ALLOW)
    await mod.run_browser_op(_SESSION, "upload", sent(args), state=state, approval=answer["ask_id"])
    ((groups, _skipped),) = got
    assert [rel for group in groups for _src, rel in group.files] == [
        os.path.join("photos", "a.png"),
        os.path.join("photos", "b.png"),
    ]


def test_the_card_counts_the_files_past_the_first_five(tmp_path: Any) -> None:
    from kiro_crew.browser_harness import upload

    for n in range(7):
        (tmp_path / f"p{n}.png").write_bytes(b"x" * 300)
    groups, _ = upload.expand([str(tmp_path / "*.png")])
    assert upload.card_summary(groups) == (
        "Sends 7 files, 2.1 KB: p0.png, p1.png, p2.png, p3.png, p4.png and 2 more"
    )


@pytest.mark.asyncio
async def test_the_summary_line_does_not_count_against_the_call_cap(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from kiro_crew.browser_harness import upload

    # A call just under the cap as written; the summary line then takes the card past it.
    monkeypatch.setattr(card, "SHOWN_MAX", 500)  # two names can not reach the real one
    first = tmp_path / ("a" * 150 + ".png")
    first.write_bytes(b"x")
    probe = str(tmp_path / "b.png")
    base = len(card._shown("upload", {"ref": "e4", "path": [str(first), probe]}))
    second = tmp_path / ("b" * (1 + card.SHOWN_MAX - 5 - base) + ".png")
    second.write_bytes(b"x")
    args = {"ref": "e4", "path": [str(first), str(second)]}
    assert card.SHOWN_MAX - 10 < len(card._shown("upload", args)) <= card.SHOWN_MAX
    seen: list[bool] = []
    real = upload.card_summary

    def _record(groups: Any) -> str:
        seen.append(threading.current_thread() is threading.main_thread())
        return real(groups)

    state = _State()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upload, "card_summary", _record)
        answer = await card.open_card(state, _SESSION, "upload", args, card_ctx(args))
    assert answer["code"] == "needs_approval", answer
    # The summary reads each file's size on disk, so it runs off the event loop.
    assert seen == [False]


def test_a_dashboard_card_s_turn_gets_no_upload_grant() -> None:
    from kiro_crew.dashboard import card_send

    state = _granted("app.example", "act")
    _on_page("https://app.example/form")
    with card_send.card_turn(_SESSION):
        assert card.site_grant_host(state, _SESSION, "upload", _UPLOAD) == ""
    assert card.site_grant_host(state, _SESSION, "upload", _UPLOAD) == "app.example"
