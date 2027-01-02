"""The in-band card ``js``, ``cdp``, ``http_get`` and ``upload`` wait on.

The owner's ruling ("改成这三个每次都弹卡": these three ask on a card every time)
must hold whatever the agent's spec auto-approves, and ``upload``, which hands a
page files from this computer, asks the same way, except on a site the person
trusted for reading, clicking, typing and uploading: that "act" grant covers
``upload`` on its host (:func:`site_grant_host`). A later ruling ("YOLO和trust情况下
browser 用JS不需要approval") lifts the card from ``js`` when that "act" grant covers
the current tab's host, and the latest ("remove any approval when session is in trust
or yolo for browser use") lifts it from all four in every kind of session Trust or a
live YOLO answers for (:func:`trusts_all_tools`). The default spec grants the
whole ``@kirocrew-core`` server in ``allowedTools``, so the host never raises a
permission request for a ``browser`` call and no approval surface sees it. This
check runs in the op route instead (:func:`kiro_crew.dashboard.handlers.browser_ops.run_browser_op`),
which every call reaches:

* an ``upload``, or a ``js`` with no ``target_id``, on a host the caller's slot
  holds a live "act" site grant for runs without a card (:func:`site_grant_host`):
  the op route reads the tab's real address once it is bound and refuses
  ``trust_scope_changed`` off that host, and an upload refuses files under the
  strict sandbox's hidden folders. A "read" grant and an app's slot never cover
  either;
* any of the four runs without a card where Trust or a live YOLO answers for the
  caller's session: a person's dashboard slot, a sub-agent run or a workflow's step
  under the chat or job that started it, a cron run (:func:`trusts_all_tools`); the own-tab fences
  still hold ``js`` and ``cdp`` to the caller's tabs, the navigate gate still holds
  ``http_get``, and an ``upload`` still sends nothing the strict sandbox hides from
  the agent (that file goes on the card, ``needs_card``);
* a call with no answered card opens one on the caller's own dashboard slot, a
  blocking agent ask (``/api/agent-ask/*``) with two choices, Allow and Deny, and no
  free-text box (:data:`CHOICES_ONLY`), and
  answers ``needs_approval`` with its ``ask_id``; the ``browser`` tool parks on
  that ask and posts the call again with ``approval: <ask_id>`` once it is answered.
  The same call posted again from the same session while its card is still open and
  unanswered gets that card's ``ask_id`` back instead of a second card (a retry after
  a lost reply), concurrent posts included, unless under a minute of that card's
  window is left: the post then gets a fresh card, and the old one ends as expired
  once the fresh one is up;
  An ``upload``, or a ``js`` in the current tab, on a person's slot also offers the
  Trust menu's site grant for the page's host (:func:`trust_label`) where the Trust menu would (:func:`_trust_host`):
  it runs the call like Allow and, once the step got past the tab's re-check, stores
  the same "act" grant, so a chat that never shows a per-step approval card (where
  the Trust menu lives) can still trust a site;
* a call that carries ``approval`` runs only when that ask belongs to the same
  session, was opened for this exact call (op and arguments, by digest), and was
  answered Allow; the ask is then spent, so one answer runs one call. A step in the
  current tab then runs only while that tab is still on the site it was on when the
  card opened (:func:`allowed_page_host`), else ``trust_scope_changed``;
* where nobody can answer (no dashboard slot, no open window, a Crew Mode worker),
  the call is refused; an open Task Runner result chat (``task-review-<token>`` on
  its ``taskrunner:<task>:chat:<token>`` key) and an open workflow result tab
  (``workflow-<run>`` on its closed chat's ``dashboard:<chat>`` key) are named
  apart from the key folded by ``dashboard_slot_key``, so this lookup finds no
  slot for either and both are refused on purpose: whether a result tab may
  raise this approval card is the owner's decision. The refusal of a sub-agent run
  (a ``subagent:`` key) names the two modes that would run the step there and says
  to report it to whoever started the run (:data:`RUN_TEXT`);
* the card shows the whole call (the script and the tab it runs in, the DevTools
  method and its params, the address with its query and headers, or the files), redacted as every question card is,
  so a call too long to show is refused rather than cut.

Every ``js``, ``cdp``, ``http_get`` and ``upload`` reaches this route, whatever surface or
approval let the tool call through, so no approval surface needs a rule of its own.

The ask lives in the dashboard's own agent-ask record, which drops it after its
window; no other store holds an approval.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness.daemon_line import expression_fits
from kiro_crew.browser_harness.op_classes import CARD_OPS

if TYPE_CHECKING:
    from kiro_crew.dashboard.answering_mode import Answer

logger = logging.getLogger(__name__)

#: The ops that ask on every call, and what each can do, for the card.
OPS: dict[str, str] = CARD_OPS
#: The two choices on the card; only :data:`ALLOW` runs the call.
ALLOW = "Allow"
DENY = "Deny"
#: The ask record's field naming the call it was opened for.
_CALL_FIELD = "browser_call"
#: The ask record's field holding the card as opened, so only that card is reused.
_CARD_FIELD = "browser_card"
#: The ask record's field holding the files an upload card listed.
_UPLOAD_FIELD = "browser_upload_groups"
#: The ask record's field holding the site an ``upload`` card offers to trust.
_TRUST_FIELD = "browser_trust_host"
#: The ask record's field holding the site the tab was on when the card was opened.
_PAGE_FIELD = "browser_page_host"
#: Set on a card that a fresh one of the same call takes the place of.
_REPLACED_FIELD = "browser_card_replaced"
#: The ``cdp`` methods that answer for the browser and read no tab.
_WHOLE_BROWSER_METHODS = ("Target.getTargets", "Browser.getVersion")
#: The ops whose card may offer the "act" site grant: the two that grant lifts
#: (:func:`site_grant_host`). ``cdp`` and ``http_get`` are never lifted by one.
_GRANT_OPS = ("upload", "js")
#: The longest call the card shows, which scrolls it: as long as a ``js`` script may be
#: (``raw_ops.EXPRESSION_MAX``) and its first words. The card shows the whole call, so a
#: longer one is refused rather than cut: the person must see everything an Allow runs.
SHOWN_MAX = harness_ops.TEXT_CAP + 200

NOBODY_TEXT = (
    "js, cdp, http_get and upload ask the user on a card (not when they trust all tools "
    "or YOLO is on, and js and upload not on a site they trusted for reading, clicking, "
    "typing and uploading), and this session has no dashboard window that can show one, "
    "so the step was not run"
)
#: ``needs_person`` for a sub-agent run (a ``subagent:`` key), which has nobody to show a
#: card to: neither mode answers for it, or its upload names a file the sandbox hides.
RUN_TEXT = (
    "a sub-agent run has nobody to show a card to, so it runs js, cdp, http_get and upload "
    "only while the chat or job that started it is on Trust or YOLO, and never an upload "
    "from a folder the sandbox hides; the step was not run. Do not try it again: report "
    "the step and why you need it to whoever started this run"
)
#: ``needs_person`` for a scheduled job's run (a ``cron:`` key), which has no window to show
#: a card on, on neither mode.
CRON_TEXT = (
    "js, cdp, http_get and upload ask the user on a card, and a scheduled job's run has no "
    "dashboard window that can show one, so the step was not run; they run without a card "
    "while the job's Approval is Trust or YOLO is on"
)
#: ``needs_person`` for such a run's upload of a file in a folder the sandbox hides.
CRON_HIDDEN_TEXT = (
    "this upload includes a file in a folder the sandbox hides from the agent, which only a "
    "person can send from a card, and a scheduled job's run has no dashboard window that can "
    "show one, so the step was not run"
)
DENIED_TEXT = "the user did not allow this step on its card, so it was not run"
#: ``typed_answer``'s error: the person typed words on the card instead of a choice.
TYPED_TEXT = "the user typed an answer on this step's card instead of a choice; it was not run"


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


#: The Allow notice of an upload put on the card because a file sits in a folder
#: the sandbox hides: the person's trust or site grant did not cover it.
HIDDEN_NOTICE = (
    f"This step {OPS['upload']}. A file in it is in a folder the agent's sandbox hides, "
    "so it asks even when you trust all tools, YOLO is on, or you trusted this site."
)


def card_notice(op: str, hidden: bool = False) -> str:
    """What the step can do, under the card's Allow; *hidden* for a strict-hidden upload.

    It names no control the card lacks.
    """
    if hidden and op == "upload":
        return HIDDEN_NOTICE
    if op == "upload":
        # Under "Trust all tools" or YOLO an upload has no card at all, so its card
        # names only the choice it can still offer.
        return f"This step {OPS[op]}. It asks each time unless you trust this site."
    if op == "js":
        return (
            f"This step {OPS[op]}. It asks each time unless you trust all tools, YOLO is "
            "on, or you trusted this site for reading, clicking, typing and uploading."
        )
    return f"This step {OPS[op]}. It asks each time unless you trust all tools or YOLO is on."


def trust_label(host: str) -> str:
    """The card's site-grant choice, naming everything the grant lets run unasked.

    The grant is the Trust menu's own "act" grant, which also lifts ``js`` in the
    current tab, so the label says so rather than leave it to the note below.
    """
    return f"Trust {host} for this chat: read, click, type, upload and run scripts"


#: The SEL operation a site grant picked on the card is recorded under.
TRUST_SITE_OPERATION = "browser_card:trust_site"


def trust_notice(host: str, op: str = "upload") -> str:
    """Under :func:`trust_label`: what the choice does, in the label's own scope."""
    if op == "js":
        return (
            f"Runs this script now. Until this chat ends, Kiro Crew won't ask again before "
            f"acting on {host}."
        )
    return (
        f"Sends these files now. Until this chat ends, Kiro Crew won't ask again before "
        f"acting on {host}. Files in protected folders still ask."
    )


