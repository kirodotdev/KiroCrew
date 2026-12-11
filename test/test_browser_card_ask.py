"""The ask ``js``, ``cdp``, ``http_get`` and ``upload`` wait on (``browser_card_ask``).

The default agent spec grants the whole ``@kirocrew-core`` server, so the host
raises no permission request for a ``browser`` call. Pinned here: the op route
itself puts the step on the chat's live browser view (``browser_step_ask``), runs
it only on Allow once or Trust for that very call, one answer per call, and
refuses where nobody can answer. Nothing typed ever answers a step.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew import browser_host_trust as bht
from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness import step_approval as sa
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod
from kiro_crew.dashboard.handlers import browser_step_ask as steps

_DEFAULTS = Path(__file__).resolve().parents[1] / "src/kiro_crew/config/defaults.json"
_SESSION = "dashboard:chat-1"
_CDP = {"method": "Storage.getCookies"}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    _floor_monkeypatch.setattr(steps, "_audit", lambda *_a, **_k: None)
    _floor_monkeypatch.setattr(bht, "_pending", {})

    async def _no_dns(_url: str) -> None:
        return None  # No name is resolved: no network beyond loopback.

    _floor_monkeypatch.setattr(mod, "check_listed_host", _no_dns)
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


class _State:
    """The dashboard state's half a step reads: one person's slot, waiting marks, the bell."""

    def __init__(self, confirm_tools: tuple[str, ...] = ()) -> None:
        # The operator's confirm list the Trust offer reads: empty unless given.
        config = SimpleNamespace(confirm_tools=list(confirm_tools), confirm_tools_unknown=False)
        self.context_builder = SimpleNamespace(hooks=SimpleNamespace(_config=config))
        self._slots: dict[str, Any] = {
            "chat-1": SimpleNamespace(
                key="chat-1",
                display_title="Gather",
                _trusted_patterns=set(),
                _trusted_pattern_deadlines={},
            )
        }
        self.marks: list[tuple[str, str, str]] = []
        self.notes: list[Any] = []
        self.dismissed: list[str] = []
        self.notification_bus = SimpleNamespace(push=self.notes.append)
        # The chat's live session, which a person's own op route opens with its turn,
        # and the owner windows its event reaches.
        self.windows = 1
        hub = hub_mod.get_live_hub()
        hub._session(bht.browser_session_key(_SESSION)).state = "live"
        hub.bind(self._publish, None)

    async def _publish(self, _event: str, _data: Any) -> int:
        return self.windows

    def mark_question_pending(self, slot_key: str, *, blocking: bool, card_id: str) -> None:
        assert blocking
        self.marks.append(("set", slot_key, card_id))

    def clear_question_pending(self, slot_key: str, **kw: Any) -> bool:
        self.marks.append(("clear", slot_key, str(kw.get("card_id"))))
        return True

    async def dismiss_notification(self, *, source: str, key: str) -> tuple[bool, bool]:
        self.dismissed.append(key)
        return True, True

    def answer(self, step_id: str, action: str) -> None:
        """The person's press on the view."""
        assert _press(step_id, action) == ""

    @property
    def opened(self) -> list[sa.StepApproval]:
        sess = hub_mod.get_live_hub().get(bht.browser_session_key(_SESSION))
        return list(sess.approvals) if sess is not None else []


def _raw(sup: _Supervisor) -> list[str]:
    return [h for h, _kw in sup.calls if h == "cdp"]


async def _run(state: Any, op: str, args: dict[str, Any], approval: str = "") -> dict[str, Any]:
    answer, _status = await mod.run_browser_op(_SESSION, op, args, state=state, approval=approval)
    return answer


def _press(step_id: str, action: str) -> str:
    step = steps.find(_SESSION, step_id)
    assert step is not None
    return steps.answer(bht.browser_session_key(_SESSION), step, action)


def _on_page(url: str) -> None:
    hub_mod.get_live_hub()._session(bht.browser_session_key(_SESSION)).url = url


def test_the_default_agent_spec_raises_no_host_card_for_the_browser_tool() -> None:
    # Why the ask cannot come from the host's permission request on this spec.
    allowed = json.loads(_DEFAULTS.read_text(encoding="utf-8"))["allowedTools"]
    assert "@kirocrew-core" in allowed


