"""``GET /api/notifications/inbox``: every item waiting on the person, built on the server.

The Smart notification inbox for a phone or another device that signs in with the
dashboard's own token. It adds no answer route: each item names the EXISTING route,
method and JSON body that answers it, and the device calls that route under its own
checks. The workers of an open Crew Mode conductor that wait on a tool approval are one
item, the conductor's (:func:`_crew_waits`). An item no route here can answer (a deny-rule
override card, that conductor's item or the approval of a worker whose conductor is
closed, an MCP elicitation, a browser ask, a native question card) is
listed with no ``answer`` and with the chat to open. An action marked ``"auth":
"session"`` needs the dashboard session cookie rather than the ``?token=`` link
(:func:`_auth`); the response's ``session`` field says how to get one.

Each source is read through the same function, and with the same caller rule, as the
read the dashboard takes it from, so nothing here is a second, less redacted view:

- coordinator approvals: ``state._pending_approvals``, the records ``GET /api/approvals``
  returns, to the owner or a teammate (``is_owner_dashboard_request``);
- native tool permissions, ``[OPTIONS:]`` replies and chats that wait in ways only the
  chat can answer: the slot list rows ``GET /api/chat/slots`` serializes
  (``shared_slot_list``), to the same callers;
- a conductor's or a Bot's recorded questions for the person (``work_ask_record``): the
  ``person_asks`` those same rows carry, the Board's "needs you" (:func:`_ask_items`);
- question cards: ``pending_question_cards``, the listing ``GET /api/ask-question/pending``
  serves, to the owner and every collaborator;
- waiting notes: the stored notes ``GET /api/notifications`` returns, without the
  owner-only ones for anyone but the machine owner (``_withheld_from``). One whose wait
  has ended elsewhere is marked read first (``inbox_settle.settle_ended_waits``).

An app token is refused, as ``GET /api/ask-question/pending`` refuses it (``GET
/api/approvals`` answers it an empty list), and so is any dashboard session that is
neither the owner nor a collaborator. With Smart notification off the route answers
``{"enabled": false, "items": []}``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from aiohttp import web

logger = logging.getLogger(__name__)

#: The route this module serves.
PATH = "/api/notifications/inbox"

#: The item kinds.
KIND_APPROVAL = "approval"
KIND_QUESTION = "question"
KIND_CHOICE = "choice"
KIND_NOTE = "note"

#: The two decisions an approval offers here; standing grants stay on the chat's card.
APPROVE_ONCE = "approve"
REJECT_ONCE = "reject_once"

_SUMMARY_MAX = 280
#: The start of a job's result its Acknowledge names, as the dashboard's button sends it.
_ACK_SUMMARY_MAX = 200
#: The most characters of a note's body its brief carries.
_NOTE_BODY_MAX = 6000

#: What each answer to an approval leads to, as a stable action id and the id of
#: the dashboard copy that says it (``i18n``, the shape a note's copy uses), so a
#: device shows it in the person's language rather than a string the gateway
#: chose. The system never recommends one: a recommendation could be steered by
#: text the agent read, and the person's own decision is the control.
APPROVAL_OPTIONS: tuple[dict[str, Any], ...] = (
    {
        "action": APPROVE_ONCE,
        "i18n": {"id": "components.notifications.notificationInbox.approve_leads_to"},
    },
    {
        "action": REJECT_ONCE,
        "i18n": {"id": "components.notifications.notificationInbox.reject_leads_to"},
    },
)


def _approval_brief(purpose: Any) -> dict[str, Any]:
    """An approval's brief: why the person is needed (the call's stated purpose) and
    what each answer leads to. Never a recommendation."""
    brief: dict[str, Any] = {
        "options": [{**option, "i18n": dict(option["i18n"])} for option in APPROVAL_OPTIONS]
    }
    if isinstance(purpose, str) and purpose.strip():
        brief["why_you"] = purpose.strip()
    return brief


#: How a device gets the dashboard session an action marked ``"auth": "session"`` needs:
#: the link exchange in ``docs/system-specs/modules/dashboard-token-auth.md``.
SESSION_HOW = (
    "Open GET /?token=<link> once and send the mc_token_<port> cookie it sets with every"
    " action marked auth=session."
)


def _auth(path: str) -> str:
    """``session`` when the gateway judges *path* on its mixed internal branch, else ``token``.

    That branch reads a ``?token=`` link as a session first, and the link this read came
    with was spent as one when the gateway exchanged it for a cookie, so the link alone is
    refused there with 403: the route needs the session cookie. Every other route takes
    the link inside its click window, as this read did. The gate is read, never changed.
    """
    from kiro_crew.dashboard.server import _MIXED_INTERNAL_API_PATHS  # the facade owns it
    from kiro_crew.dashboard.token_auth import internal_path_matches

    return "session" if internal_path_matches(path, _MIXED_INTERNAL_API_PATHS) else "token"


def _action(action: str, method: str, path: str, body: dict[str, Any], **extra: Any) -> dict:
    auth = _auth(path.split("?", 1)[0])
    return {"action": action, "method": method, "path": path, "body": body, "auth": auth, **extra}


def _epoch(value: Any) -> float:
    """*value* (epoch seconds, or an ISO 8601 instant) as epoch seconds; 0 when unreadable."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else 0.0
    if isinstance(value, str) and value:
        try:
            seconds = float(value)
            return seconds if math.isfinite(seconds) else 0.0
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OSError, OverflowError):
            return 0.0
    return 0.0