#: An option's field that the desktop agent's panel shows in place of its description, nothing when
#: empty: that window is small, and every choice has to be in sight there.
SHORT = "short"

#: The question field that hides the card's free-text box: only a choice answers
#: it. Set by the gateway on a browser step's card alone; the agent's own
#: ``ask_question`` payload is rebuilt by ``validate_ask_user_question``, which
#: never copies it, so an agent cannot set it.
CHOICES_ONLY = "choicesOnly"


def card_questions(
    op: str,
    args: dict[str, Any],
    shown: str | None = None,
    hidden: bool = False,
    trust_host: str = "",
) -> list[dict[str, Any]]:
    """The card for one call: the whole call, what it can do, Allow or Deny.

    With *trust_host* (:func:`_trust_host`) it also offers the Trust menu's site grant
    for that host, so a chat that never shows a per-step approval card can still
    trust a site for uploads and scripts. The card has no free-text box
    (:data:`CHOICES_ONLY`): words are none of its choices and run nothing.
    """
    does = f"This step {OPS[op]}{', also from a folder the sandbox hides' if hidden else ''}."
    options: list[dict[str, Any]] = [
        {"label": ALLOW, "description": card_notice(op, hidden), SHORT: does}
    ]
    if trust_host:
        options.append(
            {
                "label": trust_label(trust_host),
                "description": trust_notice(trust_host, op),
                SHORT: "",  # its label says it all
            }
        )
    options.append({"label": DENY})
    return [
        {
            "question": _shown(op, args) if shown is None else shown,
            "header": f"Browser {op}",
            "options": options,
            "multiSelect": False,
            CHOICES_ONLY: True,
        }
    ]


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