@pytest.mark.asyncio
async def test_cdp_waits_on_the_browser_view_and_runs_only_on_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    assert first["code"] == "needs_approval" and _raw(sup) == []
    [step] = state.opened
    assert step.shown == "cdp Storage.getCookies {}"
    # A DevTools method that reaches other sites offers no Trust, and says why.
    wire = step.wire(1, 1)
    assert "trust_host" not in wire and wire["no_trust"] == sa.NO_TRUST_CDP
    assert _press(first["ask_id"], sa.ACTION_ALLOW) == ""
    ran = await _run(state, "cdp", _CDP, approval=first["ask_id"])
    assert ran["ok"] is True and _raw(sup) == ["cdp"]
    # One answer runs one call.
    again = await _run(state, "cdp", _CDP, approval=first["ask_id"])
    assert again["code"] == "approval_mismatch" and _raw(sup) == ["cdp"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["deny", "composer", "queued", "withdraw", "timeout"])
async def test_every_ending_but_allow_or_trust_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    step = steps.find(_SESSION, first["ask_id"])
    assert step is not None
    key = bht.browser_session_key(_SESSION)
    if ending == "deny":
        assert _press(first["ask_id"], sa.ACTION_DENY) == ""
    elif ending in ("composer", "queued"):
        assert steps.release_for_chat(key, ending) == 1
    elif ending == "withdraw":
        assert (await steps.poll(_SESSION, step, withdraw=True))["outcome"] == sa.CANCELLED
    else:
        steps._expire(key, step)
        assert hub_mod.get_live_hub().get(key).approval_lapsed == "cdp"
    assert step.outcome and not step.runs
    ran = await _run(state, "cdp", _CDP, approval=first["ask_id"])
    assert ran["ok"] is False and _raw(sup) == []


@pytest.mark.asyncio
async def test_a_step_waits_the_whole_window_and_not_on_anyone_watching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No stale rule ends it when nobody polls or looks: only the 30-minute window.
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    step = steps.find(_SESSION, first["ask_id"])
    assert step is not None and steps.WINDOW_S == 30 * 60.0
    loop = asyncio.get_running_loop()
    assert step.timer is not None and step.timer.when() - loop.time() > 29 * 60
    assert not step.outcome


@pytest.mark.asyncio
async def test_the_answer_is_bound_to_its_call_and_its_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    _press(first["ask_id"], sa.ACTION_ALLOW)
    other = await _run(state, "cdp", {"method": "Network.getAllCookies"}, approval=first["ask_id"])
    assert other["code"] == "approval_mismatch" and _raw(sup) == []
    stranger, _ = await mod.run_browser_op(
        "dashboard:chat-2", "cdp", _CDP, state=state, approval=first["ask_id"]
    )
    assert stranger.get("ok") is not True and _raw(sup) == []
    # Neither spent it: the very call still runs.
    ran = await _run(state, "cdp", _CDP, approval=first["ask_id"])
    assert ran["ok"] is True


@pytest.mark.asyncio
async def test_with_no_dashboard_window_open_the_step_is_refused_not_left_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Nobody to ask: as on main, the call is refused rather than waiting for nobody.
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    state.windows = 0
    answer = await _run(state, "cdp", _CDP)
    assert answer["code"] == "needs_person" and answer["error"] == card.NOBODY_TEXT
    assert state.opened == [] and _raw(sup) == []
    await asyncio.sleep(0)
    # The phone hears only of a step someone can answer.
    assert state.marks == []


@pytest.mark.asyncio
async def test_with_the_live_view_turned_off_the_step_is_refused_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    hub = hub_mod.get_live_hub()
    monkeypatch.setattr(hub, "_config", SimpleNamespace(enabled=False))
    answer = await _run(state, "cdp", _CDP)
    assert answer["code"] == "needs_person" and answer["error"] == card.VIEW_OFF_TEXT
    assert _raw(sup) == []


@pytest.mark.asyncio
async def test_a_session_with_no_dashboard_chat_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    answer, _ = await mod.run_browser_op("slack:C1", "cdp", _CDP, state=_State())
    assert answer["code"] == "needs_person" and _raw(sup) == []


@pytest.mark.asyncio
async def test_waiting_sets_the_chat_mark_and_one_bell_note_and_settling_clears_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    assert state.marks == [("set", "chat-1", first["ask_id"])]
    [note] = state.notes
    assert note.channel == "system.approval" and note.url == "/chat?sid=chat-1"
    # Not an approval note: the bell would draw Approve / Reject for that kind.
    assert note.kind == "browser_step"
    assert note.i18n == {"id": "browser_step_waiting", "params": {"chat": "Gather"}}
    _press(first["ask_id"], sa.ACTION_DENY)
    await asyncio.sleep(0)
    assert state.marks[-1] == ("clear", "chat-1", first["ask_id"])
    assert state.dismissed == [f"browser-step:{first['ask_id']}"]