def _capped(text: str, cap: int) -> dict[str, Any]:
    """*text* cut to *cap* characters, with whether it was cut."""
    if len(text) <= cap:
        return {"text": text, "truncated": False}
    return {"text": text[: cap - 1] + "…", "truncated": True}


def _short(text: Any) -> str:
    """One line of *text*, at most :data:`_SUMMARY_MAX` characters."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= _SUMMARY_MAX else line[: _SUMMARY_MAX - 1] + "…"


def _offered(row: Mapping[str, Any]) -> list[str]:
    """Every choice an idle slot's last reply offers: the dashboard's ``offeredReplyOptions``.

    None while the slot runs, its newest turn was interrupted or it has a queued
    message. A turn cut below finished wake-ups (``interrupted_below_wakes``) is only
    Resume's. Both read ``test/fixtures/inbox_rule_cases.json``.
    """
    if not row.get("has_options"):
        return []
    offered = [str(o) for o in (row.get("options") or []) if o]
    if (
        not offered
        or row.get("running")
        or (row.get("interrupted") and not row.get("interrupted_below_wakes"))
        or (row.get("queue_depth") or 0) > 0
    ):
        return []
    return offered


# ── a conductor's waiting workers ────────────────────────────────────────────


def _requests(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Each request *row*'s chat waits on: ``more`` holds those after the first."""
    info = row.get("pending_approval_info")
    return [info, *(info.get("more") or [])] if isinstance(info, Mapping) else []


def _in_person_list(row: Mapping[str, Any]) -> bool:
    """Whether the bell lists chat *row*: every one but a Slack chat the session list
    leaves out that waits for nothing (the dashboard's ``fleetSources``)."""
    return not row.get("slack_list_hidden") or any(
        row.get(f) for f in ("has_options", "person_asks", "pending_approval", "needs_input")
    )


