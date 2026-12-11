"""The ask ``js``, ``cdp``, ``http_get`` and ``upload`` wait on before they run.

The default spec grants the whole ``@kirocrew-core`` server in ``allowedTools``, so
the host never raises a permission request for a ``browser`` call and no approval
surface sees it. This check runs in the op route instead
(:func:`kiro_crew.dashboard.handlers.browser_ops.run_browser_op`), which every call
reaches:

* any of the four on a person's dashboard slot that trusts all tools, or that a
  live YOLO reaches, runs with no ask (:func:`trusts_all_tools`); the own-tab
  fences still hold ``js`` and ``cdp`` to the caller's tabs, the navigate gate
  still holds ``http_get``, and an ``upload`` still sends nothing the strict
  sandbox hides from the agent (that file is asked about, ``needs_card``);
* an ``upload``, or a ``js`` with no ``target_id``, on a host the caller's slot
  holds a live "act" site grant for runs with no ask (:func:`site_grant_host`):
  the op route reads the tab's real address once it is bound and refuses
  ``trust_scope_changed`` off that host, and an upload refuses files under the
  strict sandbox's hidden folders. A "read" grant, an app's slot and a Dashboard
  card's turn never cover either;
* any other call opens a step ask on the chat's own live browser view
  (:mod:`browser_step_ask`): the whole call, and three buttons, Allow once,
  Trust the site, Deny. It answers ``needs_approval`` with the step's id; the
  ``browser`` tool parks on it and posts the call again with ``approval: <id>``
  once it is answered. Trust is offered where :func:`site_grant_host` would cover
  the step (an ``upload`` or a current-tab ``js``) and the approval card's Trust
  menu would offer a grant: a person's slot, outside a Dashboard card's turn,
  with no operator ``confirm_tools`` pattern naming the tool, never for a file
  the sandbox hides. It runs the call like Allow and, once the step ran past the
  tab's re-check, stores the same "act" grant;
* a call that carries ``approval`` runs only when that step belongs to the same
  session, was opened for this exact call (op and arguments, by digest), and was
  answered Allow or Trust; it is then spent, so one answer runs one call;
* where nobody can answer (no dashboard slot, a Crew Mode worker, no live view),
  the call is refused;
* the step shows the whole call (the script and the tab it runs in, the
  DevTools method and its params, the address with its query and headers, or the
  files), so a call too long to show is refused rather than cut.

The step lives on the chat's live session, which drops it when the browsing turn
ends; no other store holds an approval.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.browser_harness import ops as harness_ops

logger = logging.getLogger(__name__)

#: The ops that ask on every call, and what each can do, for the card.
OPS: dict[str, str] = {
    "js": "runs a script that can read and change anything the page shows",
    "cdp": "can read every site's cookies and control every tab",
    "http_get": "fetches a URL directly, outside the browser",
    "upload": "sends files from this computer to the page",
}
#: The longest call the card shows. The card shows the whole call, so a longer one
#: is refused rather than cut: the person must see everything an Allow runs.
SHOWN_MAX = 500

NOBODY_TEXT = (
    "js, cdp, http_get and upload ask the user on the chat's browser view (not when they "
    "trust all tools or YOLO is on, nor on a site they trusted), and this session has no "
    "dashboard chat, or no dashboard window is open to show the ask, so the step was not run"
)
DENIED_TEXT = "the user denied this step on the browser view, so it was not run"
#: ``needs_person`` when the operator turned the live browser view off.
VIEW_OFF_TEXT = (
    "js, cdp, http_get and upload ask the user on the chat's live browser view, and the "
    "view is turned off (browser.live.enabled), so the step was not run; tell the user"
)


def _digest(op: str, args: dict[str, Any]) -> bytes:
    from kiro_crew.browser_host_trust import _call_digest

    return _call_digest(op, args)


def _shown(op: str, args: dict[str, Any]) -> str:
    """The whole call as the person reads it on the card: everything an Allow runs."""
    if op == "cdp":
        params = json.dumps(args.get("params") or {}, ensure_ascii=False, default=str)
        return f"cdp {args.get('method') or ''} {params}"
    if op == "http_get":
        shown = f"http_get {args.get('url') or ''}"
        headers = args.get("headers")
        if headers is not None:
            shown += "\n" + (
                "\n".join(f"{k}: {v}" for k, v in headers.items())
                if isinstance(headers, dict)
                else json.dumps(headers, default=str)
            )
        return shown
    if op == "upload":
        paths = args.get("path")
        listed = paths if isinstance(paths, list) else [paths]
        how = {"chooser": " (clicks it, then fills its file picker)", "drop": " (drops on it)"}
        target = args.get("ref")
        if target is None:
            x, y = harness_ops._number(args.get("x")), harness_ops._number(args.get("y"))
            target = (
                f"the point ({x:g}, {y:g}) on the page" if x is not None and y is not None else "?"
            )
        head = f"upload into {target}{how.get(str(args.get('via')), '')}"
        return head + ":\n" + "\n".join(str(p) + _entry_kind(p) for p in listed)
    target = args.get("target_id")
    where = f" (in tab or frame {target})" if target is not None else ""
    return f"js{where} {args.get('expression') or ''}"


def _entry_kind(entry: Any) -> str:
    """What an ``upload`` entry stands for when it is more than one file, for the card.

    A folder or a pattern is one line that can send up to 100 files; the card says
    so, so an Allow is not given for files the person did not know were in it.
    """
    import glob
    import os

    from kiro_crew import hooks

    if not isinstance(entry, str) or not entry:
        return ""
    path = os.path.expanduser(entry) if entry.startswith("~") else entry
    if not os.path.isabs(path):
        return ""
    # The shared screen first, and only its answer is probed: on Windows a probe of
    # a UNC path opens a connection.
    checked = hooks.validate_file_path(path)
    if checked is None:
        return ""
    if not os.path.lexists(checked):
        return " (pattern: every matching file)" if glob.has_magic(checked) else ""
    return (
        " (folder: every file inside except hidden files and links)"
        if os.path.isdir(checked)
        else ""
    )


#: The SEL operation a site grant picked on the browser view is recorded under.
TRUST_SITE_OPERATION = "browser_card:trust_site"


def _operator_confirms_browser(state: Any) -> bool:
    """Whether an operator ``hooks.confirm_tools`` pattern names the ``browser`` tool.

    The Trust menu's own eligibility check (``browser_host_trust._eligible``) asks the
    same question of the call's permission event; the op route has no event, so it
    asks it of the tool's identity. Fails closed, as that check does.
    """
    from types import SimpleNamespace

    from kiro_crew import browser_host_trust as trust

    try:
        from kiro_crew.dashboard.chat_runner import _operator_confirms_call

        event = SimpleNamespace(
            title=f"@{trust.BROWSER_SERVER}/{trust.BROWSER_TOOL}",
            tool_name=trust.BROWSER_TOOL,
            mcp_server_name=trust.BROWSER_SERVER,
            is_shell=False,
            shell_command=None,
        )
        return bool(_operator_confirms_call(state, event))
    except Exception:  # noqa: BLE001 - an unreadable answer offers no grant
        logger.warning("browser card: the operator confirm check failed", exc_info=True)
        return True


def _tab_host(session_key: str) -> str:
    """The site of the page the live hub last saw *session_key*'s browser on, or ``""``."""
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.live_hub import get_live_hub

    sess = get_live_hub().get(trust.browser_session_key(session_key))
    return trust.page_host(getattr(sess, "url", "") if sess is not None else "")