@pytest.mark.asyncio
async def test_an_answer_is_a_press_never_words(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    assert _press(first["ask_id"], "yes, and don't ask me again") == "bad_action"
    # Trust is refused where the step offers none.
    assert _press(first["ask_id"], sa.ACTION_TRUST) == "bad_action"
    assert not state.opened[0].outcome


@pytest.mark.asyncio
async def test_trust_on_a_js_step_runs_it_then_grants_the_site_and_its_scripts_ask_no_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    _on_page("https://app.example/form")
    first = await _run(state, "js", {"expression": "document.title"})
    assert first["code"] == "needs_approval"
    assert state.opened[0].trust_host == "app.example"
    _press(first["ask_id"], sa.ACTION_TRUST)
    ran = await _run(state, "js", {"expression": "document.title"}, approval=first["ask_id"])
    assert ran.get("code") not in ("needs_approval", bht.SCOPE_CHANGED_CODE)
    assert bht.site_grant_covers(bht.trust_key("app.example", "act"), state._slots["chat-1"])
    later = await _run(state, "js", {"expression": "1"})
    assert later.get("code") != "needs_approval"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("cdp", {"method": "Page.reload"}),
        ("http_get", {"url": "https://app.example/"}),
        ("js", {"expression": "1", "target_id": "T2"}),
    ],
)
async def test_trust_is_offered_only_where_the_site_grant_holds(
    monkeypatch: pytest.MonkeyPatch, op: str, args: dict[str, Any]
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    _on_page("https://app.example/form")
    first = await _run(state, op, args)
    assert first["code"] == "needs_approval" and state.opened[0].trust_host == ""
    assert _press(first["ask_id"], sa.ACTION_TRUST) == "bad_action"


@pytest.mark.asyncio
async def test_a_trust_answer_whose_tab_left_the_site_runs_nothing_and_grants_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    sup.tab = {"targetId": "T1", "url": "https://evil.example/", "title": "t"}
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    _on_page("https://app.example/form")
    first = await _run(state, "js", {"expression": "1"})
    _press(first["ask_id"], sa.ACTION_TRUST)
    ran = await _run(state, "js", {"expression": "1"}, approval=first["ask_id"])
    assert ran["code"] == bht.SCOPE_CHANGED_CODE
    assert not bht.site_grant_covers(bht.trust_key("app.example", "act"), state._slots["chat-1"])


@pytest.mark.asyncio
async def test_trust_settles_every_step_waiting_on_the_same_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    _on_page("https://app.example/form")
    a = await _run(state, "js", {"expression": "1"})
    b = await _run(state, "js", {"expression": "2"})
    c = await _run(state, "cdp", _CDP)
    sess = hub_mod.get_live_hub().get(bht.browser_session_key(_SESSION))
    assert hub_mod._approval_wire(sess)["count"] == 3
    _press(a["ask_id"], sa.ACTION_TRUST)
    step_b = steps.find(_SESSION, b["ask_id"])
    step_c = steps.find(_SESSION, c["ask_id"])
    assert step_b is not None and step_c is not None
    # A press answers only the step the person read; the others wait for the grant.
    assert step_b.outcome == "" and step_c.outcome == ""
    sup.tab = {"targetId": "T1", "url": "https://app.example/form", "title": "t"}
    await _run(state, "js", {"expression": "1"}, approval=a["ask_id"])
    # Once that step ran on the site and the grant is stored, it covers the others there.
    assert step_b.outcome == sa.TRUSTED and step_c.outcome == ""


@pytest.mark.asyncio
async def test_a_call_posted_before_any_answer_ends_its_step_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    early = await _run(state, "cdp", _CDP, approval=first["ask_id"])
    assert early["code"] == "not_allowed" and _raw(sup) == [] and state.opened == []
    await asyncio.sleep(0)
    assert state.marks[-1] == ("clear", "chat-1", first["ask_id"])


@pytest.mark.asyncio
async def test_the_finished_turn_ends_its_waiting_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, "cdp", _CDP)
    step = steps.find(_SESSION, first["ask_id"])
    assert step is not None
    hub_mod.get_live_hub()._fold(hub_mod.get_live_hub().get(bht.browser_session_key(_SESSION)))
    assert step.outcome == sa.CANCELLED and state.opened == []