def _trust_host(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    page_url: str,
    request: Any = None,
    hidden: bool = False,
) -> str:
    """The host this card may offer to trust, or ``""``.

    Only an ``upload`` or a current-tab ``js`` an "act" site grant would lift
    (:func:`site_grant_host`; a ``js`` that names a ``target_id`` is not one), on a
    person's own dashboard slot, with the page the chat's tab is on (*page_url*), and
    only where the Trust menu would offer the same grant: never in a Dashboard card's
    turn (:func:`_card_turn`), never when an operator ``confirm_tools`` pattern names
    the tool (:func:`_operator_confirms_browser`), and never on a card for a file the
    sandbox hides (*hidden*), which no site grant covers.
    """
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.op_classes import CLASS_ACT, host_trust_class

    if hidden or op not in _GRANT_OPS or host_trust_class(op, args) != CLASS_ACT:
        return ""
    slot = _person_slot(state, session_key)
    if slot is None:
        return ""
    try:
        in_card_turn = _card_turn(session_key, slot, request)
    except Exception:  # noqa: BLE001 - an unreadable turn mark offers no grant
        in_card_turn = True
    if in_card_turn or _operator_confirms_browser(state):
        return ""
    return trust.page_host(page_url)


def _acts_on_current_tab(op: str, args: dict[str, Any]) -> bool:
    """Whether a carded call acts on the page in the current tab, by what its op reads.

    An ``upload`` always does, and ``http_get`` opens no page. A ``js`` with a
    ``target_id`` runs on the tab it names. A ``cdp`` command goes to the current tab's
    session: only a ``Target`` or ``Browser`` method reads a ``params.targetId``, and
    :data:`_WHOLE_BROWSER_METHODS` read no tab.
    """
    if op == "js":
        return args.get("target_id") is None
    if op == "cdp":
        method, params = str(args.get("method")), args.get("params")
        named = isinstance(params, dict) and params.get("targetId") is not None
        elsewhere = named and method.startswith(("Target.", "Browser."))
        return not elsewhere and method not in _WHOLE_BROWSER_METHODS
    return op == "upload"


async def _page_url(session_key: str, supervisor: Any) -> str:
    """The address the chat's own tab is on now, asked of the browser (*supervisor*'s).

    The live hub holds the address the last op saw, and a page can go on by itself after
    it (a sign-in that redirects). The hub's address when the browser cannot say.
    """
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.live_hub import get_live_hub

    sess = get_live_hub().get(trust.browser_session_key(session_key))
    seen = str(getattr(sess, "url", "") or "")
    target = getattr(sess, "target_id", "")
    send = getattr(getattr(supervisor, "relay", None), "send", None)
    if not target or send is None:
        return seen
    try:
        url = (await send("Target.getTargetInfo", {"targetId": target}))["targetInfo"]["url"]
    except Exception:  # noqa: BLE001 - a closed tab or a stopped browser has no address
        logger.debug("browser card: the tab's address was not read", exc_info=True)
        return seen
    return url if isinstance(url, str) else seen