def _grant_may_cover(op: str, args: dict[str, Any]) -> bool:
    """Whether a person's "act" site grant covers this step: an ``upload``, or a
    ``js`` in the current tab (``op_classes.host_trust_class``)."""
    from kiro_crew.browser_harness.op_classes import CLASS_ACT, host_trust_class

    return op in ("upload", "js") and host_trust_class(op, args) == CLASS_ACT


def _offer(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    host: str,
    request: Any = None,
    hidden: bool = False,
) -> tuple[str, str]:
    """``(site the step may offer to trust, why not)``: one of the two is ``""``.

    Only where :func:`site_grant_host` would cover the step and the approval card's
    Trust menu would offer the same grant: on a person's own dashboard slot, never
    in a Dashboard card's turn (:func:`_card_turn`), never when an operator
    ``confirm_tools`` pattern names the tool (:func:`_operator_confirms_browser`),
    never for a file the sandbox hides. The reason word is what the view says in
    Trust's place (``cdp``: it can reach other sites and tabs).
    """
    from kiro_crew.browser_harness import step_approval as sa

    if hidden:
        return "", sa.NO_TRUST_HIDDEN
    if op == "cdp":
        return "", sa.NO_TRUST_CDP
    if not _grant_may_cover(op, args):
        return "", ""
    slot = _person_slot(state, session_key)
    if slot is None or not host:
        return "", ""
    try:
        in_card_turn = _card_turn(session_key, slot, request)
    except Exception:  # noqa: BLE001 - an unreadable turn mark offers no grant
        in_card_turn = True
    if in_card_turn:
        return "", sa.NO_TRUST_CARD_TURN
    if _operator_confirms_browser(state):
        return "", sa.NO_TRUST_OPERATOR
    return host, ""


