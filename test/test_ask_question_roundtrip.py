"""Tests for the blocking ask_question round-trip.

Covers the three states the agent can observe (answered / timed out /
dismissed), the redaction pass on the broadcast payload, the slot-scoped
cancel, and the two HTTP handlers.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from redaction_structured_cases import ALNUM, synth

from kiro_crew.dashboard.state import DashboardState, _ChatSlot

# ── Helpers ──


def _state() -> DashboardState:
    """A DashboardState with WS broadcast captured instead of sent.

    The two channels are captured separately on purpose: question payloads must
    go to the OWNER channel only, so a test can assert the all-clients channel
    stays empty. ``broadcasts`` is the owner channel because that is where every
    question event belongs.
    """
    st = DashboardState.__new__(DashboardState)
    st._pending_questions = {}
    st._question_futures = {}
    st._agent_asks = {}
    # A question records itself on its slot so the session reports needs_input,
    # so the stub owns a real slot map and a stubbed push — without them the
    # marker path would AttributeError instead of being exercised.
    st._slots = {}
    st.push_slots_update = MagicMock()  # type: ignore[method-assign]
    st.broadcasts: list[tuple[str, dict]] = []  # type: ignore[attr-defined]
    st.broadcasts_all: list[tuple[str, dict]] = []  # type: ignore[attr-defined]
    st.broadcast_ws_owners = lambda kind, payload: st.broadcasts.append(  # type: ignore[assignment,attr-defined]
        (kind, payload)
    )
    st.broadcast_ws = lambda kind, payload: st.broadcasts_all.append(  # type: ignore[assignment,attr-defined]
        (kind, payload)
    )
    st._log = MagicMock()
    return st


def _questions(text: str = "Which approach?") -> list[dict]:
    return [
        {
            "question": text,
            "header": "SCOPE",
            "options": [
                {"label": "Option A", "description": "the safe one"},
                {"label": "Option B", "description": ""},
            ],
            "multiSelect": False,
        }
    ]


# ── request_question / resolve_question ──


@pytest.mark.asyncio
async def test_answered_question_returns_answer_map() -> None:
    st = _state()

    async def answer_soon() -> None:
        # Yield until request_question has registered its future.
        for _ in range(50):
            if "a1" in st._question_futures:
                break
            await asyncio.sleep(0)
        assert st.resolve_question("a1", {"Which approach?": "Option B"})

    _, result = await asyncio.gather(
        answer_soon(),
        st.request_question("a1", "chat-1", _questions(), timeout=5),
    )
    assert result == {"Which approach?": "Option B"}
    # Registries are cleaned up so a late duplicate answer cannot land.
    assert st._pending_questions == {}
    assert st._question_futures == {}


@pytest.mark.asyncio
async def test_broadcasts_question_card_then_resolved() -> None:
    st = _state()

    async def answer_soon() -> None:
        for _ in range(50):
            if "a2" in st._question_futures:
                break
            await asyncio.sleep(0)
        st.resolve_question("a2", {"Which approach?": "Option A"})

    await asyncio.gather(
        answer_soon(),
        st.request_question("a2", "chat-7", _questions(), timeout=5),
    )
    kinds = [k for k, _ in st.broadcasts]  # type: ignore[attr-defined]
    # The shared decision frames (pending, then resolved) ride the same owner
    # channel as the card, between the card and its retirement.
    assert kinds == [
        "question_card",
        "shared_crew.decision",
        "shared_crew.decision",
        "question_card_resolved",
    ]
    card = st.broadcasts[0][1]  # type: ignore[attr-defined]
    assert card["ask_id"] == "a2"
    assert card["slot"] == "chat-7"
    # The resolved event carries identity and outcome for every other window.
    assert st.broadcasts[-1][1] == {"ask_id": "a2", "reason": "answered"}  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_timeout_returns_none_and_clears_card() -> None:
    st = _state()
    result = await st.request_question("a3", "chat-1", _questions(), timeout=1)
    assert result is None
    assert st._pending_questions == {}
    # The card must be retracted, otherwise it stays clickable and 404s.
    assert (
        "question_card_resolved",
        {"ask_id": "a3", "reason": "expired"},
    ) in st.broadcasts  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_dismissal_is_indistinguishable_from_timeout() -> None:
    st = _state()

    async def dismiss_soon() -> None:
        for _ in range(50):
            if "a4" in st._question_futures:
                break
            await asyncio.sleep(0)
        st.resolve_question("a4", None)

    _, result = await asyncio.gather(
        dismiss_soon(),
        st.request_question("a4", "chat-1", _questions(), timeout=5),
    )
    assert result is None


@pytest.mark.asyncio
async def test_timeout_is_clamped_to_max() -> None:
    st = _state()
    seen: dict[str, float] = {}

    async def fake_wait_for(fut, timeout):  # type: ignore[no-untyped-def]
        seen["timeout"] = timeout
        raise asyncio.TimeoutError

    with patch("asyncio.wait_for", fake_wait_for):
        await st.request_question("a5", "chat-1", _questions(), timeout=999_999)
    assert seen["timeout"] == DashboardState._QUESTION_TIMEOUT_MAX


@pytest.mark.asyncio
async def test_question_text_is_redacted_before_broadcast() -> None:
    st = _state()
    # The stub redactors below key off opaque sentinels rather than a hostname
    # substring. Matching on a hostname fragment (`"evil.example.com" in s`) is
    # the incomplete-URL-substring-sanitization anti-pattern — CodeQL flags it
    # even in a test double, and rightly so: it is the exact shape of a real
    # sanitizer bug. What this test actually asserts is that request_question
    # routes every text field through the redactors, so the stubs need no URL
    # parsing at all.
    leaky = _questions("Post to LEAKY_URL_SENTINEL please")
    leaky[0]["options"][0]["label"] = "LEAKY_CRED_SENTINEL"

    with (
        patch(
            "kiro_crew.dashboard.state.redact_exfiltration_urls",
            side_effect=lambda s: (("<url-redacted>", 1) if "LEAKY_URL_SENTINEL" in s else (s, 0)),
        ),
        patch(
            "kiro_crew.dashboard.state.redact_credentials",
            side_effect=lambda s: (
                ("<cred-redacted>", 1) if "LEAKY_CRED_SENTINEL" in s else (s, 0)
            ),
        ),
    ):
        await st.request_question("a6", "chat-1", leaky, timeout=1)

    card = st.broadcasts[0][1]  # type: ignore[attr-defined]
    assert card["questions"][0]["question"] == "<url-redacted>"
    assert card["questions"][0]["options"][0]["label"] == "<cred-redacted>"
    # The caller's list must not be mutated in place.
    assert "LEAKY_URL_SENTINEL" in leaky[0]["question"]


def test_resolve_unknown_question_returns_false() -> None:
    st = _state()
    assert st.resolve_question("nope", {"q": "a"}) is False


@pytest.mark.asyncio
async def test_cancel_questions_for_slot_only_targets_that_slot() -> None:
    st = _state()
    task_a = asyncio.ensure_future(st.request_question("mine", "chat-1", _questions(), timeout=30))
    task_b = asyncio.ensure_future(st.request_question("other", "chat-2", _questions(), timeout=30))
    for _ in range(50):
        if len(st._question_futures) == 2:
            break
        await asyncio.sleep(0)

    assert st.cancel_questions_for_slot("chat-1") == 1
    assert await task_a is None
    assert not task_b.done()

    st.resolve_question("other", {"Which approach?": "Option A"})
    assert await task_b == {"Which approach?": "Option A"}


# ── HTTP handlers ──


def _as_owner(request: MagicMock, user: str = "local-app") -> MagicMock:
    """Give a fake request the dashboard-owner identity.

    ``is_owner_dashboard_request`` needs BOTH an explicit empty app claim and a
    dashboard-user subject. With no ``owner_id`` configured on the state
    fixture, the signed local bootstrap subject ``local-app`` IS the owner --
    the same identity the ``ask_question`` MCP tool carries, since its token is
    minted as ``generate_token(owner_id or "local-app")``.

    It reads the claim three ways (``in``, ``[]`` and ``.get``), so all three are
    wired to one dict rather than left as default MagicMock attributes -- a bare
    ``request["app"]`` returns a MagicMock, which is not ``""`` and silently
    fails the gate.
    """
    claims = {"app": "", "user": user}
    request.__contains__.side_effect = lambda k: k in claims
    request.__getitem__.side_effect = lambda k: claims[k]
    request.get = lambda k, d="": claims.get(k, d)
    return request


@pytest.mark.asyncio
async def test_handler_rejects_unknown_slot() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st._slots = {}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"session_key": "dashboard:chat-9", "questions": _questions()}

    request.json = _json
    resp = await api_ask_question(request)
    # 404 rather than blocking for the full window on a card nobody renders.
    assert resp.status == 404


@pytest.mark.asyncio
async def test_handler_rejects_invalid_question_payload() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"session_key": "dashboard:chat-1", "questions": []}

    request.json = _json
    resp = await api_ask_question(request)
    assert resp.status == 400


@pytest.mark.asyncio
async def test_answer_handler_resolves_pending_question() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    task = asyncio.ensure_future(st.request_question("h1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "h1" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "h1"}

    async def _json() -> dict:
        return {"answers": {"Which approach?": "Option B"}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 200
    assert await task == {"Which approach?": "Option B"}


@pytest.mark.asyncio
async def test_answer_handler_404s_on_expired_question() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "gone"}

    async def _json() -> dict:
        return {"answers": {"q": "a"}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 404


@pytest.mark.asyncio
async def test_answer_handler_coerces_nested_values_to_str() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    task = asyncio.ensure_future(st.request_question("h2", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "h2" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "h2"}

    async def _json() -> dict:
        return {"answers": {"q": {"nested": ["structure"]}}}

    request.json = _json
    await api_ask_question_answer(request)
    answers = await task
    assert answers is not None
    # Structure is flattened so it cannot smuggle shape into the transcript.
    assert isinstance(answers["q"], str)


@pytest.mark.asyncio
async def test_oversized_answer_is_rejected_not_truncated() -> None:
    """Truncating would resolve the wait on input the user cannot see was cut.

    Answers are echoed into the model context, so they are bounded — but slicing
    silently clears the card and lets the agent proceed on a mangled answer with
    no way to resend. A 400 leaves the card up (the frontend clears only on
    success or 404) so the user can shorten and retry.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
    from kiro_crew.validation import _ASK_MAX_ANSWER_LEN

    st = _state()
    task = asyncio.ensure_future(st.request_question("cap1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "cap1" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "cap1"}

    async def _json() -> dict:
        return {"answers": {"q": "x" * (_ASK_MAX_ANSWER_LEN + 1)}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 400
    assert str(_ASK_MAX_ANSWER_LEN) in json.loads(resp.text)["error"]
    # Critically, the wait is still open: the answer was not accepted, so the
    # user can retry rather than the agent resuming on truncated input.
    assert not task.done()

    assert st.resolve_question("cap1", None)
    assert await task is None


@pytest.mark.asyncio
async def test_answer_at_the_limit_is_accepted() -> None:
    """The boundary itself must still work, or the cap is off by one."""
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
    from kiro_crew.validation import _ASK_MAX_ANSWER_LEN

    st = _state()
    task = asyncio.ensure_future(st.request_question("cap2", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "cap2" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "cap2"}

    async def _json() -> dict:
        return {"answers": {"q": "x" * _ASK_MAX_ANSWER_LEN}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 200
    answers = await task
    assert answers is not None and len(answers["q"]) == _ASK_MAX_ANSWER_LEN


@pytest.mark.asyncio
async def test_too_many_answer_entries_rejected() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
    from kiro_crew.validation import _ASK_MAX_QUESTIONS

    st = _state()
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "cap2"}

    async def _json() -> dict:
        return {"answers": {f"q{i}": "a" for i in range(_ASK_MAX_QUESTIONS + 1)}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 400


@pytest.mark.asyncio
async def test_dismissed_body_unblocks_with_no_answer() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    task = asyncio.ensure_future(st.request_question("h3", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "h3" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    request.match_info = {"ask_id": "h3"}

    async def _json() -> dict:
        return {"dismissed": True}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 200
    assert await task is None


# ── Route registration ──


def test_ask_question_routes_are_registered() -> None:
    """Guards the wiring itself: a handler nobody can reach is a silent no-op."""
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_mcp_routes

    app = web.Application()
    _register_mcp_routes(app)
    routes = {(r.method, r.resource.canonical) for r in app.router.routes() if r.resource}
    assert ("POST", "/api/ask-question") in routes
    assert ("POST", "/api/ask-question/{ask_id}/answer") in routes
    assert ("POST", "/api/ask-question/dismiss") in routes


# ── Authorization: app tokens are refused ──


@pytest.mark.asyncio
async def test_app_token_cannot_ask_a_question() -> None:
    """An app token must not be able to post a card into any slot.

    `_enforce_app_scope` only checks the route is in the app's manifest
    allowlist, not slot ownership — so without this gate an app listing
    /api/ask-question could target the owner's slot, broadcast a crafted card,
    and read the typed answer out of its own blocked response.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    request.__contains__.return_value = True
    request.get = lambda k, d="": "evil-app" if k == "app" else d

    async def _json() -> dict:
        return {"session_key": "dashboard:chat-1", "questions": _questions()}

    request.json = _json
    resp = await api_ask_question(request)
    assert resp.status == 403
    # Specifically the app gate, not the owner gate that follows it: otherwise
    # this test would keep passing if the app denial were deleted.
    assert "app token" in json.loads(resp.text)["error"]
    # And it must not have broadcast anything.
    assert st.broadcasts == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_app_token_cannot_answer_a_question() -> None:
    """The answer endpoint resolves by ask_id alone, so it needs the same gate."""
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    task = asyncio.ensure_future(st.request_question("authz1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "authz1" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    request.match_info = {"ask_id": "authz1"}
    request.__contains__.return_value = True
    request.get = lambda k, d="": "evil-app" if k == "app" else d

    async def _json() -> dict:
        return {"answers": {"Which approach?": "Option A"}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 403
    # The question must still be pending — the app cannot resolve it.
    assert not task.done()
    st.resolve_question("authz1", None)
    await task


@pytest.mark.asyncio
async def test_dashboard_user_token_is_still_allowed() -> None:
    """The gate must not lock out the legitimate caller (empty app)."""
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {
            "session_key": "dashboard:chat-1",
            "questions": _questions(),
            # 1s, not 15s: the assertion below is only that the owner-gate does not
            # REFUSE this caller, and the handler waits out this whole window to reach
            # it. At 15s this was the slowest test in the suite.
            "timeout_secs": 1,
        }

    request.json = _json
    with patch("kiro_crew.dashboard.handlers.ask_question.sel"):
        resp = await api_ask_question(request)
    # Times out (nobody answers) rather than being refused.
    assert resp.status == 200


# ── Body shape: valid JSON that is not an object ──


@pytest.mark.asyncio
async def test_non_object_body_is_400_not_500() -> None:
    """`[]` / `null` / scalars parse fine then blow up on .get() as a 500."""
    from kiro_crew.dashboard.handlers.ask_question import (
        api_ask_question,
        api_ask_question_answer,
    )

    for payload in ([], None, "str", 7):
        st = _state()
        st._slots = {"chat-1": _ChatSlot("chat-1")}

        ask = MagicMock()
        ask.app = {"state": st}
        _as_owner(ask)

        async def _json(p=payload):
            return p

        ask.json = _json
        resp = await api_ask_question(ask)
        assert resp.status == 400, f"ask: {payload!r}"

        ans = MagicMock()
        ans.app = {"state": st}
        ans.match_info = {"ask_id": "x"}
        _as_owner(ans)
        ans.json = _json
        resp = await api_ask_question_answer(ans)
        assert resp.status == 400, f"answer: {payload!r}"


# ── cancel_questions_for_slot is actually wired (Arbiter BLOCK item 1) ──


@pytest.mark.asyncio
async def test_unblock_pending_waits_releases_both_waits() -> None:
    """The shared chokepoint must release approvals AND questions.

    `cancel_questions_for_slot` needs a production caller, since
    agent-questions.md documented it as a guarantee — a documented safety
    property with no call site is worse than no property.
    """
    from unittest.mock import MagicMock, patch

    from kiro_crew.dashboard.chat_handlers import _unblock_pending_waits

    st = _state()
    task = asyncio.ensure_future(st.request_question("ask-u", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)
    slot = MagicMock()
    slot.key = "chat-1"

    with patch("kiro_crew.dashboard.chat_handlers._reject_pending_approvals") as rejected:
        _unblock_pending_waits(st, slot)

    # Withdrawn synchronously, before the waiting task gets a loop turn.
    resolutions = getattr(st, "_recent_question_resolutions", {})
    assert {k: v[0] for k, v in resolutions.items()} == {"ask-u": "withdrawn"}
    assert await task is None
    rejected.assert_called_once_with(slot, keep_open_cards=False)


def _chat_handler_source() -> str:
    """chat_handlers.py and the chat_api owners it composes, as one text."""
    dashboard = Path(__file__).resolve().parents[1] / "src/kiro_crew/dashboard"
    owners = sorted((dashboard / "chat_api").glob("[!_]*.py"))
    assert owners, "no chat_api owner found beside chat_handlers.py"
    return "\n".join(
        path.read_text(encoding="utf-8") for path in [dashboard / "chat_handlers.py", *owners]
    )


def test_every_stop_path_uses_the_combined_chokepoint() -> None:
    """No stop path may call the approval half alone.

    Asserted on source because the alternative — three separate integration
    tests through the stop handlers — would still not catch a FOURTH path added
    later, which is precisely how this defect arose.
    """
    src = _chat_handler_source()

    # The only permitted _reject_pending_approvals reference outside its own
    # definition is the one inside _unblock_pending_waits.
    body = src.split("def _unblock_pending_waits", 1)
    assert len(body) == 2, "the combined chokepoint helper is gone"
    before, after = body
    # Its definition and docstring reference are fine; count real call sites in
    # the rest of the module (after the helper).
    # One limited to the cards no turn waits on (``open_cards_only``) unblocks nothing.
    stray = re.findall(r"_reject_pending_approvals\(slot(?!, open_cards_only=True\)).*", after)
    assert len(stray) == 1, (
        "every stop/interrupt/delete path must call _unblock_pending_waits, not "
        f"_reject_pending_approvals directly; stray call sites: {stray}"
    )
    assert after.count("_unblock_pending_waits(state, slot)") >= 4, (
        "expected the force-stop, soft-stop, interrupt and slot-delete paths to "
        "use the combined chokepoint"
    )


# ── Authorization: owner-only, not merely "not an app" ──


@pytest.mark.asyncio
async def test_non_owner_dashboard_token_cannot_ask() -> None:
    """A non-owner dashboard session must not be able to address a card.

    Every allowed Slack user can mint a dashboard token (`!dashboard`), and that
    token carries an EMPTY app claim -- so it clears the app-token gate while
    belonging to someone who is not the owner. Such a caller could target any
    slot, phish the owner with crafted options, and read the typed answer out of
    its own blocked response.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st.owner_id = "U_OWNER"
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request, user="U_SOMEONE_ELSE")

    async def _json() -> dict:
        return {"session_key": "dashboard:chat-1", "questions": _questions()}

    request.json = _json
    resp = await api_ask_question(request)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_non_owner_dashboard_token_cannot_answer() -> None:
    """Nor resolve a card the owner is still looking at.

    Otherwise a non-owner feeds the blocked agent an answer the owner never gave.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    st.owner_id = "U_OWNER"
    task = asyncio.ensure_future(st.request_question("ask-1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    request.match_info = {"ask_id": "ask-1"}
    _as_owner(request, user="U_SOMEONE_ELSE")

    async def _json() -> dict:
        return {"answers": {"Which approach?": "Option A"}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 403
    # The owner's card is untouched: still pending, still blocking.
    assert not task.done()

    assert st.resolve_question("ask-1", None)
    assert await task is None


@pytest.mark.asyncio
async def test_configured_owner_is_allowed() -> None:
    """The gate must not lock out the legitimate owner."""
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer

    st = _state()
    st.owner_id = "U_OWNER"
    task = asyncio.ensure_future(st.request_question("ask-2", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    request.match_info = {"ask_id": "ask-2"}
    _as_owner(request, user="U_OWNER")

    async def _json() -> dict:
        return {"answers": {"Which approach?": "Option A"}}

    request.json = _json
    resp = await api_ask_question_answer(request)
    assert resp.status == 200
    assert await task == {"Which approach?": "Option A"}


# ── Reconnect rehydration ──


@pytest.mark.asyncio
async def test_pending_endpoint_lists_unanswered_cards() -> None:
    """`question_card` is one-shot, so a reload needs a rehydration source.

    Without this the agent stays blocked with nothing on screen until its window
    elapses.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending

    st = _state()
    task = asyncio.ensure_future(st.request_question("ask-3", "chat-7", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    resp = await api_ask_question_pending(request)
    assert resp.status == 200
    payload = json.loads(resp.text)
    rows = payload["pending"]
    assert [(r["ask_id"], r["slot"]) for r in rows] == [("ask-3", "chat-7")]
    assert rows[0]["questions"][0]["question"] == "Which approach?"
    assert payload["resolved"] == {}

    st.resolve_question("ask-3", None)
    assert await task is None

    # Once resolved it must disappear, or a reload resurrects a dead card.
    payload = json.loads((await api_ask_question_pending(request)).text)
    assert payload == {"pending": [], "resolved": {"ask-3": "dismissed"}}


@pytest.mark.asyncio
async def test_pending_endpoint_is_owner_only() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending

    st = _state()
    st.owner_id = "U_OWNER"
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request, user="U_SOMEONE_ELSE")
    resp = await api_ask_question_pending(request)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_pending_endpoint_returns_recent_resolution_reason_to_owner_only() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending

    st = _state()
    task = asyncio.ensure_future(
        st.request_question("ask-recent", "chat-1", _questions(), timeout=30)
    )
    for _ in range(50):
        if "ask-recent" in st._question_futures:
            break
        await asyncio.sleep(0)
    st.resolve_question("ask-recent", {"Which approach?": "Option A"})
    assert await task == {"Which approach?": "Option A"}

    owner = MagicMock()
    owner.app = {"state": st}
    _as_owner(owner)
    payload = json.loads((await api_ask_question_pending(owner)).text)
    assert payload["pending"] == []
    assert payload["resolved"] == {"ask-recent": "answered"}

    non_owner = MagicMock()
    non_owner.app = {"state": st}
    _as_owner(non_owner, user="U_SOMEONE_ELSE")
    st.owner_id = "U_OWNER"
    assert (await api_ask_question_pending(non_owner)).status == 403


# ── Session resets release the blocking wait ──


def test_every_session_reset_goes_through_the_chokepoint() -> None:
    """Switch handlers reset the session, which tears down the agent.

    A pending question lives in dashboard state rather than in the session, so
    it survives the reset: the card stays on screen and the blocked request holds
    an MCP worker with no agent left to receive the answer. Asserted on source
    because the alternative -- an integration test per switch handler -- still
    would not catch a SIXTH handler added later, which is exactly how the stop
    paths drifted before.
    """
    src = _chat_handler_source()

    body = src.split("async def _reset_slot_session", 1)
    assert len(body) == 2, "the reset chokepoint is gone"
    # Exactly one raw `sessions.reset` may remain: the one inside the helper.
    assert body[1].count("await state.sessions.reset(") == 1, (
        "a switch handler resets the session directly, so a pending "
        "ask_question would outlive the agent it was waiting on"
    )
    direct = body[1].count("await _reset_slot_session(")
    via_warn = body[1].count("await _reset_slot_session_or_warn(")
    assert direct + via_warn >= 10, (
        "expected the agent, model, bulk-model, reasoning-effort and workspace "
        "switches (plus reload) to reset through the chokepoint — directly or "
        "via _reset_slot_session_or_warn, which wraps it"
    )


@pytest.mark.asyncio
async def test_reset_chokepoint_cancels_pending_questions() -> None:
    """The helper itself must actually release the wait, not just exist."""
    from kiro_crew.dashboard.chat_handlers import _reset_slot_session

    st = _state()
    st.sessions = MagicMock()

    async def _reset(
        _key: str, *, skip_if_busy: bool = False, forget_unused_start: bool = False
    ) -> bool:
        return True

    st.sessions.reset = _reset
    task = asyncio.ensure_future(st.request_question("ask-4", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)

    slot = MagicMock()
    slot.key = "chat-1"
    with patch("kiro_crew.dashboard.chat_handlers._reject_pending_approvals"):
        await _reset_slot_session(st, slot, "dashboard:chat-1")

    # Unblocked with no answer rather than left hanging until timeout.
    assert await task is None


# ── Owner-scoped broadcast ──


@pytest.mark.asyncio
async def test_question_events_go_only_to_owner_sockets() -> None:
    """The card must not fan out to non-owner dashboard sockets.

    Owner-gating the HTTP endpoints buys nothing if the payload still reaches
    every socket: an allowed Slack user's `!dashboard` session registers as an
    ordinary WS client, so a plain broadcast would hand them the owner's question
    text, options, and ask_id.
    """
    st = _state()
    task = asyncio.ensure_future(st.request_question("ask-own", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if st._question_futures:
            break
        await asyncio.sleep(0)

    assert [k for k, _ in st.broadcasts] == ["question_card", "shared_crew.decision"]
    # The all-clients channel must stay untouched for both events.
    assert st.broadcasts_all == []  # type: ignore[attr-defined]

    st.resolve_question("ask-own", None)
    assert await task is None
    assert [k for k, _ in st.broadcasts] == [
        "question_card",
        "shared_crew.decision",
        "shared_crew.decision",
        "question_card_resolved",
    ]
    assert st.broadcasts_all == []  # type: ignore[attr-defined]


def test_broadcast_ws_owners_targets_the_owner_client_set() -> None:
    """The helper itself must send to _owner_ws_clients, not _ws_clients."""
    st = DashboardState.__new__(DashboardState)
    owner_ws = MagicMock()
    st._owner_ws_clients = {owner_ws}
    st._ws_clients = {owner_ws, MagicMock()}
    sent: list[str] = []
    st._send_ws_owners = lambda msg: sent.append(msg)  # type: ignore[assignment]
    st._send_ws_all = lambda msg_type, data, msg: pytest.fail(  # type: ignore[assignment]
        "question payloads must never use the all-clients channel"
    )

    st.broadcast_ws_owners("question_card", {"ask_id": "x"})
    assert len(sent) == 1
    assert json.loads(sent[0]) == {"type": "question_card", "data": {"ask_id": "x"}}


# ── Watchdog-bounded window + post-redaction collision ──


def test_question_window_stays_under_the_tool_stall_watchdog() -> None:
    """The wait must end before ACP declares the turn dead.

    `acp/client_timeouts.py::_TOOL_STALL_TIMEOUT` is armed once a tool call is dispatched,
    and a blocked ask_question emits no progress frames — so a window at or beyond
    that value lets the watchdog kill the turn, after which an answer has no turn
    left to return to. The ceiling was copied from the `wait` tool (1800s), which
    is a different mechanism; that was the bug.
    """
    from kiro_crew.acp.client import _TOOL_STALL_TIMEOUT
    from kiro_crew.validation import ASK_QUESTION_SCHEMA

    assert DashboardState._QUESTION_TIMEOUT_MAX < _TOOL_STALL_TIMEOUT
    assert DashboardState._QUESTION_TIMEOUT_DEFAULT <= DashboardState._QUESTION_TIMEOUT_MAX
    # The agent-facing schema must not advertise more than the server will honour,
    # or a caller asks for 1800s, gets silently clamped, and the turn dies anyway.
    spec = {f.name: f for f in ASK_QUESTION_SCHEMA.fields}["timeout_secs"]
    assert spec.max_val is not None
    assert spec.max_val <= DashboardState._QUESTION_TIMEOUT_MAX
    assert spec.max_val < _TOOL_STALL_TIMEOUT


@pytest.mark.asyncio
async def test_questions_identical_after_redaction_are_rejected() -> None:
    """Redaction is lossy, and the answer map is keyed by the REDACTED text.

    Two questions differing only inside a credential pass the pre-redaction
    duplicate check, then collapse to one key here — so one answer would
    overwrite the other and the agent would resume on incomplete input.
    """
    st = _state()
    colliding = _questions("Use LEAKY_CRED_SENTINEL now?") + [
        {
            "question": "Use LEAKY_CRED_SENTINEL2 now?",
            "header": "SCOPE",
            "options": [{"label": "Yes", "description": ""}],
        }
    ]

    with (
        patch(
            "kiro_crew.dashboard.state.redact_credentials",
            side_effect=lambda s: (
                ("Use <cred> now?", 1) if "LEAKY_CRED_SENTINEL" in s else (s, 0)
            ),
        ),
        patch(
            "kiro_crew.dashboard.state.redact_exfiltration_urls",
            side_effect=lambda s: (s, 0),
        ),
    ):
        with pytest.raises(ValueError, match="after redaction"):
            await st.request_question("ask-collide", "chat-1", colliding, timeout=30)

    # And it must not leave an orphan future behind: nothing would ever resolve it.
    assert st._question_futures == {}
    assert st._pending_questions == {}
    assert st.broadcasts == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_option_labels_identical_after_redaction_are_rejected() -> None:
    """Distinct validated labels must remain distinct after lossy redaction."""
    st = _state()
    colliding = _questions()
    colliding[0]["options"] = [
        {"label": "Deploy LEAKY_CRED_SENTINEL", "description": "staging"},
        {"label": "Deploy LEAKY_CRED_SENTINEL2", "description": "production"},
    ]

    with (
        patch(
            "kiro_crew.dashboard.state.redact_credentials",
            side_effect=lambda s: (("Deploy <cred>", 1) if "LEAKY_CRED_SENTINEL" in s else (s, 0)),
        ),
        patch(
            "kiro_crew.dashboard.state.redact_exfiltration_urls",
            side_effect=lambda s: (s, 0),
        ),
    ):
        with pytest.raises(ValueError, match="option labels.*after redaction"):
            await st.request_question("ask-option-collide", "chat-1", colliding, timeout=30)

    # Reject before registering or broadcasting; no unanswerable card may exist.
    assert st._question_futures == {}
    assert st._pending_questions == {}
    assert st.broadcasts == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_collision_surfaces_as_400_not_500() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"session_key": "dashboard:chat-1", "questions": _questions()}

    request.json = _json
    with patch.object(
        DashboardState, "request_question", side_effect=ValueError("collapse after redaction")
    ):
        resp = await api_ask_question(request)
    assert resp.status == 400
    assert "redaction" in json.loads(resp.text)["error"]


# ── Dismissing a stateless card retires its status ──


@pytest.mark.asyncio
async def test_pending_lists_a_stateless_card_so_a_reloaded_tab_can_re_render_it() -> None:
    """A card is a one-shot broadcast with no transcript row.

    Without this, a reload leaves the slot reporting needs_input with nothing on
    screen to answer and no way to dismiss it (the client does not know the
    card_id) — a stuck state only sending a message could clear.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.deliver_ws_owners = _AsyncNoop()  # type: ignore[method-assign]
    await st.post_question_card("chat-1", _questions())

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    resp = await api_ask_question_pending(request)
    assert resp.status == 200
    payload = json.loads(resp.text)
    assert payload["resolved"] == {}
    rows = payload["pending"]
    assert len(rows) == 1
    row = rows[0]
    # Identified by card_id, not ask_id: nothing is blocked on it, and the id is
    # what the dismiss route matches.
    assert row["card_id"] and "ask_id" not in row
    assert row["slot"] == "chat-1"
    assert row["questions"][0]["question"] == "Which approach?"


@pytest.mark.asyncio
async def test_pending_lists_blocking_and_stateless_together() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.deliver_ws_owners = _AsyncNoop()  # type: ignore[method-assign]
    task = asyncio.ensure_future(st.request_question("p1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "p1" in st._question_futures:
            break
        await asyncio.sleep(0)
    await st.post_question_card("chat-1", _questions("Which region?"))

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    payload = json.loads((await api_ask_question_pending(request)).text)
    rows = payload["pending"]
    # The blocking ask is listed once, from the wait registry — not duplicated by
    # the slot record it also writes.
    assert [r.get("ask_id") for r in rows].count("p1") == 1
    assert sum(1 for r in rows if r.get("card_id")) == 1

    st.resolve_question("p1", None)
    assert await task is None


@pytest.mark.asyncio
async def test_pending_skips_a_status_only_record() -> None:
    """A record with no stored questions is a status marker, not a card.

    Emitting it would hand the client an empty card it cannot render.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_pending
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-1")

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)
    assert json.loads((await api_ask_question_pending(request)).text) == {
        "pending": [],
        "resolved": {},
    }


class _AsyncNoop:
    """Awaitable stub for ``deliver_ws_owners`` that reports one client."""

    async def __call__(self, *args, **kwargs) -> int:
        return 1


@pytest.mark.asyncio
async def test_dismiss_retires_a_stateless_card_status() -> None:
    """A stateless card blocks nothing, so only the status has to be retired.

    Without this route the dismiss was client-side only and the slot went on
    reporting needs_input — the sidebar and sessions board claiming the agent was
    waiting on an answer the user had explicitly waved away.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-1")
    assert st._slots["chat-1"].to_dict()["needs_input"] is True

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"slot": "chat-1", "card_id": "card-1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 200
    assert st._slots["chat-1"].to_dict()["needs_input"] is False


@pytest.mark.asyncio
async def test_dismiss_refuses_a_stale_card_id() -> None:
    """A dismissal is a round-trip; a newer card must not inherit its clear.

    Dismiss card A, then card B lands before A's request does. Retiring by slot
    alone would clear B's status and leave B unanswered but unmarked.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-B")

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"slot": "chat-1", "card_id": "card-A"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 404
    assert st._slots["chat-1"].to_dict()["needs_input"] is True


@pytest.mark.asyncio
async def test_dismiss_requires_a_card_id() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-1")

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"slot": "chat-1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 400
    assert st._slots["chat-1"].to_dict()["needs_input"] is True


@pytest.mark.asyncio
async def test_dismiss_404s_when_nothing_is_pending() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {"slot": "chat-1", "card_id": "card-1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 404


@pytest.mark.asyncio
async def test_dismiss_cannot_clear_a_blocking_question() -> None:
    """A parked tool call is not dismissible here — that is the answer route's job.

    Clearing it would report the session as unblocked while the ask_question call
    is still waiting on its future.
    """
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    task = asyncio.ensure_future(st.request_question("d1", "chat-1", _questions(), timeout=30))
    for _ in range(50):
        if "d1" in st._question_futures:
            break
        await asyncio.sleep(0)

    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        # The blocking ask's own id: the refusal must come from the blocking
        # filter, not from an unmatched card_id.
        return {"slot": "chat-1", "card_id": "d1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 404
    assert st._slots["chat-1"].to_dict()["needs_input"] is True
    assert not task.done()

    st.resolve_question("d1", None)
    assert await task is None


@pytest.mark.asyncio
async def test_dismiss_requires_a_slot() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss

    st = _state()
    st._slots = {}
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request)

    async def _json() -> dict:
        return {}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 400


@pytest.mark.asyncio
async def test_app_token_cannot_dismiss() -> None:
    """Same gate as the sibling endpoints: this mutates the owner's own status."""
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-1")
    request = MagicMock()
    request.app = {"state": st}
    request.__contains__.return_value = True
    request.get = lambda k, d="": "evil-app" if k == "app" else d

    async def _json() -> dict:
        return {"slot": "chat-1", "card_id": "card-1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 403
    assert "app token" in json.loads(resp.text)["error"]
    # The status must survive a refused call.
    assert st._slots["chat-1"].to_dict()["needs_input"] is True


@pytest.mark.asyncio
async def test_non_owner_dashboard_token_cannot_dismiss() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_dismiss
    from kiro_crew.dashboard.state import _ChatSlot

    st = _state()
    st.owner_id = "U_OWNER"
    st._slots = {"chat-1": _ChatSlot("chat-1")}
    st.mark_question_pending("chat-1", blocking=False, card_id="card-1")
    request = MagicMock()
    request.app = {"state": st}
    _as_owner(request, user="U_SOMEONE_ELSE")

    async def _json() -> dict:
        return {"slot": "chat-1", "card_id": "card-1"}

    request.json = _json
    resp = await api_ask_question_dismiss(request)
    assert resp.status == 403
    assert st._slots["chat-1"].to_dict()["needs_input"] is True


# ── Machine-readable error codes ──


class TestErrorCodes:
    """Every refusal from this module carries a machine-readable ``code``.

    ``error-code-baseline.json`` listed
    ``dashboard/handlers/ask_question.py`` with ``missing_code: 16``. The module
    was already part-converted -- the dismiss handler shipped ``invalid_json``,
    ``invalid_body``, ``missing_slot``, ``missing_card_id`` and
    ``question_card_not_found`` -- so the wire contract and the spelling were
    already settled here; the remaining sixteen just had to follow them. That is
    why this uses ``invalid_body`` rather than the tree-wide ``body_not_object``:
    inside one module, one spelling.

    The prose is kept and keeps its meaning -- demoted to advisory, not removed
    -- so a client that only reads ``error`` is unaffected. Backend-only,
    because neither consumer renders that prose:
    ``hooks/websocket/composerCards.ts`` awaits ``api.pendingQuestions()``
    without reading a failure body, and
    ``resolveAskAfterSend.ts`` catches ``ApiError`` and branches on
    ``err.status === 404`` alone. ``POST /api/ask-question`` has no browser
    caller at all -- it is the MCP tool's leg, and that path decodes through
    ``mcp_core._http_error_body``, which already parses a top-level ``code``.

    **What the codes deliberately do NOT add.** The two ``403``s answer for
    different callers -- an app token on an agent-question endpoint, and a
    non-owner dashboard subject -- and already said so in prose, so distinct
    codes publish nothing that was hidden. Neither reveals whether any resource
    exists. The three ``404``s name three different things the CALLER asked for
    (its own slot, its own card, its own ask id); none is a fail-same standing in
    for a permission denial, and one of them already carried its own distinct
    code before this change.
    """

    # -- the per-file ratchet --

    @staticmethod
    def _findings():
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import test_error_code_contract as gate

        rel = "dashboard/handlers/ask_question.py"
        rows = gate._findings_in((gate._SRC / rel).read_text(encoding="utf-8"))
        return [gate._Finding(rel, *row) for row in rows]

    def test_no_refusal_in_this_module_is_prose_only(self) -> None:
        missing = sorted(f.lineno for f in self._findings() if f.bucket == "missing_code")
        assert missing == [], (
            "these src/kiro_crew/dashboard/handlers/ask_question.py lines refuse "
            f"with prose and no machine-readable code: {missing}"
        )

    #: Coded refusal sites the scanner reaches in ``ask_question.py``, by code. Each
    #: entry is exact, so a scan that stops reaching a site fails, and so does a new
    #: coded refusal that is not written here. One line per code rather than one
    #: total keeps two changes adding different codes mergeable
    #: (testing-conventions.md § Merge-safe ratchets and counts). A refusal whose
    #: body is built elsewhere (the owner denial, the app-token refusal) is not a
    #: site in this module.
    CODED_SITES: dict[str, int] = {
        "agent_ask_capacity": 1,
        "answer_too_long": 1,
        "answers_too_long": 1,
        "ask_id_conflict": 1,
        "crew_worker_asks_conductor": 1,
        "duplicate_question_key": 2,
        "invalid_answers": 1,
        "invalid_ask_id": 1,
        "invalid_body": 4,
        "invalid_field_type": 1,
        "invalid_json": 4,
        "invalid_questions": 2,
        "invalid_response_id": 1,
        "missing_card_id": 1,
        "missing_session_key": 1,
        "missing_slot": 1,
        "not_dashboard_session": 1,
        "question_card_not_found": 1,
        "question_key_too_long": 1,
        "question_not_found": 6,
        "session_unattested": 1,
        "slot_not_found": 2,
        "too_many_answers": 1,
    }

    def test_the_ratchet_can_actually_fail(self) -> None:
        """Self-check: a scan matching nothing would pass the assertion above vacuously."""
        from collections import Counter

        coded = [f for f in self._findings() if f.bucket == "compliant"]
        assert all(f.code_value for f in coded)
        found = Counter(f.code_value for f in coded)
        drift = [
            f'        "{code}": {found.get(code, 0)},  # was {self.CODED_SITES.get(code, 0)}'
            for code in sorted(set(found) | set(self.CODED_SITES))
            if found.get(code, 0) != self.CODED_SITES.get(code, 0)
        ]
        assert self.CODED_SITES and not drift, (
            "the scanner's coded sites in ask_question.py moved; write these "
            "CODED_SITES lines (a zero means delete the line):\n" + "\n".join(drift)
        )

    # -- POST /api/ask-question (the MCP tool's leg) --

    @staticmethod
    async def _ask(body, *, slots=None, owner=True, app_token=False, raises=False):
        from kiro_crew.dashboard.handlers.ask_question import api_ask_question

        st = _state()
        st._slots = {"chat-1": _ChatSlot("chat-1")} if slots is None else slots
        request = MagicMock()
        request.app = {"state": st}
        if app_token:
            claims = {"app": "some-app", "user": "some-app"}
            request.__contains__.side_effect = lambda k: k in claims
            request.__getitem__.side_effect = lambda k: claims[k]
            request.get = lambda k, d="": claims.get(k, d)
        elif owner:
            _as_owner(request)
        else:
            _as_owner(request, user="somebody-else")

        async def _json() -> dict:
            if raises:
                raise ValueError("not json")
            return body

        request.json = _json
        resp = await api_ask_question(request)
        return resp.status, json.loads(resp.body)

    @pytest.mark.asyncio
    async def test_an_app_token_is_refused_with_its_own_code(self) -> None:
        status, body = await self._ask({}, app_token=True)
        assert status == 403
        assert body["code"] == "app_token_forbidden"
        assert body["error"]

    @pytest.mark.asyncio
    async def test_a_body_that_is_not_json(self) -> None:
        status, body = await self._ask(None, raises=True)
        assert status == 400
        assert body["code"] == "invalid_json"

    @pytest.mark.asyncio
    async def test_a_body_that_is_not_an_object(self) -> None:
        status, body = await self._ask(["session_key"])
        assert status == 400
        assert body["code"] == "invalid_body"

    @pytest.mark.asyncio
    async def test_a_body_with_no_session_key(self) -> None:
        status, body = await self._ask({"questions": _questions()})
        assert status == 400
        assert body["code"] == "missing_session_key"

    @pytest.mark.asyncio
    async def test_an_unknown_slot(self) -> None:
        status, body = await self._ask(
            {"session_key": "dashboard:chat-9", "questions": _questions()}, slots={}
        )
        assert status == 404
        assert body["code"] == "slot_not_found"

    @pytest.mark.asyncio
    async def test_an_invalid_question_payload(self) -> None:
        status, body = await self._ask({"session_key": "dashboard:chat-1", "questions": []})
        assert status == 400
        assert body["code"] == "invalid_questions"

    @pytest.mark.asyncio
    async def test_a_non_integer_timeout_is_a_different_code(self) -> None:
        """The distinction a caller could not make without matching English: a
        malformed ``questions`` payload and a malformed ``timeout_secs`` are
        different client bugs, and both were bare ``400``s."""
        status, body = await self._ask(
            {
                "session_key": "dashboard:chat-1",
                "questions": _questions(),
                "timeout_secs": "soon",
            }
        )
        assert status == 400
        assert body["code"] == "invalid_field_type"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["1e999", "-1e999"])
    async def test_an_infinite_timeout_gets_the_same_code(self, raw) -> None:
        """JSON reads ``1e999`` as an infinite float, which ``int`` cannot convert."""
        body = json.loads('{"session_key": "dashboard:chat-1", "timeout_secs": %s}' % raw)
        body["questions"] = _questions()
        status, payload = await self._ask(body)
        assert status == 400
        assert payload == {"error": "timeout_secs must be an integer", "code": "invalid_field_type"}

    # -- POST /api/ask-question/{ask_id}/answer --

    @staticmethod
    async def _answer(
        body,
        *,
        ask_id="ask-1",
        resolves=False,
        raises=False,
        resolution_reason=None,
    ):
        from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
        from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator

        st = _state()
        if resolution_reason:
            QuestionCoordinator._record_resolution(st, ask_id, resolution_reason)
        st.resolve_question = MagicMock(return_value=resolves)
        request = MagicMock()
        request.app = {"state": st}
        request.match_info = {"ask_id": ask_id}
        _as_owner(request)

        async def _json() -> dict:
            if raises:
                raise ValueError("not json")
            return body

        request.json = _json
        resp = await api_ask_question_answer(request)
        return resp.status, json.loads(resp.body)

    @pytest.mark.asyncio
    async def test_answer_with_an_empty_answers_object(self) -> None:
        status, body = await self._answer({"answers": {}})
        assert status == 400
        assert body["code"] == "invalid_answers"

    @pytest.mark.asyncio
    async def test_answer_with_too_many_answers(self) -> None:
        from kiro_crew.validation import _ASK_MAX_QUESTIONS

        status, body = await self._answer(
            {"answers": {f"q{i}": "a" for i in range(_ASK_MAX_QUESTIONS + 1)}}
        )
        assert status == 400
        assert body["code"] == "too_many_answers"

    @pytest.mark.asyncio
    async def test_answer_with_an_over_long_question_key(self) -> None:
        from kiro_crew.validation import _ASK_MAX_QUESTION_LEN

        status, body = await self._answer({"answers": {"q" * (_ASK_MAX_QUESTION_LEN + 1): "a"}})
        assert status == 400
        assert body["code"] == "question_key_too_long"

    @pytest.mark.asyncio
    async def test_answer_with_an_over_long_answer(self) -> None:
        """Refused, never truncated: a silently sliced answer resolves the wait
        and clears the card, so the agent proceeds on input the user cannot see
        was cut. The code makes that refusal dispatchable."""
        from kiro_crew.validation import _ASK_MAX_ANSWER_LEN

        status, body = await self._answer({"answers": {"q": "a" * (_ASK_MAX_ANSWER_LEN + 1)}})
        assert status == 400
        assert body["code"] == "answer_too_long"

    @staticmethod
    def _max_keys() -> list[str]:
        from kiro_crew.validation import _ASK_MAX_QUESTION_LEN, _ASK_MAX_QUESTIONS

        return [str(i).ljust(_ASK_MAX_QUESTION_LEN, "q") for i in range(_ASK_MAX_QUESTIONS)]

    @pytest.mark.asyncio
    async def test_max_size_questions_with_max_length_answers_are_accepted(self) -> None:
        """Every input within the advertised per-field limits fits the tool row's cap."""
        from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
        from kiro_crew.validation import _ASK_MAX_ANSWER_LEN, format_ask_answers

        answers = {k: "a" * _ASK_MAX_ANSWER_LEN for k in self._max_keys()}
        assert len(format_ask_answers(answers.items())) <= MAX_TOOL_RESULT_CHARS
        status, body = await self._answer({"answers": answers}, resolves=True)
        assert (status, body) == (200, {"ok": True})

    @pytest.mark.asyncio
    async def test_the_aggregate_guard_still_refuses_an_oversized_body(self) -> None:
        """Within every per-field bound, yet JSON quoting doubles each answer past the cap."""
        from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
        from kiro_crew.validation import _ASK_MAX_ANSWER_LEN, format_ask_answers

        answers = {k: '"' * _ASK_MAX_ANSWER_LEN for k in self._max_keys()}
        assert len(format_ask_answers(answers.items())) > MAX_TOOL_RESULT_CHARS
        status, body = await self._answer({"answers": answers})
        assert status == 400
        assert body["code"] == "answers_too_long"

    @pytest.mark.asyncio
    async def test_answers_that_redaction_would_push_past_the_cap(self) -> None:
        """Under the cap as typed, over it once each token becomes a longer placeholder."""
        from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
        from kiro_crew.validation import _ASK_MAX_ANSWER_LEN, format_ask_answers

        # A 15-character Slack token: shorter than the placeholder that replaces it.
        short_token = "xoxb-" + synth(10, ALNUM, seed=121)
        answer = (f"{short_token} " * 100)[:_ASK_MAX_ANSWER_LEN]
        answers = {k: answer for k in self._max_keys()}
        # As typed (before the scrub format_ask_answers applies) the set fits the cap.
        as_typed = "\n".join(
            ["User has answered your questions:"]
            + [
                f"{json.dumps(q, ensure_ascii=False)} -> {json.dumps(a, ensure_ascii=False)}"
                for q, a in answers.items()
            ]
        )
        assert len(as_typed) < MAX_TOOL_RESULT_CHARS
        assert len(format_ask_answers(answers.items())) > MAX_TOOL_RESULT_CHARS
        status, body = await self._answer({"answers": answers})
        assert status == 400
        assert body["code"] == "answers_too_long"

    def test_the_measured_text_is_the_tool_result(self) -> None:
        """The length check measures exactly what the MCP tool returns."""
        from kiro_crew.mcp_tools.control import _format_ask_outcome
        from kiro_crew.validation import format_ask_answers

        answers = {'Say "hi"?': "yes\nno", "Pick one": "B"}
        reply = {
            "status": "answered",
            "questions": [{"question": q} for q in answers],
            "answers": answers,
        }
        assert format_ask_answers(answers.items()) == _format_ask_outcome(reply)

    def test_the_answer_bound_is_derived_from_the_tool_row_cap(self) -> None:
        """The per-answer limit leaves room for the header and max-length keys."""
        from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
        from kiro_crew.validation import (
            _ASK_ANSWERS_HEADER,
            _ASK_MAX_ANSWER_LEN,
            _ASK_MAX_QUESTION_LEN,
            _ASK_MAX_QUESTIONS,
        )

        per_line = len('\n"" -> ""') + _ASK_MAX_QUESTION_LEN + _ASK_MAX_ANSWER_LEN
        worst = len(_ASK_ANSWERS_HEADER) + _ASK_MAX_QUESTIONS * per_line
        assert worst <= MAX_TOOL_RESULT_CHARS
        assert worst + _ASK_MAX_QUESTIONS > MAX_TOOL_RESULT_CHARS, "the bound is not tight"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reason", ["answered", "expired"])
    async def test_answering_a_question_that_recently_ended_reports_why(self, reason: str) -> None:
        status, body = await self._answer(
            {"dismissed": True},
            resolves=False,
            resolution_reason=reason,
        )
        assert status == 404
        assert body["code"] == "question_not_found"
        assert body["reason"] == reason

    @pytest.mark.asyncio
    async def test_answering_an_unknown_question_omits_a_reason(self) -> None:
        status, body = await self._answer({"dismissed": True}, resolves=False)
        assert status == 404
        assert body["code"] == "question_not_found"
        assert "reason" not in body

    # -- the behavioural ratchet --

    @pytest.mark.asyncio
    async def test_every_refusal_carries_both_a_code_and_its_prose(self) -> None:
        """No refusal path may regress to prose-only, and none may drop the
        advisory text an existing client still reads."""
        from kiro_crew.validation import _ASK_MAX_ANSWER_LEN, _ASK_MAX_QUESTIONS

        seen = []
        seen.append(await self._ask({}, app_token=True))
        seen.append(await self._ask(None, raises=True))
        seen.append(await self._ask(["session_key"]))
        seen.append(await self._ask({"questions": _questions()}))
        seen.append(
            await self._ask(
                {"session_key": "dashboard:chat-9", "questions": _questions()}, slots={}
            )
        )
        seen.append(await self._ask({"session_key": "dashboard:chat-1", "questions": []}))
        seen.append(await self._answer(None, raises=True))
        seen.append(await self._answer(["answers"]))
        seen.append(await self._answer({"answers": {}}))
        seen.append(
            await self._answer({"answers": {f"q{i}": "a" for i in range(_ASK_MAX_QUESTIONS + 1)}})
        )
        seen.append(await self._answer({"answers": {"q": "a" * (_ASK_MAX_ANSWER_LEN + 1)}}))
        seen.append(await self._answer({"dismissed": True}))

        for status, body in seen:
            assert status >= 400, (status, body)
            assert isinstance(body.get("code"), str) and body["code"], body
            assert isinstance(body.get("error"), str) and body["error"], body