def _answer(ask: dict[str, Any]) -> str:
    """The choice the person picked on this card, or ``""``."""
    future = ask.get("future")
    if future is None or not future.done() or ask.get("reason") != "answered":
        return ""
    answers = future.result() or {}
    questions = ask.get("questions") or []
    picked = answers.get(questions[0].get("question")) if questions else None
    return picked if isinstance(picked, str) else ""


def grant_site(state: Any, session_key: str, host: str) -> bool:
    """Store the Trust menu's "act" site grant for *host* on the caller's slot.

    The same pattern and store the Trust menu writes
    (``slot_approve``'s ``trust_command``): ``browser_host_trust.grant_pattern`` of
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


def approved_trust_host(
    state: Any, session_key: str, op: str, args: dict[str, Any], approval: str
) -> str:
    """The host the card for *approval* was answered with a site grant for, else ``""``.

    Only for the very call the card was opened for: an ``upload`` or ``js`` of this session
    with these arguments (by digest), the same binding :func:`take_approval` checks,
    so no other session's call, nor a call that never reaches that check, takes a
    grant from someone else's answer.

    Read before :func:`take_approval` spends the answer. The op route re-reads the
    bound tab against this host before the step runs, so a tab that moved to
    another site while the card waited gets nothing (``browser_host_trust.recheck``),
    and stores the grant (:func:`grant_site`) only once the step ran past that check.
    """
    asks = getattr(state, "_agent_asks", None)
    ask = asks.get(approval) if isinstance(asks, dict) else None
    if (
        op not in _GRANT_OPS
        or not isinstance(ask, dict)
        or ask.get("session_key") != session_key
        or ask.get(_CALL_FIELD) != _digest(op, args)
    ):
        return ""
    host = ask.get(_TRUST_FIELD)
    if not isinstance(host, str) or not host:
        return ""
    return host if _answer(ask) == trust_label(host) else ""


def allowed_page_host(
    state: Any, session_key: str, op: str, args: dict[str, Any], approval: str
) -> str:
    """The host the tab was on when the card for *approval* opened, if it was answered Allow.

    The person said yes to this step on that site, so the op route re-reads the bound tab
    against it before the step runs, as it does for a site-grant answer. Read before
    :func:`take_approval` spends the answer, which checks the call; ``""`` checks nothing.
    """
    asks = getattr(state, "_agent_asks", None)
    ask = asks.get(approval) if isinstance(asks, dict) else None
    if (
        not isinstance(ask, dict)
        or ask.get("session_key") != session_key
        or ask.get(_CALL_FIELD) != _digest(op, args)
        or _answer(ask) != ALLOW
    ):
        return ""
    host = ask.get(_PAGE_FIELD)
    return host if isinstance(host, str) else ""


def take_approval(
    state: Any, session_key: str, op: str, args: dict[str, Any], approval: str
) -> dict[str, Any] | None:
    """``None`` when *approval* is an Allow answer to this very call, else the refusal.

    Spends the answer either way it is read, so a second post of the same ask runs
    nothing.
    """
    asks = getattr(state, "_agent_asks", None)
    ask = asks.get(approval) if isinstance(asks, dict) else None
    if (
        not isinstance(ask, dict)
        or ask.get("session_key") != session_key
        or ask.get(_CALL_FIELD) != _digest(op, args)
    ):
        return harness_ops.refusal("approval_mismatch", "that card was not for this step")
    ask[_CALL_FIELD] = None
    ask.pop(_CARD_FIELD, None)
    ask.pop(_UPLOAD_FIELD, None)
    ask.pop(_PAGE_FIELD, None)
    host = ask.pop(_TRUST_FIELD, "")
    picked = _answer(ask)
    # A site-grant answer runs the step like Allow; the route stores the grant only
    # after the step got past the tab's re-check (:func:`approved_trust_host`).
    if picked == ALLOW or (host and picked == trust_label(host)):
        return None
    if picked and picked != DENY:
        # The card draws no answer box, but any client can post words to the ask's
        # answer route. Words are none of its choices: the step is not run, and the browser tool hands the agent the words instead of a Deny.
        typed = harness_ops.refusal("typed_answer", TYPED_TEXT)
        typed["answer"] = picked
        return typed
    return harness_ops.refusal("not_allowed", DENIED_TEXT)


async def open_card(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    ctx: Any = None,
    hidden: bool = False,
    request: Any = None,
    supervisor: Any = None,
) -> dict[str, Any]:
    """Put this call's card on the caller's slot: ``needs_approval`` or a refusal.

    *hidden* marks an upload the op turned to the card (``needs_card``) because a
    file is in a folder the sandbox hides, so its notice says why it still asks.

    An upload's files are listed first, as the op would send them (*ctx* is the op's
    context), and the card names what goes; an Allow sends
    that list (:func:`approved_upload`). The site the card names and keeps is the one the
    tab is on now, read through *supervisor* (:func:`_page_url`), or the site of the frame
    the files go to (``OpContext.upload_frame``).
    """
    # Off the loop: an upload's entries are probed on disk (a folder, a pattern).
    shown = await asyncio.to_thread(_shown, op, args)
    # The cap is on the call as written; the summary below has its own bound.
    # A run skips it: it gets RUN_TEXT below whatever the call's length.
    run = session_key.startswith("subagent:")
    if len(shown) > SHOWN_MAX and not run:
        return harness_ops.refusal(
            "too_long_for_card",
            f"the card shows the whole {op} call so the user sees all of it, and this one "
            f"is over {SHOWN_MAX} characters; make it shorter or split it into steps",
        )
    script = args.get("expression") if op == "js" else None
    # With room for the host check a site-bound Allow puts before the script.
    if isinstance(script, str) and not run and len(script) > harness_ops.TEXT_CAP:
        return harness_ops.refusal(
            "too_long_for_card",
            f"a script is at most {harness_ops.TEXT_CAP} characters; make it shorter or split "
            "it into steps",
        )
    sent = shown if op == "cdp" else script
    if isinstance(sent, str) and not run and not expression_fits(" " * 1024 + sent):
        return harness_ops.refusal(
            "too_long_for_card",
            "the browser takes about 62 KB at most in one call, where a character that is not "
            "plain ASCII counts six bytes or more; make it shorter or split it into steps",
        )
    groups: tuple[list[Any], int] | None = None
    frame = getattr(ctx, "upload_frame", None)
    if op == "upload":
        from kiro_crew.browser_harness import upload

        preview = await asyncio.to_thread(upload.card_preview, args, ctx)
        if isinstance(preview, dict):
            return preview
        groups = preview
        shown += "\n" + await asyncio.to_thread(upload.card_summary, preview[0])
    from kiro_crew.browser_host_trust import page_host as host_of
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key
    from kiro_crew.dashboard.handlers.ask_question import _crew_worker_refusal

    slots = getattr(state, "_slots", None)
    # The lookup folds the session key, so an open Task Runner result chat
    # (``task-review-<token>``) and a workflow result tab (``workflow-<run>``)
    # name no slot and are refused below. That refusal is intended: whether a
    # result tab may raise this approval card is the owner's decision.
    slot_key = dashboard_slot_key(session_key) if session_key.startswith("dashboard:") else ""
    if not slot_key or not isinstance(slots, dict) or slot_key not in slots:
        if session_key.startswith("cron:"):
            return harness_ops.refusal("needs_person", CRON_HIDDEN_TEXT if hidden else CRON_TEXT)
        return harness_ops.refusal("needs_person", RUN_TEXT if run else NOBODY_TEXT)
    if _crew_worker_refusal(state, slot_key, session_key) is not None:
        return harness_ops.refusal(
            "needs_person",
            "js, cdp, http_get and upload ask the user on a card, and a Crew Mode worker "
            "does not put cards in front of the user: report a question to your "
            "conductor instead",
        )
    if arrived_asking_nobody(request):
        # A Bot's job wake when this request arrived (``open_agent_ask`` reads it now).
        return harness_ops.refusal("needs_person", NOBODY_TEXT)
    digest = _digest(op, args)
    page_url = frame or ""
    if frame:
        shown += f"\nTo {host_of(frame)}, in a frame of the page"
    elif _acts_on_current_tab(op, args):
        page_url = await _page_url(session_key, supervisor)
    trust_host = _trust_host(state, session_key, op, args, page_url, request, hidden)
    page_host = host_of(page_url)
    questions = card_questions(op, args, shown, hidden, trust_host)
    opening = _opening(state)
    key = (slot_key, session_key, digest)
    # A post of this same call is opening its card right now: its record names the
    # call only once ``open_agent_ask`` returns, so wait for it and reuse that card.
    while (pending := opening.get(key)) is not None:
        await asyncio.shield(pending)
    reused = _unanswered_card(state, slot_key, session_key, digest, questions, page_host, groups)
    if reused and not _expiring(state, reused):
        return _join(state, reused)
    opened: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    opening[key] = opened
    try:
        answer = await _open_new_card(
            state, slot_key, session_key, op, digest, questions, groups, trust_host, page_host
        )
        if reused:
            # The reused card had too little of its window left for the user to
            # answer it. Once a fresh card is up, end that one as its deadline
            # would; if none could be put up, keep it rather than leave no card.
            # An answer the user gave on it while the fresh one was being put up
            # is theirs for this call, so the fresh card goes instead, unless they
            # already answered the fresh one too. A card its last waiter withdrew
            # meanwhile is gone: the fresh card, or its refusal, stands.
            old = state._agent_asks.get(reused)
            if not isinstance(old, dict):
                pass
            elif answer.get("code") != "needs_approval":
                answer = _join(state, reused)
            elif _answer(old) and state.resolve_question(
                answer["ask_id"], None, reason="withdrawn"
            ):
                answer = _join(state, reused)
            else:
                old[_REPLACED_FIELD] = True
                state.resolve_question(reused, None, reason="expired")
        return answer
    finally:
        opening.pop(key, None)
        opened.set_result(None)


#: The dashboard state's attribute holding the cards being opened right now, by
#: slot, session and call digest. Kept on the state, beside its asks, so it lives
#: and dies with them.
_OPENING_ATTR = "_browser_cards_opening"


def _opening(state: Any) -> dict[tuple[str, str, bytes], asyncio.Future[None]]:
    opening = getattr(state, _OPENING_ATTR, None)
    if not isinstance(opening, dict):
        opening = {}
        setattr(state, _OPENING_ATTR, opening)
    return opening


def _unanswered_card(
    state: Any,
    slot_key: str,
    session_key: str,
    digest: bytes,
    questions: list[dict[str, Any]],
    page_host: str,
    groups: tuple[list[Any], int] | None,
) -> str:
    """The id of this caller's open, unanswered card for this very call, or ``""``.

    A post repeated after its reply was lost would otherwise put a second card
    beside the first, whose Allow then runs nothing. Only the same card is reused:
    same slot, session and call, opened on the same site and showing the same thing
    (an upload's files, each at the same size, the site it offers to trust). An answered card is spent (:func:`take_approval`)
    and never reused, so one Allow still runs one call.
    """
    asks = getattr(state, "_agent_asks", None)
    if not isinstance(asks, dict):
        return ""
    for ask_id, ask in asks.items():
        future = ask.get("future") if isinstance(ask, dict) else None
        if (
            future is not None
            and not future.done()
            and ask.get("session_key") == session_key
            and ask.get("slot") == slot_key
            and ask.get(_CALL_FIELD) == digest
            and ask.get(_CARD_FIELD) == questions
            and ask.get(_PAGE_FIELD) == page_host
            and ask.get(_UPLOAD_FIELD) == groups
        ):
            return str(ask_id)
    return ""


#: The least time a reused card must have left before its deadline. A post that
#: joins a card with less would show the user a card that expires before they
#: can read and answer it.
_REUSE_MIN_LEFT_SECS = 60.0


def _join(state: Any, ask_id: str) -> dict[str, Any]:
    """Hand this post the card *ask_id* another post of the same call waits on.

    Counted, so a cancelled call withdraws the card only once no other one waits
    on it (``QuestionCoordinator.withdraw_agent_ask``). A repeat whose first post
    lost its reply counts a waiter that never polls: when the repeat is cancelled
    the card stays until the staleness watch ends it for want of a poll.
    """
    ask = state._agent_asks[ask_id]
    ask["waiters"] = ask.get("waiters", 1) + 1
    return {"ok": False, "code": "needs_approval", "ask_id": ask_id}


def _expiring(state: Any, ask_id: str) -> bool:
    deadline = state._agent_asks[ask_id].get("deadline")
    return isinstance(deadline, (int, float)) and deadline - time.monotonic() < _REUSE_MIN_LEFT_SECS


async def _open_new_card(
    state: Any,
    slot_key: str,
    session_key: str,
    op: str,
    digest: bytes,
    questions: list[dict[str, Any]],
    groups: tuple[list[Any], int] | None,
    trust_host: str,
    page_host: str,
) -> dict[str, Any]:
    ask_id = uuid.uuid4().hex
    try:
        clients = await state.open_agent_ask(ask_id, slot_key, session_key, questions)
    except Exception:  # noqa: BLE001 - no card is no approval
        logger.warning("browser %s: could not open its card", op, exc_info=True)
        clients = 0
    ask = state._agent_asks.get(ask_id) if clients else None
    if not isinstance(ask, dict):
        return harness_ops.refusal("needs_person", NOBODY_TEXT)
    ask[_CALL_FIELD] = digest
    ask[_CARD_FIELD] = questions
    ask[_UPLOAD_FIELD] = groups
    ask[_TRUST_FIELD] = trust_host
    ask[_PAGE_FIELD] = page_host
    from kiro_crew.browser_harness import windows
    from kiro_crew.browser_harness.live_hub import get_live_hub

    get_live_hub().ask_dropped(slot_key)  # this one is what is asked now
    sess = get_live_hub().get(slot_key)
    if sess is not None:
        sess.cards.add(ask["future"])

    def _settled(done: asyncio.Future[Any]) -> None:
        if sess is not None:
            sess.cards.discard(done)
            windows.touch(slot_key)  # the step comes for its answer now
        if ask.get("reason") == "expired" and not ask.get(_REPLACED_FIELD):
            get_live_hub().ask_ran_out(slot_key, ask_id, op)

    ask["future"].add_done_callback(_settled)
    return {"ok": False, "code": "needs_approval", "ask_id": ask_id}


def approved_upload(state: Any, approval: str) -> tuple[list[Any], int] | None:
    """The files the card for *approval* listed, which its Allow sends; ``None`` if none.

    Read before :func:`take_approval` checks and spends the answer, and used only
    when it passes.
    """
    asks = getattr(state, "_agent_asks", None)
    ask = asks.get(approval) if isinstance(asks, dict) else None
    groups = ask.get(_UPLOAD_FIELD) if isinstance(ask, dict) else None
    return groups if isinstance(groups, tuple) else None


#: Request key: whether the caller's turn asked nobody when the op request arrived
#: (:func:`note_arrival`), so a wake stopped while its request waits stays one.
WAKE_AT_ARRIVAL = "kirocrew_bot_wake_at_arrival"


def asks_nobody(state: Any, session_key: str, request: Any = None) -> bool:
    """Whether the caller's turn is a Bot's job wake, or one may be waiting to start.

    Such a turn asks nobody (``background_tasks.slot_asks_nobody``, ``wake_waits``):
    its browser calls get no card and no quick ask. Trust, YOLO and a site grant
    still cover a call there, as on any other turn (:func:`trusts_all_tools`).
    *request* also answers yes when it arrived from such a turn. Never raises.
    """
    from kiro_crew.dashboard.background_tasks import slot_asks_nobody, wake_waits

    if arrived_asking_nobody(request):
        return True
    slot = _person_slot(state, session_key)
    return slot is not None and (slot_asks_nobody(slot) or wake_waits(state, slot))


#: Request key: whether the caller's turn was a job's wake that takes no grant when the
#: op request arrived (:func:`note_arrival`), so a turn that opened meanwhile lends none.
WAKE_NO_GRANT_AT_ARRIVAL = "kirocrew_wake_no_grant_at_arrival"


def _arrived_taking_no_grant(request: Any) -> bool:
    try:
        return request is not None and request.get(WAKE_NO_GRANT_AT_ARRIVAL) is True
    except Exception:  # noqa: BLE001 -- not a request that carries the mark
        return False


def arrived_asking_nobody(request: Any) -> bool:
    """Whether *request* arrived from a turn that asks nobody (:func:`note_arrival`)."""
    try:
        return request is not None and request.get(WAKE_AT_ARRIVAL) is True
    except Exception:  # noqa: BLE001 -- not a request that carries the mark
        return False


def note_arrival(state: Any, session_key: str, request: Any) -> None:
    """Mark *request* with :func:`asks_nobody`, and whether its turn is a job's wake that
    takes no grant, one still waiting to attach included
    (``background_tasks.takes_no_grant_now``), as they read on arrival. Never raises."""
    try:
        request[WAKE_AT_ARRIVAL] = asks_nobody(state, session_key)
        from kiro_crew.dashboard.background_tasks import takes_no_grant_now

        slot = _person_slot(state, session_key)
        request[WAKE_NO_GRANT_AT_ARRIVAL] = slot is not None and takes_no_grant_now(state, slot)
    except Exception:  # noqa: BLE001 -- an in-gateway caller: no Bot slot to read
        pass


def _person_slot(state: Any, session_key: str) -> Any:
    """The caller's own dashboard slot, or ``None`` (no slot, or an app's slot)."""
    from kiro_crew.dashboard.chat_utils import dashboard_slot_key

    if not session_key.startswith("dashboard:"):
        return None
    slots = getattr(state, "_slots", None)
    slot = slots.get(dashboard_slot_key(session_key)) if isinstance(slots, dict) else None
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
    """Whether this call runs with no card: Trust or a live YOLO answers for its session.

    Read as the permission path decides, in every kind of session, so the card lifts
    exactly where the session's other tool calls run unasked: a person's chat
    (``tool_approval._slot_is_trusted``, ``yolo_reaches``), and a sub-agent, a scheduled
    job's run and a workflow's step (``answering_mode``). Never in a Dashboard card's
    turn, on an app's slot or for a run either started, which keep the card.
    """
    from kiro_crew.apps.app_workflows import is_step_session_key

    if op not in OPS:
        return False
    if session_key.startswith(("subagent:", "cron:")) or is_step_session_key(session_key):
        return bool(_unattended_answer(state, session_key).mode)
    slot = _person_slot(state, session_key)
    if slot is None or _arrived_taking_no_grant(request):
        return False
    from kiro_crew.dashboard.chat_runner import _slot_is_trusted

    yolo = getattr(state, "is_yolo_active", None)
    reaches = getattr(state, "yolo_reaches", None)
    trusted = _slot_is_trusted(slot) or bool(
        callable(yolo) and yolo() and callable(reaches) and reaches(slot)
    )
    return trusted and not _card_turn(session_key, slot, request)


def _unattended_answer(state: Any, session_key: str) -> Answer:
    """What answers for a session with no window of its own: a sub-agent run, a scheduled
    job's run or a workflow's step (``answering_mode``)."""
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.deny_override import live_run_on

    run = live_run_on(state, session_key) if session_key.startswith("subagent:") else None
    if run is None:
        return answering_mode.of_session(state, session_key)
    root = answering_mode.followed_session(run, state)
    sessions = getattr(state, "sessions", None)
    auto = bool(root) and sessions is not None and sessions.get_approval_policy(root) == "auto"
    return answering_mode.of_run(state, run, root, auto=auto)


async def refresh_job_mode(state: Any, session_key: str, op: str, approval: str) -> None:
    """Read the scheduled job behind *session_key*, or behind its sub-agent run or workflow
    step, from the store (``answering_mode.refresh_job``). Awaited once per call, before
    :func:`site_grant_host` and :func:`gate`, so both read the same mode. An *op* that
    asks no card, and one a card's answer (*approval*) came for, read no mode."""
    if op not in OPS or approval:
        return
    from kiro_crew.dashboard import answering_mode
    from kiro_crew.dashboard.deny_override import live_run_on

    behind: str | None = session_key
    if session_key.startswith("subagent:"):
        run = live_run_on(state, session_key)
        behind = None if run is None else answering_mode.followed_session(run, state)
    await answering_mode.refresh_job(behind or "", state)