def grant_site(state: Any, session_key: str, host: str) -> bool:
    """Store the Trust menu's "act" site grant for *host* on the caller's slot.

    The same pattern and store the Trust menu writes
    (``slot_approval``'s ``trust_command``): ``browser_host_trust.grant_pattern`` of
    the host's act key, for the chat's session, with no lifetime.
    """
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.op_classes import CLASS_ACT
    from kiro_crew.trust_patterns import record_trust_grant

    slot = _person_slot(state, session_key)
    patterns = getattr(slot, "_trusted_patterns", None)
    timed = getattr(slot, "_trusted_pattern_deadlines", None)
    if not host or not isinstance(patterns, set) or not isinstance(timed, dict):
        return False
    granted = (trust.grant_pattern(trust.trust_key(host, CLASS_ACT)),)
    record_trust_grant(patterns, timed, granted, None)
    # A session-wide permission, audited on its own as the Trust menu's is, and
    # shown to the slot's clients now rather than at some unrelated update.
    try:
        from kiro_crew.dashboard import handlers

        handlers.sel().log_api_access(
            caller=session_key,
            operation=TRUST_SITE_OPERATION,
            outcome="granted",
            source="browser",
            resources=host,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.warning("browser card: a site grant was not audited", exc_info=True)
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        push()
    return True


async def open_card(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    read_allowed: Callable[[str], bool] = lambda _path: True,
    hidden: bool = False,
    request: Any = None,
) -> dict[str, Any]:
    """Put this call's step on the chat's live view: ``needs_approval`` or a refusal.

    *hidden* marks an upload the op turned back (``needs_card``) because a file is
    in a folder the sandbox hides.

    An upload's entries are expanded first, as the op would (*read_allowed* is the
    caller's governance read check), and the step lists what goes; an Allow sends
    that list.
    """
    from kiro_crew.dashboard.handlers import browser_step_ask

    # Off the loop: an upload's entries are probed on disk (a folder, a pattern).
    shown = await asyncio.to_thread(_shown, op, args)
    # The cap is on the call as written; the summary below has its own bound.
    if len(shown) > SHOWN_MAX:
        return harness_ops.refusal(
            "too_long_for_card",
            f"the ask shows the whole {op} call so the user sees all of it, and this one "
            f"is over {SHOWN_MAX} characters; make it shorter or split it into steps",
        )
    groups: tuple[list[Any], int] | None = None
    if op == "upload":
        from kiro_crew.browser_harness import upload

        preview = await asyncio.to_thread(upload.card_preview, args, read_allowed)
        if isinstance(preview, dict):
            return preview
        groups = preview
        shown += "\n" + await asyncio.to_thread(upload.card_summary, preview[0])
        # A listed file in a folder the strict sandbox hides is the person's to see
        # on this step alone: no Trust offer, so no other step's grant answers it.
        hidden = hidden or await asyncio.to_thread(
            lambda: any(upload._strict_hidden(src) for g in preview[0] for src, _rel in g.files)
        )
    from kiro_crew.dashboard.handlers.ask_question import (
        _crew_worker_refusal,
        _slot_key_from_session,
    )

    slots = getattr(state, "_slots", None)
    slot_key = _slot_key_from_session(session_key) if session_key.startswith("dashboard:") else ""
    if not slot_key or not isinstance(slots, dict) or slot_key not in slots:
        return harness_ops.refusal("needs_person", NOBODY_TEXT)
    if _crew_worker_refusal(state, slot_key, session_key) is not None:
        return harness_ops.refusal(
            "needs_person",
            "js, cdp, http_get and upload ask the user on the chat's browser view, and a "
            "Crew Mode worker does not put asks in front of the user: report a question to "
            "your conductor instead",
        )
    trust_host, no_trust = _offer(
        state, session_key, op, args, _tab_host(session_key), request, hidden
    )
    step_id = await browser_step_ask.open_step(
        state,
        session_key,
        slot_key,
        op,
        _digest(op, args),
        shown,
        trust_host=trust_host,
        no_trust=no_trust,
        groups=groups,
        hidden=hidden,
    )
    if not step_id:
        from kiro_crew.browser_harness.live_hub import get_live_hub

        off = not get_live_hub().config.enabled
        return harness_ops.refusal("needs_person", VIEW_OFF_TEXT if off else NOBODY_TEXT)
    return {"ok": False, "code": "needs_approval", "ask_id": step_id}


def take_approval(
    session_key: str, op: str, args: dict[str, Any], approval: str
) -> tuple[dict[str, Any] | None, Any]:
    """``(None, step)`` when *approval* is an Allow or Trust for this very call, else
    ``(refusal, None)``. The step is spent either way, so a second post runs nothing.

    The step's ``trust_host`` is the site to grant once the call ran past its
    re-check (Trust only), and its ``groups`` the files an upload's Allow sends.
    """
    from kiro_crew.browser_harness import step_approval as sa
    from kiro_crew.dashboard.handlers import browser_step_ask

    step = browser_step_ask.find(session_key, approval)
    if step is None or step.caller != session_key or step.digest != _digest(op, args):
        return harness_ops.refusal("approval_mismatch", "that ask was not for this step"), None
    taken = browser_step_ask.take(session_key, op, step.digest, approval)
    if taken is None:
        return harness_ops.refusal("not_allowed", DENIED_TEXT), None
    if taken.outcome != sa.TRUSTED:
        taken.trust_host = ""
    return None, taken


def _person_slot(state: Any, session_key: str) -> Any:
    """The caller's own dashboard slot, or ``None`` (no slot, or an app's slot)."""
    from kiro_crew.dashboard.handlers.ask_question import _slot_key_from_session

    if not session_key.startswith("dashboard:"):
        return None
    slots = getattr(state, "_slots", None)
    slot = slots.get(_slot_key_from_session(session_key)) if isinstance(slots, dict) else None
    return None if slot is None or getattr(slot, "_app", None) else slot


def _card_turn(session_key: str, slot: Any, request: Any) -> bool:
    """Whether a Dashboard card's turn runs on this chat, or did when *request* arrived.

    Its words are a page's: the permission path gives such a turn no auto-approval
    (``tool_approval``'s ``_card_turn``), so neither does a ``js`` card here. The
    arrival mark holds once the turn is stopped while this request still waits.
    """
    from kiro_crew.dashboard import card_send
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return card_send.card_turn_seen(request, session_key) or card_send.card_turn_seen(
        request, effective_session_key(slot)
    )


def trusts_all_tools(state: Any, session_key: str, op: str, request: Any = None) -> bool:
    """Whether this call runs with no card: its slot trusts all tools, or YOLO reaches it.

    Read through the same two checks the permission path decides by
    (``tool_approval._slot_is_trusted``, ``is_yolo_active`` with ``yolo_reaches``), so
    the card lifts exactly where the chat's other tool calls run unasked. Only a
    person's dashboard slot, and never in a Dashboard card's turn: an app's slot and a
    card's turn keep the card.
    """
    if op not in OPS:
        return False
    slot = _person_slot(state, session_key)
    if slot is None:
        return False
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted

    yolo = getattr(state, "is_yolo_active", None)
    reaches = getattr(state, "yolo_reaches", None)
    trusted = _slot_is_trusted(slot) or bool(
        callable(yolo) and yolo() and callable(reaches) and reaches(slot)
    )
    return trusted and not _card_turn(session_key, slot, request)


def site_grant_host(
    state: Any, session_key: str, op: str, args: dict[str, Any], request: Any = None
) -> str:
    """The host whose live "act" site grant covers this ``upload`` or ``js``, or ``""``.

    The host is the page the live hub last saw the chat on. The op route passes it
    down, and re-reads the bound tab's real address before the op runs
    (``browser_host_trust.recheck``), so a page that moved in between gets nothing. A
    ``js`` that names a ``target_id`` is not covered: that tab or frame may be on
    another site, and a call that :func:`trusts_all_tools` covers takes no host,
    so the host check never narrows a session-wide trust. An app's slot never gets
    one, nor a Dashboard card's turn. An upload the op then finds reaching a folder
    the strict sandbox hides answers ``needs_card``, and the route asks after all.
    """
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.op_classes import CLASS_ACT

    if not _grant_may_cover(op, args):
        return ""
    if trusts_all_tools(state, session_key, op, request):
        return ""
    slot = _person_slot(state, session_key)
    host = _tab_host(session_key)
    if slot is None or not host:
        return ""
    if not trust.site_grant_covers(trust.trust_key(host, CLASS_ACT), slot):
        return ""
    return "" if _card_turn(session_key, slot, request) else host


@dataclass
class Decision:
    """What the op route does with one call, from :func:`decide`."""

    #: The route's answer when the call does not run now (an ask to wait on, a refusal).
    answer: dict[str, Any] | None = None
    #: The site the route re-reads the bound tab against before the op runs.
    recheck_host: str = ""
    #: The site to grant once the op ran past its checks (a Trust answer).
    grant_after: str = ""
    #: The files an upload's Allow sends.
    groups: Any = None


async def decide(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    approval: str,
    read_allowed: Callable[[str], bool] = lambda _path: True,
    request: Any = None,
) -> Decision:
    """Whether *op* runs now, and under which checks; else the ask or refusal to answer.

    *request* is the op route's request, whose arrival-time card mark
    (``card_send.card_turn_seen``) keeps a card's turn asking.
    """
    decided = Decision()
    if op not in OPS:
        return decided
    if approval:
        refusal, step = take_approval(session_key, op, args, approval)
        if refusal is not None:
            decided.answer = refusal
            return decided
        if op == "upload":
            if not isinstance(step.groups, tuple):
                decided.answer = harness_ops.refusal(
                    "approval_mismatch", "that ask listed no files"
                )
                return decided
            decided.groups = step.groups
        if step.trust_host:
            decided.grant_after = decided.recheck_host = step.trust_host
        return decided
    if trusts_all_tools(state, session_key, op, request):
        return decided
    host = site_grant_host(state, session_key, op, args, request)
    if host:
        decided.recheck_host = host
        return decided
    decided.answer = await open_card(state, session_key, op, args, read_allowed, request=request)
    return decided


__all__ = [
    "DENIED_TEXT",
    "Decision",
    "NOBODY_TEXT",
    "OPS",
    "decide",
    "grant_site",
    "open_card",
    "site_grant_host",
    "take_approval",
    "trusts_all_tools",
]