def _crew_waits(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """``{conductor: its workers that wait on a tool approval}``, for each listed conductor.

    The bell leaves those workers out and counts them on one item of the conductor
    (``crewModeView``, ``crewWaitingApprovals``), which holds the card that decides them. A
    worker counts once, whatever number of requests it waits on. One whose conductor is not
    listed stays an item of its own, and so does one that waits on nothing but a card its own
    chat draws (an MCP question is ``pending_approval`` too, with no request). Both read ``test/fixtures/inbox_crew_cases.json``.
    """
    from kiro_crew import crew_mode

    out: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows.values():
        root = str(row.get(crew_mode.WORKER_FIELD) or "")
        if not row.get("pending_approval") or (row.get("needs_full_chat") and not _requests(row)):
            continue
        if root in rows and _in_person_list(rows[root]):
            out.setdefault(root, []).append(row)
    return out


def _request_ids(row: Mapping[str, Any]) -> list[str]:
    """The ids of the requests *row*'s chat waits on, as items of their own would have them;
    its chat's (``chat_wait_id``) when the row names none. The dashboard's ``crewWaitIds``."""
    from kiro_crew.notifications.inbox_dismissed import chat_wait_id

    key = str(row["key"])
    ids = [
        (
            f"native:{key}:{r['request_id']}:{r.get('request_mid') or ''}"
            if r.get("origin") == "native"
            else f"approval:{r['request_id']}:{r.get('request_instance') or ''}"
        )
        for r in _requests(row)
        if r.get("request_id")
    ]
    return ids or [chat_wait_id(key, row)]


def _crew_item(row: Mapping[str, Any], workers: list[Mapping[str, Any]]) -> dict[str, Any]:
    """The one item of conductor *row*, whose *workers* wait on a tool approval.

    A dismissal names the requests themselves (``dismiss_ids``), so the next one of any
    worker lists the conductor again.
    """
    key = str(row["key"])
    flagged = any(r.get("safety_flagged") for w in workers for r in _requests(w))
    return {
        "id": f"crew-approval:{key}",
        "crew_count": len(workers),
        "dismiss_ids": [i for w in workers for i in _request_ids(w)],
        **({"safety_flagged": "1"} if flagged else {}),
        "brief": {},
        "kind": KIND_APPROVAL,
        "slot": key,
        "ts": min(
            (
                ts
                for w in workers
                if (ts := _epoch(w.get("last_activity_ts") or w.get("last_turn_ts"))) > 0
            ),
            default=0.0,
        ),
        "title": _short(row.get("title")),
        "summary": "",
        "payload": {},
        # Each request is decided on the conductor's own approval card.
        "answer": None,
        "open": key,
    }


# ── the rows of each source ──────────────────────────────────────────────────


def _coordinator_items(state: Any, rows: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One item per live coordinator approval, the record ``GET /api/approvals`` lists, but
    a worker's its conductor's item counts (:func:`_crew_waits`)."""
    from kiro_crew import crew_mode

    counted = {str(w["key"]) for workers in _crew_waits(rows).values() for w in workers}
    futures = getattr(state, "_approval_futures", None) or {}
    items: list[dict[str, Any]] = []
    for approval_id, record in list((getattr(state, "_pending_approvals", None) or {}).items()):
        future = futures.get(approval_id)
        if future is None or future.done():
            continue
        slot = str(record.get("slot") or "")
        if slot in counted:
            continue
        instance = str(record.get("instance") or "")
        root = str((rows.get(slot) or {}).get(crew_mode.WORKER_FIELD) or "")
        answer: list[dict] | None = None
        if instance and not root and not _decided_in_its_chat(record, slot):
            query = urlencode({"origin": "coordinator", "slot": slot, "instance": instance})
            base = f"/api/approvals/{quote(str(approval_id), safe='')}"
            answer = [
                _action(APPROVE_ONCE, "POST", f"{base}/{APPROVE_ONCE}?{query}", {}),
                _action(REJECT_ONCE, "POST", f"{base}/{REJECT_ONCE}?{query}", {}),
            ]
        items.append(
            {
                "id": f"approval:{approval_id}:{instance}",
                "approval_id": str(approval_id),
                "instance": instance,
                "brief": _approval_brief(record.get("tool_purpose")),
                "kind": KIND_APPROVAL,
                "slot": slot,
                "ts": _epoch(record.get("ts")),
                "title": _short(record.get("tool")),
                "summary": _short(record.get("tool_purpose") or record.get("tool_input")),
                # The record as the approvals list carries it: its command whole.
                "payload": {"origin": "coordinator", "approval": dict(record)},
                "answer": answer,
                "open": root or slot,
            }
        )
    return items


def _decided_in_its_chat(info: Mapping[str, Any], slot: str) -> bool:
    """Whether an approval is decided only on its chat's own card, so no answer is offered.

    A deny-rule override (native ``deny_override`` or a coordinator record's
    ``deny_override_rule``: only the override choices answer it), a soft-confirm
    command and a first-use AWS card (their warning and account text live on that
    card). The last two only when the request has a chat (*slot*): with none there is
    no such card, so it is answered in place. The dashboard's ``decidedInItsChat`` is the same rule; both read
    ``test/fixtures/inbox_answerable_cases.json``.
    """
    return bool(
        info.get("deny_override")
        or info.get("deny_override_rule")
        or (slot and (info.get("soft_confirm") or info.get("aws_first_use")))
    )


def _standing_asks(
    row: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The questions *row*'s work ledger holds for the person now.

    Without one whose worker runs again (it moved on) or has a tool approval open (that
    approval is the item), and none for a Crew Mode worker whose conductor is open: its
    questions are that conductor's to pass on. The dashboard's ``standingAsks``; both read
    ``test/fixtures/inbox_person_ask_cases.json``.
    """
    from kiro_crew import crew_mode

    if str(row.get(crew_mode.WORKER_FIELD) or "") in rows:
        return []
    out = []
    for ask in row.get("person_asks") or []:
        worker = rows.get(str(ask.get("worker") or "")) or {}
        if ask.get("what") and not worker.get("running") and not worker.get("pending_approval"):
            out.append(ask)
    return out


def _same_ask(ask: Mapping[str, Any], offered: Iterable[str]) -> bool:
    """Whether a reply's *offered* choices are *ask*'s own: a conductor ends the reply that
    passes a question on with the same labels, and one wait is one item."""
    labels = {str(option.get("label") or "") for option in ask.get("options") or []}
    choices = set(offered)
    return bool(labels and choices) and (labels <= choices or choices <= labels)


def _ask_id(key: str, ask: Mapping[str, Any]) -> str:
    """The id of chat *key*'s recorded question *ask*: one asked anew is another wait."""
    return f"ledger-ask:{key}:{ask.get('item_id')}:{ask.get('written_at')}"


def _ask_items(
    key: str,
    asks: Iterable[Mapping[str, Any]],
    offered: Iterable[str] = (),
    options_ts: str = "",
    dismissed: Collection[str] = (),
) -> list[dict[str, Any]]:
    """One item per standing question of chat *key*'s work ledger.

    A question the chat's newest reply passes on (*offered*, the choices of the reply
    stamped *options_ts*) names that reply, so the note cut from it is this item's too. One
    the person took off the list (*dismissed*) names none: that reply is listed by itself.
    """
    offered = list(offered)
    items: list[dict[str, Any]] = []
    for ask in asks:
        ask_id = _ask_id(key, ask)
        passed_on = ask_id not in dismissed and _same_ask(ask, offered)
        pick = str(ask.get("pick") or "")
        question = {
            "question": ask["what"],
            "options": [
                {
                    "label": option["label"],
                    **({"consequence": option["outcome"]} if option.get("outcome") else {}),
                }
                for option in ask.get("options") or []
            ],
            **({"recommended": pick} if pick else {}),
            **({"recommended_reason": ask["pick_why"]} if pick and ask.get("pick_why") else {}),
        }
        items.append(
            {
                "id": ask_id,
                "brief": {"why_you": ask["why"]} if ask.get("why") else {},
                "kind": KIND_QUESTION,
                "slot": key,
                "ts": _epoch(ask.get("written_at")),
                "title": _short(ask["what"]),
                "summary": _short(ask.get("title")),
                "payload": {
                    "questions": [question],
                    "work_item": {"item_id": ask.get("item_id"), "title": ask.get("title")},
                },
                **({"options_ts": options_ts} if passed_on else {}),
                # The answer is a message to that chat, as a choice's is.
                "answer": None,
                "open": key,
            }
        )
    return items


def _native_item(key: str, root: str, ts: float, info: Mapping[str, Any]) -> dict[str, Any]:
    """The item of one native tool permission (*info*) that chat *key* waits on."""
    request_id = str(info.get("request_id") or "")
    request_mid = str(info.get("request_mid") or "")
    answer: list[dict] | None = None
    if not root and not _decided_in_its_chat(info, key):
        path = f"/api/chat/slots/{quote(key, safe='')}/approve"
        target = {"origin": "native", "request_id": request_id, "request_mid": request_mid}
        answer = [
            _action(APPROVE_ONCE, "POST", path, {"action": "approved", **target}),
            _action(REJECT_ONCE, "POST", path, {"action": "rejected_once", **target}),
        ]
    return {
        "id": f"native:{key}:{request_id}:{request_mid}",
        "request_id": request_id,
        "request_mid": request_mid,
        "brief": _approval_brief(info.get("tool_purpose")),
        "kind": KIND_APPROVAL,
        "slot": key,
        "ts": ts,
        "title": _short(info.get("tool")),
        "summary": _short(info.get("tool_purpose") or info.get("tool_input")),
        # Its own request only: each of the others has an item of its own. ``card`` is for the
        # chat's own page: it can hold what only the chat shows (``person_ask.flag_card_mark``).
        "payload": {
            "origin": "native",
            "approval": {k: v for k, v in info.items() if k not in ("more", "card")},
        },
        "answer": answer,
        "open": root or key,
    }


def _slot_items(
    rows: Iterable[Mapping[str, Any]], asked: set[str], dismissed: Collection[str] = ()
) -> list[dict[str, Any]]:
    """The items a slot list row says wait on the person.

    Its work ledger's questions (:func:`_ask_items`), each open native tool permission, an
    ``[OPTIONS:]`` reply of an idle chat (the rule the dashboard's
    ``offeredReplyOptions`` applies), and one "open the chat" item for a wait only the
    chat can answer. The approvals of a listed conductor's workers are that conductor's one
    item (:func:`_crew_waits`). A coordinator approval the row mirrors is listed
    from its record instead. *asked* is the set of slots a question card already
    covers. A Crew Mode worker's reply is its conductor's to read while that chat is
    open, so its choices are not listed, as the dashboard's ``crewModeView`` leaves
    them out. A recorded question in *dismissed* hides no reply (:func:`_ask_items`).
    """
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.inbox_context import offering_text

    items: list[dict[str, Any]] = []
    rows = list(rows)
    by_key = {str(row["key"]): row for row in rows if row.get("key")}
    open_keys = by_key.keys()
    crews = _crew_waits(by_key)
    items.extend(_crew_item(by_key[root], workers) for root, workers in crews.items())
    counted = {str(w["key"]) for workers in crews.values() for w in workers}
    for row in rows:
        key = str(row.get("key") or "")
        if not key:
            continue
        if key in counted:
            # Its approval is the conductor's item. A card only its own chat draws is not.
            row = {
                **row,
                "pending_approval": False,
                "pending_approval_info": None,
                "needs_input": False,
            }
        ts = _epoch(row.get("last_activity_ts") or row.get("last_ts"))
        root = str(row.get(crew_mode.WORKER_FIELD) or "")
        info = row.get("pending_approval_info")
        listed = False
        for request in _requests(row):
            if request.get("origin") == "native" and request.get("request_mid"):
                listed = True
                items.append(_native_item(key, root, ts, request))
            elif request.get("origin") == "coordinator":
                listed = True
        asks = _standing_asks(row, by_key)
        offered = _offered(row) if not root or root not in open_keys else []
        recorded = _ask_items(key, asks, offered, str(row.get("options_ts") or ""), dismissed)
        items.extend(recorded)
        passed_on = any("options_ts" in item for item in recorded)
        if offered and not passed_on and key not in asked:
            listed = True
            items.append(
                {
                    "id": f"options:{key}:{row.get('options_ts') or ''}",
                    # The reply's stamp, the slot list row's own: a client that holds
                    # that row joins on it.
                    "options_ts": str(row.get("options_ts") or ""),
                    # The reply is the brief; ``build_items`` sets it from the context.
                    "brief": {},
                    "kind": KIND_CHOICE,
                    "slot": key,
                    "ts": _epoch(row.get("options_ts")) or ts,
                    "title": _short(row.get("title")),
                    "summary": _short(offering_text(row, _SUMMARY_MAX)),
                    "payload": {"options": offered},
                    # Listed with the chat to open: a device answers it there. The
                    # dashboard answers it on its own card, whose send names the reply.
                    "answer": None,
                    "open": key,
                }
            )
        waits = (
            (row.get("needs_full_chat") and key not in asked)
            or (row.get("pending_approval") and not isinstance(info, Mapping))
            or (row.get("needs_input") and key not in asked)
        )
        if waits and not listed:
            items.append(
                {
                    "id": f"chat:{key}",
                    "brief": {},
                    "kind": (
                        KIND_APPROVAL
                        if row.get("pending_approval")
                        and not (row.get("needs_full_chat") and not _requests(row))
                        else KIND_QUESTION
                    ),
                    "slot": key,
                    "ts": ts,
                    "title": _short(row.get("title")),
                    "summary": _short(row.get("last_message")),
                    "payload": {},
                    "answer": None,
                    # A card only the worker's own chat draws is not its conductor's.
                    "open": key if row.get("needs_full_chat") else root or key,
                }
            )
    return items


def _question_items(state: Any) -> list[dict[str, Any]]:
    """One item per question card, from the listing ``GET /api/ask-question/pending`` serves."""
    from kiro_crew.dashboard.handlers.ask_question import pending_question_cards
    from kiro_crew.dashboard.handlers.browser_card_ask import CHOICES_ONLY
    from kiro_crew.notifications.bridge_question_note import answerable_options

    items: list[dict[str, Any]] = []
    for card in pending_question_cards(state):
        slot = str(card.get("slot") or "")
        questions = card.get("questions") or []
        first = questions[0] if isinstance(questions, list) and questions else {}
        one_tap = answerable_options(questions)
        if one_tap is not None and first.get(CHOICES_ONLY):
            # A browser step is allowed only where all of it is read, as it runs: here
            # when the title below is the whole call, with no line joined or cut.
            if _short(one_tap[0]) != one_tap[0] or not one_tap[0].isprintable():
                one_tap = None
        answer: list[dict] | None = None
        if card.get("ask_id"):
            path = f"/api/ask-question/{quote(str(card['ask_id']), safe='')}/answer"
            if one_tap is not None:
                text, labels = one_tap
                answer = [
                    _action("answer", "POST", path, {"answers": {text: label}}, label=label)
                    for label in labels
                ]
            else:
                answer = []
            # Several questions, a multiple choice, or an answer of the person's own, which
            # the card takes beside its options: the device fills ``answers`` with
            # ``{question: text}`` for every question.
            answer.append(_action("answer", "POST", path, {"answers": {}}, fill="answers"))
            answer.append(_action("dismiss", "POST", path, {"dismissed": True}))
        items.append(
            {
                "id": f"question:{slot}:{card.get('ask_id') or card.get('card_id') or ''}",
                **({"ask_id": str(card["ask_id"])} if card.get("ask_id") else {}),
                **({"card_id": str(card["card_id"])} if card.get("card_id") else {}),
                # The card's own brief; each question's recommendation and each
                # option's consequence ride in ``payload.questions``.
                "brief": dict(card.get("brief") or {}),
                "kind": KIND_QUESTION,
                "slot": slot,
                "ts": _epoch(card.get("ts")),
                "title": _short(first.get("question") if isinstance(first, Mapping) else ""),
                "summary": _short(first.get("header") if isinstance(first, Mapping) else ""),
                "payload": {"questions": questions},
                "answer": answer,
                "open": slot,
            }
        )
    return items


def _note_items(notes: Iterable[Mapping[str, Any]], *, can_ack: bool) -> list[dict[str, Any]]:
    """One item per stored note that waits (``inbox.is_waiting``) and is not acked.

    A one-time job's Done removes the note, as its Done on the dashboard does: it is not
    run again, so there is nothing to keep. A recurring job's result also offers the
    job's own Acknowledge, which tells later runs. Every note but the first is marked read.
    """
    from kiro_crew.notifications.inbox import is_one_shot, is_waiting

    items: list[dict[str, Any]] = []
    for note in notes:
        if not is_waiting(note) or note.get("acked"):
            continue
        ts = str(note.get("ts") or "")
        slot = str(note.get("slot") or "")
        job = str(note.get("job_id") or "") if note.get("kind") == "cron" else ""
        body = {"ts": ts}
        answer = [_action("ack", "POST", "/api/notifications/ack", body)]
        if is_one_shot(note):
            answer = [_action("dismiss", "DELETE", "/api/notifications", body)]
        elif job and note.get("result_ts"):
            summary = str(note.get("body") or "")[:_ACK_SUMMARY_MAX]
            path = f"/api/crons/{quote(job, safe='')}/ack"
            answer.insert(0, _action("acknowledge", "POST", path, {"summary": summary, **body}))
        items.append(
            {
                "id": f"note:{ts}",
                "note_ts": ts,
                "brief": (
                    {"body": _capped(str(note.get("body") or ""), _NOTE_BODY_MAX)}
                    if note.get("body")
                    else {}
                ),
                "kind": KIND_NOTE,
                "slot": slot,
                "ts": _epoch(ts),
                "title": _short(note.get("title")),
                "summary": _short(note.get("body")),
                "payload": {"note": dict(note)},
                "answer": answer if can_ack and ts else None,
                "open": slot,
            }
        )
    return items


# ── who the items are about ──────────────────────────────────────────────────


def _bot_threads(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """``{slot: the Bot thread it belongs to}`` for every Bot thread and Bot session."""
    from kiro_crew import crew_mode

    out: dict[str, str] = {}
    for key, row in rows.items():
        if row.get("mode") == crew_mode.MATE_SLOT_MODE:
            out[key] = key
        elif (mate := str(row.get(crew_mode.MATE_ROOT_FIELD) or "")) and (
            (rows.get(mate) or {}).get("mode") == crew_mode.MATE_SLOT_MODE
        ):
            out[key] = mate
    return out


def _bot_identities(threads: Iterable[str]) -> dict[str, dict[str, str]]:
    """``{thread: {slug, name}}`` from each thread's DM binding. Blocking file IO."""
    from kiro_crew.members import member_identity_for_session

    out: dict[str, dict[str, str]] = {}
    for thread in set(threads):
        try:
            member = member_identity_for_session(thread)
        except Exception:  # noqa: BLE001 -- an unreadable binding names no Bot
            logger.debug("inbox: no Bot identity for a thread", exc_info=True)
            member = None
        if member is not None:
            out[thread] = {"slug": member["slug"], "name": member["name"]}
    return out


# ── the route ───────────────────────────────────────────────────────────────


def _refusal(request: web.Request) -> web.Response | None:
    """An app token, and a session that is neither the owner nor a collaborator, is refused."""
    from kiro_crew.dashboard.app_token_refusal import app_token_refusal
    from kiro_crew.dashboard.handlers.ask_question import _deny_non_collaborator

    app_name = request.get("app", "")
    if app_name:
        from kiro_crew.sel import sel

        try:
            sel().log_api_access(
                caller=app_name,
                operation="notification_inbox",
                outcome="denied",
                source="app_isolation",
                resources=PATH,
                error="app tokens are not permitted on the notification inbox",
            )
        except Exception:
            logger.warning("SEL audit failed for app-token denial", exc_info=True)
        # This route's own words: the ask-question refusal names other routes.
        return app_token_refusal(
            "read the owner's notification inbox",
            "The inbox lists what waits on the dashboard's person, across every chat. "
            "An app reads the cards and approvals of a session it owns through the "
            "/api/chat/slots/{slot} routes its permissions cover.",
        )
    return _deny_non_collaborator(request, "notification_inbox")


#: A chat, the reply a choice of it offers or a note of it names, and the time an item of
#: it was raised (none for a choice).
_ContextKey = tuple[str, str | None, float | None]

#: The ids of the items whose ``ts`` is their own time. Every other item is read off its
#: chat's slot list row, so it is what that chat waits for now.
_OWN_TIME_IDS = ("approval:", "question:", "note:", "ledger-ask:")


def _context_key(item: Mapping[str, Any]) -> _ContextKey:
    """What *item*'s context is read by: its chat, the reply a choice offers or a note
    names, and for an item that can outlive its turn the time it was raised."""
    if item["kind"] == KIND_CHOICE:
        return (item["slot"], str(item.get("options_ts") or ""), None)
    asked_at = item["ts"] if str(item["id"]).startswith(_OWN_TIME_IDS) else None
    note = item["payload"].get("note") if item["kind"] == KIND_NOTE else None
    reply = (note or {}).get("reply_ts")
    named = reply if isinstance(reply, str) and reply and asked_at else None
    return (item["slot"], named, asked_at or None)


async def _contexts(state: Any, items: list[dict[str, Any]]) -> dict[_ContextKey, dict[str, Any]]:
    """Each item's chat context, read once per key (:func:`_context_key`). A chat that
    cannot be read gives none."""
    from kiro_crew.dashboard.inbox_context import slot_context

    out: dict[_ContextKey, dict[str, Any]] = {}
    slots = getattr(state, "_slots", None) or {}
    for key in {_context_key(item) for item in items if item["slot"]}:
        slot = slots.get(key[0])
        if slot is None:
            continue
        try:
            context = await slot_context(
                state,
                slot,
                choice=key[1] is not None and key[2] is None,
                reply_ts=key[1],
                asked_at=key[2],
            )
        except Exception:  # noqa: BLE001 -- a context read never hides an item
            logger.debug("inbox: no context for a chat", exc_info=True)
            context = None
        if context:
            out[key] = context
    return out


async def _listed(
    state: Any, request: web.Request
) -> tuple[dict[str, Mapping[str, Any]], list[dict[str, Any]], bool]:
    """The slot rows, every item this caller may see, dismissed or not, and whether the
    caller is the owner."""
    from kiro_crew.dashboard.handlers.messaging import _withheld_from
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
    from kiro_crew.dashboard.inbox_settle import settle_ended_waits

    owner = is_owner_dashboard_request(request)
    rows: dict[str, Mapping[str, Any]] = {}
    items: list[dict[str, Any]] = []
    questions = _question_items(state)
    if owner:
        from kiro_crew import crew_mode
        from kiro_crew.dashboard.slot_list_pass import shared_slot_list
        from kiro_crew.edition import is_lts

        listed = await shared_slot_list(state)
        if is_lts():
            # A build without conductor mode lists a worker as an ordinary chat, as the
            # dashboard's ``crewRootOf`` reads the stamp there.
            listed = [{k: v for k, v in r.items() if k != crew_mode.WORKER_FIELD} for r in listed]
        rows = {str(row.get("key") or ""): row for row in listed if row.get("key")}
        items.extend(_coordinator_items(state, rows))
        dismissed = await asyncio.to_thread(state.inbox_dismissed.ids)
        items.extend(_slot_items(rows.values(), {q["slot"] for q in questions}, dismissed))
    items.extend(questions)
    await settle_ended_waits(state)
    hidden = _withheld_from(request)
    notes = [n for n in list(state._notification_log) if hidden is None or not hidden(n)]
    # A note that mirrors a live choice listed above is that choice's: one wait is
    # one item, and answering the choice answers it (``inbox.same_wait``).
    choices = [(item["slot"], item["options_ts"]) for item in items if "options_ts" in item]
    # A chat with a queued message offers no choice, for that message may be the answer; its
    # note is no wait of its own meanwhile. It is read once the message is a row.
    choices += [
        (key, str(row.get("options_ts") or ""))
        for key, row in rows.items()
        if row.get("queue_depth") and _offered({**row, "queue_depth": 0})
    ]
    chats = {item["slot"] for item in items if str(item["id"]).startswith("chat:")}
    if choices or chats:
        from kiro_crew.notifications.inbox import mirrors_chat_wait, same_wait

        notes = [
            n
            for n in notes
            if not any(same_wait(n, slot=s, reply_ts=t) for s, t in choices)
            and not any(mirrors_chat_wait(n, slot=s) for s in chats)
        ]
    items.extend(_note_items(notes, can_ack=owner))
    return rows, items, owner


async def with_replies(
    state: Any, request: web.Request, ids: list[str]
) -> tuple[list[str], dict[str, list[str]]]:
    """*ids* to dismiss, plus the reply each recorded question is listed with: a caller that
    names only the item's id must not get that reply back as an item of its own. A caller that
    names a reply of the chat itself, as the dashboard does from what it showed at the press,
    gets no other, so a newer reply stays listed.

    Second, ``{dismiss_id: requests}`` of each conductor's item named. Its requests take its
    place in the first. One that counts other requests by now names nothing: the person has
    not seen the new one."""
    asked = {i for i in ids if i.startswith(("ledger-ask:", "crew-approval:"))}
    if not asked:
        return ids, {}
    _rows, items, _owner = await _listed(state, request)
    replies = [
        f"options:{item['slot']}:{item['options_ts']}"
        for item in items
        if item["id"] in asked
        and "options_ts" in item
        and not any(i.startswith(f"options:{item['slot']}:") for i in ids)
    ]
    crews = {
        name: list(item["dismiss_ids"])
        for item in items
        if "dismiss_ids" in item and (name := _dismiss_id(item, {})) in asked
    }
    kept = [i for i in ids if not i.startswith("crew-approval:")]
    requests = [i for counted in crews.values() for i in counted]
    return list(dict.fromkeys([*kept, *requests, *replies])), crews


async def live_wait_ids(state: Any, request: web.Request) -> set[str]:
    """The ids of the waits that go on now, as a dismissal names them. Every chat counts
    with its last activity: the dashboard also names an approval by its chat. A reply that
    a recorded question stands for counts by its own id, which is dismissed with it."""
    from kiro_crew.notifications.inbox_dismissed import chat_wait_id

    rows, items, _owner = await _listed(state, request)
    replies = {f"options:{i['slot']}:{i['options_ts']}" for i in items if "options_ts" in i}
    chats = {chat_wait_id(key, row) for key, row in rows.items()}
    requests = {i for item in items for i in item.get("dismiss_ids", ())}
    return {item["id"] for item in items} | requests | replies | chats


def _dismiss_id(item: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    """The id a dismissal names *item* by: its own, or its chat's with that chat's last
    activity (*row*) for a wait that names only its chat. A conductor's names the requests it
    counts, so it means what the caller was shown."""
    from kiro_crew.notifications.inbox_dismissed import chat_wait_id

    item_id = str(item["id"])
    if "dismiss_ids" in item:
        counted = json.dumps(sorted(item["dismiss_ids"])).encode()
        return f"{item_id}@{hashlib.sha256(counted).hexdigest()[:16]}"
    return chat_wait_id(item["slot"], row) if item_id.startswith("chat:") else item_id


async def build_items(state: Any, request: web.Request) -> list[dict[str, Any]]:
    """Every item waiting on the person this caller may see, oldest wait first."""
    rows, items, owner = await _listed(state, request)
    # The owner's own dismissals: a collaborator still sees the questions they can answer.
    dismissed = set(await asyncio.to_thread(state.inbox_dismissed.ids)) if owner else set()
    if dismissed:
        items = [
            item
            for item in items
            if not dismissed.issuperset(
                item.get("dismiss_ids") or [_dismiss_id(item, rows.get(item["slot"]) or {})]
            )
        ]

    threads = _bot_threads(rows)
    named = {threads[i["slot"]] for i in items if i["slot"] in threads}
    identities = await asyncio.to_thread(_bot_identities, named) if named else {}
    contexts = await _contexts(state, items) if owner else {}
    for item in items:
        row = rows.get(item["slot"]) or {}
        item["chat_title"] = str(row.get("title") or "")
        if owner and item["kind"] != KIND_NOTE:
            # What ``POST /api/notifications/inbox/dismiss`` calls this wait. A note has
            # none: it is taken off the list by deleting it.
            item["dismiss_id"] = _dismiss_id(item, row)
        # The Bot whose chat it is; an app's note about that chat is still the app's.
        source = str((item["payload"].get("note") or {}).get("source") or "")
        by_app = source.startswith(("app:", "crew-api:"))
        member = None if by_app else identities.get(threads.get(item["slot"], ""))
        if member is not None:
            item["member"] = member
        context = contexts.get(_context_key(item))
        if context and item["kind"] == KIND_CHOICE and context.get("last_reply"):
            # A choice's reply is its brief, and it has that one home: the
            # context keeps what else the chat says (the request, the intent).
            item["brief"] = {"reply": context["last_reply"]}
            context = {k: v for k, v in context.items() if k != "last_reply"}
        if context:
            item["context"] = context
    items.sort(key=lambda item: (item["ts"], item["id"]))
    return items


async def api_notification_inbox(request: web.Request) -> web.Response:
    """GET /api/notifications/inbox — every item waiting on the person.

    ``?whole=1`` waits until every saved chat is back after a restart, 8 s at most, then 409
    ``session_loading``: for another Crew's bell, which rings for each item that its last
    list did not hold.
    """
    refused = _refusal(request)
    if refused is not None:
        return refused
    from kiro_crew.notifications.inbox import enabled

    if not enabled():
        return web.json_response({"enabled": False, "items": []})
    if request.query.get("whole") == "1":
        from kiro_crew.dashboard import tab_waits

        loading = await tab_waits.hold_for_every_chat(request.app["state"])
        if loading is not None:
            return loading
    items = await build_items(request.app["state"], request)
    # A note Do Not Disturb or a mute silenced is listed, so it is never lost, and
    # counted nowhere, as the bell counts it.
    count = sum(
        1 for i in items if not (i["kind"] == KIND_NOTE and i["payload"]["note"].get("silenced"))
    )
    return web.json_response(
        {"enabled": True, "items": items, "count": count, "session": SESSION_HOW}
    )