def site_grant_host(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    request: Any = None,
    frame: Any = None,
) -> str:
    """The host whose live "act" site grant covers this ``upload`` or ``js``, or ``""``.

    The host is the page the live hub last saw the chat on, or for an upload into a
    cross-origin frame the one of *frame* (``OpContext.upload_frame``): a grant on the page
    around it does not send files to another site. The op route passes it
    down, and re-reads the bound tab's real address before the op runs
    (``browser_host_trust.recheck``), so a page that moved in between gets nothing. A
    ``js`` that names a ``target_id`` is not covered: that tab or frame may be on
    another site, and a call that :func:`trusts_all_tools` covers takes no host,
    so the host check never narrows a session-wide trust. An app's slot never gets one: its ``browserSites`` covers neither
    op, and neither does a person's grant held on that slot, nor in a Dashboard
    card's turn. An upload the op then
    finds reaching a folder the strict sandbox hides answers ``needs_card``, and the
    route puts it on the card after all, where the person decides.
    """
    from kiro_crew import browser_host_trust as trust
    from kiro_crew.browser_harness.live_hub import get_live_hub
    from kiro_crew.browser_harness.op_classes import CLASS_ACT, host_trust_class

    if op not in ("upload", "js") or host_trust_class(op, args) != CLASS_ACT:
        return ""
    if trusts_all_tools(state, session_key, op, request):
        return ""
    slot = _person_slot(state, session_key)
    if slot is None:
        return ""
    if frame is None:
        frame = getattr(get_live_hub().get(trust.browser_session_key(session_key)), "url", "")
    host = trust.page_host(frame)
    if not host or not trust.site_grant_covers(trust.trust_key(host, CLASS_ACT), slot):
        return ""
    return "" if _card_turn(session_key, slot, request) else host


async def gate(
    state: Any,
    session_key: str,
    op: str,
    args: dict[str, Any],
    approval: str,
    ctx: Any = None,
    request: Any = None,
    supervisor: Any = None,
) -> dict[str, Any] | None:
    """``None`` when *op* may run now; else the route's answer (a card to wait on, or a refusal).

    *request* is the op route's request, whose arrival-time card mark
    (``card_send.card_turn_seen``) keeps a card's turn on the card.
    """
    if op not in OPS:
        return None
    if approval:
        return take_approval(state, session_key, op, args, approval)
    if trusts_all_tools(state, session_key, op, request):
        return None
    return await open_card(state, session_key, op, args, ctx, False, request, supervisor)


__all__ = [
    "ALLOW",
    "CRON_HIDDEN_TEXT",
    "CRON_TEXT",
    "DENY",
    "OPS",
    "allowed_page_host",
    "approved_trust_host",
    "approved_upload",
    "card_notice",
    "grant_site",
    "card_questions",
    "gate",
    "open_card",
    "refresh_job_mode",
    "site_grant_host",
    "take_approval",
    "trust_label",
    "trust_notice",
    "trusts_all_tools",
]