def test_the_step_shows_the_whole_call() -> None:
    cdp = card._shown("cdp", {"method": "Runtime.evaluate", "params": {"expression": "1+1"}})
    assert cdp == 'cdp Runtime.evaluate {"expression": "1+1"}'
    fetch = card._shown(
        "http_get", {"url": "https://h.example/p?d=1", "headers": {"Accept": "text/html"}}
    )
    assert fetch == "http_get https://h.example/p?d=1\nAccept: text/html"
    assert card._shown("js", {"expression": "document.title"}) == "js document.title"
    framed = card._shown("js", {"expression": "1", "target_id": "F-pay"})
    assert framed == "js (in tab or frame F-pay) 1"
    files = card._shown("upload", {"ref": "e4", "path": ["/home/u/a.pdf", "/home/u/b.png"]})
    assert files == "upload into e4:\n/home/u/a.pdf\n/home/u/b.png"


@pytest.mark.asyncio
async def test_a_call_too_long_to_show_whole_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    args = {"method": "Runtime.evaluate", "params": {"expression": "x" * card.SHOWN_MAX}}
    assert (await _run(state, "cdp", args))["code"] == "too_long_for_card"
    assert state.opened == [] and _raw(sup) == []


@pytest.mark.asyncio
async def test_any_other_op_runs_with_no_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    answer = await _run(state, "snapshot", {})
    assert answer["ok"] is True and state.opened == []


# --- the browser tool's half: park on the step, post again on an answer ---------


def _shim(monkeypatch: pytest.MonkeyPatch, poll_replies: list[dict[str, Any]]) -> list[Any]:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import browser as tool

    posts: list[Any] = []

    def _command(key: str, op: str, args: dict, header: str, timeout: float, approval: str = ""):
        posts.append((op, args, approval))
        if not approval:
            return 200, {"ok": False, "code": "needs_approval", "ask_id": "a" * 32}
        return 200, {"ok": True, "result": {"ok": True, "result": "[]"}}

    def _poll(key: str, ask_id: str, header: str, timeout: float) -> tuple[int, dict]:
        posts.append(("poll", ask_id))
        return 200, poll_replies.pop(0)

    monkeypatch.setattr(tool, "_post_command", _command)
    monkeypatch.setattr(tool, "_post_ask_poll", _poll)
    monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: {})
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: _SESSION)
    monkeypatch.setattr(mcp_core, "_vet_browse_governance", lambda _k: "")
    monkeypatch.setattr(mcp_core, "_session_key_header_error", lambda _k: "")
    return posts


def _drive(parked: Any) -> str:
    for _ in range(10):
        text = parked.step()
        if text is not None:
            return text
    raise AssertionError("the parked call never ended")


@pytest.mark.parametrize("outcome", [sa.ALLOWED, sa.TRUSTED])
def test_the_tool_parks_on_the_step_and_posts_again_on_allow_or_trust(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"done": False}, {"done": True, "outcome": outcome}])
    parked = tool.browser("browser", {"op": "cdp", "args": _CDP})
    assert isinstance(parked, tool._CardWait)
    assert "Error" not in _drive(parked)
    assert [p for p in posts if p[0] != "poll"] == [("cdp", _CDP, ""), ("cdp", _CDP, "a" * 32)]


@pytest.mark.parametrize("outcome", [sa.DENIED, sa.TIMED_OUT, sa.CANCELLED])
def test_a_step_that_ends_any_other_way_posts_nothing_more(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"done": True, "outcome": outcome}])
    parked = tool.browser("browser", {"op": "cdp", "args": _CDP})
    assert "not_allowed" in _drive(parked)
    assert [p for p in posts if p[0] != "poll"] == [("cdp", _CDP, "")]


@pytest.mark.parametrize(
    ("ending", "where"),
    [("composer", "follows as the next user message"), ("queued", "once this turn ends")],
)
def test_a_reply_in_chat_runs_nothing_and_points_the_agent_at_the_message(
    monkeypatch: pytest.MonkeyPatch, ending: str, where: str
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"done": True, "outcome": ending}])
    parked = tool.browser("browser", {"op": "upload", "args": {"path": "/x/a.png"}})
    text = _drive(parked)
    assert [p for p in posts if p[0] != "poll"] == [("upload", {"path": "/x/a.png"}, "")]
    assert "replied in chat" in text and where in text and "not_allowed" not in text


def test_a_stopped_tool_withdraws_its_step(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import browser as tool

    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(mcp_core, "_post", lambda path, body, **_k: sent.append((path, body)))
    parked = tool._CardWait(
        op="cdp",
        op_args=_CDP,
        ask_id="s1",
        body_key=_SESSION,
        session_header="h",
        timeout_s=tool.FAST_COMMAND_TIMEOUT_SECS,  # flake-ok: cancel() never waits on it
    )
    parked.cancel()
    assert sent == [
        (tool.ASK_POLL_PATH, {"session_key": _SESSION, "ask_id": "s1", "withdraw": True})
    ]
