"""The durable lessons and corrections tools: what they advertise and what they do.

``schemas()`` returns the ADVERTISEMENT half of each tool -- its name, the
model-facing description, and the JSON Schema a call is validated against.
``HANDLERS`` maps each of those names to the function that runs it. Both halves
of a tool live here so its contract and its behavior are read together, and
``test_mcp_tool_registry`` fails if one arrives without the other.

Handlers reach this server's shared plumbing as attributes of ``mcp_core`` --
``mcp_core._post``, the identity resolvers, the governance vets. That is
deliberate rather than untidy: an attribute lookup resolves at CALL time, so a
test that rebinds one on the module still intercepts the handler. Importing
those names directly here would bind them at import time and silently escape
every existing patch site.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from kiro_crew import mcp_core
from kiro_crew.lesson_validation import LESSON_REFUSED_AT_CAPACITY
from kiro_crew.mcp_reply_limit import length, limited, reply_limit
from kiro_crew.mcp_tools.catalog.learn import schemas  # noqa: F401

_FILTERS_REFUSED = "Error: kind, since, until and as_of apply to mode=auto only"


def _filtered(args: dict[str, Any]) -> bool:
    """Whether *args* carry a recall filter, which only ``mode: auto`` takes."""
    return any(args.get(name) not in (None, "") for name in ("kind", "since", "until", "as_of"))


def memory_recall(name: str, args: dict[str, Any]) -> str:
    from kiro_crew.memory_recall import recall_json
    from kiro_crew.memory_recall_filters import parse_filters

    if args.get("mode") == "open":
        return _memory_open(args)
    query = args.get("query")
    if args.get("mode") == "exact" and not (isinstance(query, str) and query.strip()):
        query = args.get("id")
        if not isinstance(query, str) or not query.strip():
            return "Error: exact needs an id, in query or id"
        if len(query) > 512:
            return "Error: exact id must contain 1–512 characters"
        query = query.strip()
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        return "Error: query must contain 1–2000 characters"
    session, refusal = mcp_core.require_strict_session_key(
        "Error: memory recall requires an established session"
    )
    if not session:
        return refusal
    params = {"q": query.strip()}
    mode = args.get("mode") or "auto"
    if mode != "auto":
        # The other modes answer with one bounded text the route already built.
        params["mode"] = str(mode)
        if _filtered(args):
            return _FILTERS_REFUSED
        result, seconds = _timed_recall(params, session)
        took = TOOK.format(seconds)
        if not isinstance(result, dict) or not isinstance(result.get("context"), str):
            error = result.get("error") if isinstance(result, dict) else None
            return f"Error: {error or 'memory recall failed'}\n{took}{_asked_twice_line(result)}"
        # ``ids`` names the store rows a mode listed; notebook entries are not among them.
        hint = _hint_line(session, bool(result.get("ids")))
        return f"{result['context']}\n{took}{_asked_twice_line(result)}{hint}"
    filters, warning = parse_filters(args)
    if filters is not None:
        params.update(filters.describe())
    result, seconds = _timed_recall(params, session)
    if isinstance(result, dict):
        # A field of the document, so the reply stays one JSON value and the
        # field is counted against the reply's size like the rest of it.
        result["took_seconds"] = round(seconds, 1)
        if _rateable(result) and _hint_shown(session):
            from kiro_crew.memory_verdicts import RATE_HINT

            result["rate_hint"] = RATE_HINT
    text = recall_json(
        result, ensure_ascii=False, context_cap=3000, mcp_envelope=True, model_facing=True
    )
    return f"{text}\n{warning}" if warning else text


TOOK = "Took {:.1f} s."
_monotonic = time.monotonic


def _hint_shown(session: str) -> bool:
    """Whether this session's recall replies carry the rating hint.

    Half of all sessions do (``memory_verdicts.show_hint``), and none whose
    ``capabilities.memory_writes`` refuses ``memory_rate``: the gate the tool asks
    first, read here without an audit record, since nothing was refused.
    shortcut: the gateway's own write gates (an incognito or temporary session,
    memory writes off in config, an agent's task profile) are not readable here,
    so such a session still gets the hint and its rating is refused; carry a flag
    on the recall reply if measure 1 shows those refusals in numbers.
    """
    from kiro_crew.memory_verdicts import show_hint

    return show_hint(session) and _writes_permitted(session)


def _writes_permitted(session: str) -> bool:
    """Whether governance lets *session* write memory, as ``memory_rate`` asks it."""
    from kiro_crew.platform.context import PlatformCompositionError

    try:
        from kiro_crew.platform.governance_profiles import governance_permits

        decision = governance_permits(
            "capabilities.memory_writes",
            "",
            session_key=session,
            app=mcp_core._governance_app(),
            log_warning=False,
        )
    except PlatformCompositionError:
        return False
    except Exception:
        # The tool's own ask degrades to permitted on the same failure.
        return True
    return bool(getattr(decision, "permitted", True))


def _hint_line(session: str, rateable: bool) -> str:
    """The rating hint as a line after ``Took``, or ``""`` (RFC section 3)."""
    from kiro_crew.memory_verdicts import RATE_HINT

    return f"\n{RATE_HINT}" if rateable and _hint_shown(session) else ""


def _rateable(result: dict[str, Any]) -> bool:
    """Whether an auto-mode answer holds a fact or episode row of a Crew store.

    Notebook rows (``markdown:<path>``) and a provider's rows (``provider``) cannot
    be rated; lessons in ``lessons_context`` carry no id.
    shortcut: read before the reply is bounded, so a reply whose bounding drops
    every Crew row still carries the hint; read it from the bounded reply if that
    ever shows up in the measures.
    """
    retrieval = result.get("retrieval")
    if not isinstance(retrieval, dict):
        return False
    for group in ("facts", "episodes"):
        for row in retrieval.get(group) or ():
            ident = row.get("id") if isinstance(row, dict) else None
            if (
                isinstance(ident, str)
                and ident
                and not ident.startswith("markdown:")
                and not row.get("provider")
            ):
                return True
    return False


#: The route's answer when a recall ran out of its time (``memory_recall_deadline``).
RECALL_TIMEOUT_CODE = "memory_recall_timeout"
#: What the agent reads when the second ask ran out of time too: it must not read the
#: error as "no memory".
RECALL_BUSY = (
    "Memory recall timed out twice: memory search is busy or slow, perhaps because many "
    "searches are running at once. This does not mean there is no memory; call "
    "memory_recall again in a minute."
)
#: What the agent reads when the client's own read timeout fired, which is not asked again.
RECALL_SLOW = (
    "Memory recall timed out: memory search is busy or slow, perhaps because many "
    "searches are running at once. This does not mean there is no memory; call "
    "memory_recall again in a minute."
)
#: What the error ``mcp_core._get`` answers holds when its own timeout fired before the
#: route's deadline could (``str`` of a socket ``TimeoutError``, alone or inside a
#: ``URLError``).
_CLIENT_TIMEOUT = "timed out"
#: The random pause before the second ask, so callers that timed out together do not
#: all come back at once.
RETRY_PAUSE_SECS = (0.5, 2.0)
#: The line a text reply (a mode, ``open``) carries when its answer came on the second ask;
#: an ``auto`` reply carries ``asked_twice`` instead.
ASKED_TWICE = "Asked twice: the first search ran out of time."
_sleep = time.sleep


def _timed_out(result: Any) -> bool:
    """The route ran out of its time: asked again."""
    return isinstance(result, dict) and result.get("code") == RECALL_TIMEOUT_CODE


def _client_timed_out(result: Any) -> bool:
    """``mcp_core._get``'s own read timeout fired: the request may still be running at
    the route, so it is not asked again, only worded like a route timeout."""
    # ``timed out`` from a read, ``<urlopen error timed out>`` from a send.
    return (
        isinstance(result, dict)
        and "code" not in result
        and _CLIENT_TIMEOUT in str(result.get("error") or "")
    )


def _asked_twice_line(result: Any) -> str:
    return f"\n{ASKED_TWICE}" if isinstance(result, dict) and result.get("asked_twice") else ""


def _timed_recall(params: dict[str, str], session: str) -> tuple[Any, float]:
    """The gateway's answer, and how many seconds the caller waited for it (the
    time the request spent queued included).

    A recall that ran out of time is asked once more after a short random pause. A
    timed-out recall leaves nothing behind: its uses, receipts and decision are
    committed only with an answer, so the second ask counts once. Whatever the second
    ask answers carries ``asked_twice``, an error included; a second timeout answers
    :data:`RECALL_BUSY`, keeping the route's other fields. The client's own timeout is
    not asked again and answers :data:`RECALL_SLOW`.
    shortcut: the client waits 10 s and the route 9 s, so under heavy queueing the
    client can time out first and the retry does not run; give the two recall asks a
    longer client wait if the nightly shows many :data:`RECALL_SLOW` answers.
    """
    import random

    path = "/api/memory/recall?" + urlencode(params)
    started = _monotonic()
    result = mcp_core._get(path, session_key=session)
    if _timed_out(result):
        _sleep(random.uniform(*RETRY_PAUSE_SECS))  # nosec B311 -- a pause, not a secret
        result = mcp_core._get(path, session_key=session)
        if isinstance(result, dict):
            # Whatever the second ask answered, the first ran out of time: the reply
            # says so, an error included, so the bench still counts the timeout.
            result = {**result, "asked_twice": True}
        if _timed_out(result) or _client_timed_out(result):
            result = {**result, "error": RECALL_BUSY}
    elif _client_timed_out(result):
        result = {**result, "error": RECALL_SLOW}
    return result, _monotonic() - started


def _memory_open(args: dict[str, Any]) -> str:
    """``memory_recall`` ``mode: open``: one memory and the turns it was recorded from."""
    from kiro_crew.memory_recall_open_render import render_open

    record_id = args.get("id")
    if not isinstance(record_id, str) or not record_id.strip():
        record_id = args.get("query")
    if isinstance(record_id, str):
        # The id as a reply prints it, ``[memory:<id>@<version>]``, names the same memory.
        from kiro_crew.memory_verdicts import split_version

        record_id = split_version(record_id)[0].removeprefix("[memory:").removesuffix("]")
    if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 512:
        return "Error: open needs the id of one memory, as shown in [memory:<id>]"
    if _filtered(args):
        return _FILTERS_REFUSED
    session, refusal = mcp_core.require_strict_session_key(
        "Error: memory recall requires an established session"
    )
    if not session:
        return refusal
    from kiro_crew.memory_recall_open_render import MEMORY_OPEN

    result, seconds = _timed_recall({"mode": "open", "id": record_id.strip()}, session)
    text = render_open(result)
    took = f"{TOOK.format(seconds)}{_asked_twice_line(result)}"
    return f"{text}\n{took}{_hint_line(session, MEMORY_OPEN in text)}"


# Leaked tool-call markup leaves tags like ``</rule></invoke>`` at the ends of an
# argument. Only wrapper-tag runs touching an EDGE are removed, so a bracket inside
# a sentence is kept. Each run has one way to match and one start (the
# lookbehind), so the scan stays linear on any input.
_TAG = r"</?(?:[\w-]+:)?(?:parameter|invoke|function_calls|rule|negative)(?=\s|/?>)[^<>]*>"
_EDGE_TAGS = re.compile(rf"^\s*(?:{_TAG}\s*)+|(?<![>\s])(?:\s*{_TAG})+\s*$")


def _strip_wrapper_tags(value: Any) -> Any:
    return _EDGE_TAGS.sub("", value).strip() if isinstance(value, str) else value


def learn_add(name: str, args: dict[str, Any]) -> str:
    rule = _strip_wrapper_tags(args.get("rule", ""))
    category = args.get("category", "knowledge")
    if not rule:
        return "Error: rule is required"
    # Governance: a durable lesson write is re-injected into every future
    # session, so it is gated by capabilities.memory_writes (default on; a
    # policy/profile may disable it for a sandboxed surface/app).
    _gov_mem = mcp_core._vet_memory_writes_governance(mcp_core._resolve_session_key())
    if _gov_mem:
        return f"Error: {_gov_mem}"
    # A stale client still holding the old advertised schema can send
    # scope="workspace". Silently forcing that to "global" would take a correction
    # meant for one workspace and inject it into EVERY session -- worse than a
    # tier that is inert and reaches no prompt at all. So a legacy scope asking for anything
    # narrower than global is REFUSED, with the replacement named. Refusing loses
    # nothing that ever worked, and it tells the caller instead of widening silently.
    _legacy_scope = args.get("scope")
    if isinstance(_legacy_scope, str) and _legacy_scope.strip() not in ("", "global"):
        return (
            f"Error: scope={_legacy_scope.strip()!r} is no longer accepted. That tier "
            "never reached a prompt, and saving it as a global lesson would apply it "
            "in every session. Use repo_scope to restrict a lesson to one repository."
        )
    # The tool offers no workspace scope: that tier never reached a
    # prompt, so a lesson saved under it reported success and changed nothing.
    # Restricting a correction to one codebase is what repo_scope does, and the
    # context builder enforces it before injection.
    payload: dict[str, str] = {"rule": rule, "category": category, "scope": "global"}
    # The tool schema advertises ``negative`` -- and the ``rule`` description
    # explicitly tells the model to prefer it over inlining a "-- NOT: ..."
    # clause -- but this payload never forwarded it, so the clause was dropped
    # client-side before /api/lessons could see it. The route validates the
    # field via LEARN_ADD_SCHEMA and passes it through to write_lesson.
    negative = _strip_wrapper_tags(args.get("negative", ""))
    if negative:
        payload["negative"] = negative
    repo_scope = args.get("repo_scope", "")
    if repo_scope:
        payload["repo_scope"] = repo_scope
    # Forwarded only when the model stated it. An omitted value leaves the row
    # unstated rather than asserting a tier on the model's behalf, which is the
    # one thing no caller here may do: the tier records the user's intent.
    applies = args.get("applies", "")
    if applies:
        payload["applies"] = applies
    raw_trigger = args.get("trigger")
    trigger_value: dict[str, str] | None = None
    if raw_trigger is not None:
        from kiro_crew.lesson_triggers import TriggerError, parse_trigger

        try:
            parsed = parse_trigger(raw_trigger)
        except TriggerError as exc:
            return f"Error: lesson NOT saved: {exc}"
        trigger_value = parsed.to_value()
    d = mcp_core._post("/api/lessons", payload)
    reply = _with_pin_note(d, _learn_add_reply(d, rule, repo_scope))
    if d.get("scope_unmatched") is True:
        reply += _SCOPE_UNMATCHED_NOTE
    if trigger_value is None or not (
        isinstance(d, dict) and d.get("ok", True) and not d.get("error")
    ):
        return reply
    # An empty scope selects only the unscoped row, never a scoped copy of the rule.
    body: dict[str, Any] = {"rule": rule, "trigger": trigger_value, "repo_scope": repo_scope}
    t = mcp_core._put("/api/lessons/trigger", body)
    if isinstance(t, dict) and t.get("ok"):
        return f"{reply}\n{_trigger_set_note(repo_scope)}"
    reason = (t.get("error") or t.get("outcome")) if isinstance(t, dict) else t
    return f"{reply}\nThe lesson was saved but its trigger was not: {reason}"


def _trigger_set_note(repo_scope: str) -> str:
    """What the agent is told after its trigger is saved: when it is actually checked."""
    from kiro_crew import lesson_triggers_runtime as _ltr

    if repo_scope:
        return "Trigger saved. A repository-scoped lesson's trigger is not checked yet."
    if _ltr.configured_mode() == _ltr.MODE_OFF:
        return (
            "Trigger saved. memory.lesson_triggers is off, so it is not checked until "
            "a person turns it on."
        )
    return "Trigger set: it is checked at matching tool calls."


# The save still stands: a lesson meant for another repository is a legitimate one.
_SCOPE_UNMATCHED_NOTE = (
    "\n\nWARNING -- this repo_scope matches nothing from this session's project, so the "
    "lesson does not load here. A repo_scope must be a path inside the repository, "
    "looked up from the project folder and each folder above it up to the repository "
    "root; the repository's own folder name is not a path inside it. Unless the "
    "lesson is meant for another repository, learn_remove it and add it again with a "
    "path inside this one, and tell the user."
)

_AUTO_PIN_NOTES = {
    "pinned": " Pinned to this chat: a person taught it here, so it is sent again after "
    "every compaction.",
    "already_pinned": " It was already pinned to this chat.",
}


def _with_pin_note(d: Any, reply: str) -> str:
    """*reply* with what pinning a lesson a person taught did, when the route asked.

    The route asks only on a turn a person sent, with pinned memory on; ``pin`` is
    absent otherwise, and so is the note.
    """
    pin = d.get("pin") if isinstance(d, dict) else None
    if not isinstance(pin, str) or not pin:
        return reply
    return reply + _AUTO_PIN_NOTES.get(pin, f" Saved, but not pinned to this chat ({pin}).")


def _learn_add_reply(d: Any, rule: str, repo_scope: Any) -> str:
    """The ``learn_add`` answer for the lessons route's reply *d*."""
    err_val = d.get("error")
    if err_val:
        # The gateway's 400 ``missing_session_key`` is the same missing identity
        # ``memory_recall`` refuses on before it posts: this process resolved no
        # session key, so the request went out without X-Session-Key and the
        # route said exactly that. Echoing the header name sends the reader after
        # an HTTP detail; answered instead with the established-session refusal
        # the sibling tool uses and the same diagnosis appended, so the two
        # tools describe one condition in one voice. Keyed on the code, which is
        # stable, never on the wording. The decision to post is unchanged.
        if d.get("code") == "missing_session_key":
            return (
                "Error: lesson was NOT saved: learn_add requires an established session"
                + mcp_core.strict_identity_diagnosis()
            )
        # Map the backend session-scope error to a user-actionable
        # message so the LLM can explain the situation instead of
        # leaking an opaque HTTP 400 as a "transport failed" error.
        # See api_lessons_create in dashboard/handlers/cron_lessons.py: the
        # "unknown session" response is returned when the X-Session-Key
        # matches neither a live in-memory slot, a restricted key, the
        # slack: namespace, nor a persisted session JSONL — so the
        # remaining cases are genuinely unrecognised keys (forged, or
        # ephemeral/incognito sessions that never wrote to disk), not
        # merely evicted real sessions.
        if "unknown session" in str(err_val):
            return (
                "Lesson was NOT saved: this session is not recognised "
                "by the gateway (no active slot, restricted key, or "
                "persisted history found for this session key). Start "
                "a new Slack thread or dashboard tab and re-state the "
                "lesson you want to save — it will not carry over "
                "from this session automatically."
            )
        # ``transport_error`` marks a failure after the request may have reached the
        # gateway, most often this client's read timeout while the route is still
        # writing. The lesson can land after this call returns, so a bare error reads
        # as a failed save: the model retries a write that is already in flight and
        # tells the user the lesson was lost. A refused connection never sets the
        # flag, because nothing was sent.
        if d.get("transport_error"):
            return (
                f"Error: {err_val}. The outcome is unknown: the gateway may still "
                "finish saving this lesson after this call stopped waiting. Check "
                "learn_list for it before retrying, and do not report it as unsaved."
            )
        # ``err_val`` is already redacted at the trust boundary by
        # ``_http_error_body`` (HTTP bodies are untrusted external content), and
        # an internal-auth mismatch has already been rewritten there into a
        # sentence naming the instance mix-up -- so every tool gets that copy,
        # not just this one.
        return f"Error: {err_val}"
    scope_note = f" (applies only in {repo_scope})" if repo_scope else ""
    # ``outcome`` names what actually happened, so this tool does not report
    # "Saved lesson" when the store REFUSED the value or a dedup rule dropped it.
    # An older gateway that does not send ``outcome`` falls through to the saved
    # wording.
    outcome = d.get("outcome")
    reason = d.get("reason")
    detail = f" ({reason})" if isinstance(reason, str) and reason else ""
    # What this write DESTROYED, which no wording below could report before. The
    # store's dedup rules delete a stored lesson when the submitted rule contains it
    # or overlaps it heavily, and the route reported a plain success -- so teaching a
    # narrower rule ("when a release is in progress, never force push...") retired
    # the general one it contains ("never force push...") and the model was told the
    # save succeeded. Deleting is the designed behaviour; not saying so was not.
    #
    # Filtered to strings from a list rather than trusted: this crosses HTTP, and an
    # older or a hand-rolled gateway can send anything or nothing. Absent reads as
    # "none reported", which is what every gateway said before this field existed.
    raw_superseded = d.get("superseded")
    dropped = (
        [s for s in raw_superseded if isinstance(s, str) and s.strip()]
        if isinstance(raw_superseded, list)
        else []
    )
    lost = ""
    if dropped:
        # Named in full, not counted and not truncated to a preview: the point of
        # this sentence is that the user can get the rule back, and a rule the model
        # cannot read out is a rule nobody can restore -- the row is a tombstone, so
        # this text is the last copy anything can reach.
        shown = "".join(f"\n  - {s}" for s in dropped)
        # The route sets ``restore_needs_owner`` when this save was not the owner's:
        # a re-add on such a turn is refused too, so only a turn the user typed
        # restores one. Either way this rule's own row goes first, through the
        # Memory page's Delete, which names one row: learn_remove matches a
        # substring and would also take a longer lesson that contains this rule.
        restore = (
            "and a re-add on a turn the user did not type is refused, so only the "
            "owner can restore one: they delete this rule's own row on the Memory "
            "page (that Delete removes only that row), then ask for that one in a "
            "message they type."
            if d.get("restore_needs_owner") is True
            else "so restoring one exactly takes the user deleting this rule's own "
            "row on the Memory page first (that Delete removes only that row; "
            "learn_remove matches a substring and can take other lessons too), and "
            "then a re-add of that one; wording that shares few significant words "
            "with it can coexist."
        )
        lost = (
            f"\n\nWARNING -- saving this REMOVED {len(dropped)} stored "
            f"lesson{'s' if len(dropped) != 1 else ''} whose wording this rule "
            f"contains or overlaps:{shown}\n"
            "Those are no longer in effect and will not appear in learn_list. Tell the "
            "user which ones were dropped. A verbatim re-add is DECLINED while this "
            f"rule is stored, {restore}"
        )
    lost += _evicted_warning(d) + _swept_warning(d)
    if outcome == "refused":
        if reason == LESSON_REFUSED_AT_CAPACITY:
            return (
                f"Lesson was NOT saved{scope_note}: the lesson store is at its row "
                "cap and every retained row outranks this one, so nothing was stored "
                "and the correction is not in effect. The wording is not the problem "
                "-- rewording it will not help. Free a row with learn_remove (read "
                "the store with learn_list first) and re-submit, or tell the user the "
                "store is full."
                f"{lost}"
            )
        if reason == "volatile_session_fact":
            return (
                "Error: volatile_session_fact: lesson was NOT saved. Runtime model "
                "identity assertions and model-selection imperatives whose selected "
                "concrete model ID ends its clause become stale between sessions. A "
                "model version mentioned by itself is allowed. Remove the volatile "
                "assertion or imperative and state a reusable behavioral rule instead. "
                "Put a concrete background or subagent model choice in config under "
                "agent.role_models.<role>, not in learned memory."
                f"{lost}"
            )
        # The store kept the write as a review proposal: wording is not the problem,
        # so name the proposal and who can act on it instead of suggesting a rewrite.
        proposal = d.get("proposal_id")
        if isinstance(proposal, int):
            if d.get("proposal_restores") is True:
                return (
                    f"Lesson was NOT saved{scope_note}: it matches a lesson that was "
                    "removed earlier, and only the owner can restore a removed lesson. "
                    f"The memory store kept this write as review proposal {proposal} "
                    "instead, so the correction is not in effect. Tell the user the "
                    "lesson was removed earlier and only the owner can bring it back: "
                    "the owner asks for it in a message they type, and learn_add on "
                    "that turn restores it."
                    f"{lost}"
                )
            return (
                f"Lesson was NOT saved{scope_note}: only the owner can change this "
                f"stored lesson, so the memory store kept the change as review proposal "
                f"{proposal}. Tell the user they can accept it on the Memory page."
                f"{lost}"
            )
        return (
            f"Lesson was NOT saved{scope_note}: the memory store refused this "
            f"value{detail}. Nothing was stored, so the correction is not in effect. "
            "Re-state it in plainer wording, or tell the user it could not be saved."
            f"{lost}"
        )
    if outcome == "deduped":
        # The stored lesson that claimed the write, when the gateway names it. A
        # string check rather than trust: this crosses HTTP, and an older gateway
        # sends no ``winner`` at all, which keeps the learn_list recovery below.
        raw_winner = d.get("winner")
        winner = raw_winner.strip() if isinstance(raw_winner, str) else ""
        # ``winner_repo_scope`` is the delete selector for the winner's row: ``""``
        # for a global row, the fragment for a scoped one, and null when the route
        # withheld it. Only a string can be forwarded to learn_remove; without one a
        # delete would reach every scope, so the reply keeps the learn_list path.
        raw_winner_scope = d.get("winner_repo_scope")
        selector = raw_winner_scope if isinstance(raw_winner_scope, str) else None
        winner_line = ""
        if winner:
            winner_where = f" (applies only in {selector})" if selector else ""
            # A keyword match can say the opposite of the submission: name that
            # winner as the lesson kept, never as one that covers it.
            kept = (
                "was kept"
                if reason in ("higher_authority_overlap", "stored_clause_kept")
                else "covers it"
            )
            winner_line = f"\nThe stored lesson that {kept}{winner_where}: {winner}"
        # ``rule`` is the SUBMITTED text, not the stored lesson that claimed the
        # write. The old wording put it directly after "an existing stored lesson
        # already covers it", which reads as a quote OF that stored lesson -- so a
        # caller believed it had been shown the winner. It had not, and it could
        # not name what it lost to, leaving a blind ``learn_remove`` on a guessed
        # substring as the only recovery. Say which text this is, and name the
        # replace path for a submission that was meant to CORRECT a stale lesson.
        if reason in ("semantic_similarity", "higher_authority_overlap"):
            # These reasons mean the stored match OUTRANKS the write
            # (the user's own lesson, or a higher-confidence imported one).
            # Do NOT coach the remove-and-re-add path here: an automated
            # caller following it would delete the row the store just
            # protected and replace it with lower-authority guidance.
            if reason == "semantic_similarity":
                match = "a near-identical lesson with higher authority"
                claim = "already covers it"
            else:
                match = "an overlapping lesson with higher authority"
                claim = "was kept"
            return (
                f"Lesson was NOT saved{detail}: {match} (set by the user, or "
                f"imported at higher confidence) {claim}, and that stored lesson "
                f"stays in effect. The text below is what was DROPPED -- it is NOT "
                f"the stored lesson: {rule}{winner_line}\n"
                "Only the user can replace their own lesson; do not remove it on "
                "their behalf."
                f"{lost}"
            )
        if reason == "stored_clause_kept":
            # A stored lesson with a NOT-clause was kept over a re-add without one.
            # No replace path is named: a clause re-add retires every lesson the keyword
            # rule matches, a remove-and-re-add can meet another overlap's decline, and
            # the dashboard Edit of a string-backed lesson replaces its whole value.
            return (
                f"Lesson was NOT saved{detail}. The text below is what was DROPPED -- it "
                f"is NOT the stored lesson: {rule}{winner_line}\n"
                "A stored lesson with a NOT-clause overlaps it and was kept, NOT-clause "
                "included. Tell the user it was kept. Do not remove or replace it on "
                "their behalf."
                f"{lost}"
            )
        if winner and selector is not None:
            # ``json.dumps`` renders the selector as a literal the model can pass
            # back unchanged, including the empty string that names a global row.
            return (
                f"Lesson was NOT saved{detail}. The text below is what was DROPPED -- "
                f"it is NOT the stored lesson: {rule}{winner_line}\n"
                "That stored lesson stays in effect. If this was meant to correct or "
                "replace it, call learn_remove with that stored text as query and "
                f"repo_scope={json.dumps(selector)} so only that scope is touched, then "
                "add this again; otherwise the outdated lesson keeps applying."
                f"{lost}"
            )
        return (
            f"Lesson was NOT saved{detail}. The text below is what was DROPPED -- it "
            f"is NOT the stored lesson: {rule}{winner_line}\n"
            "An existing stored lesson already covers it, and that existing lesson "
            "stays in effect. If this was meant to correct or replace a stale lesson, "
            "run learn_list to find the stored wording -- it shows the newest window "
            "first, so page back with offset when its first line reports lessons not "
            "shown -- then learn_remove it and add this again; otherwise the outdated "
            "lesson keeps applying."
            f"{lost}"
        )
    if outcome == "unchanged":
        # No exact-match claim here, because ``unchanged`` does not mean the stored row
        # equals the submission. It means nothing was WRITTEN, and the store keeps
        # several fields on a re-submit rather than rewriting them: the category is
        # write-once (correcting it means delete then re-add), and a bare re-submit
        # keeps a stored NOT-clause instead of deleting it. So a re-submit carrying a
        # NEW category, or omitting a clause that is stored, still lands here -- and
        # telling the caller it was saved "exactly as submitted" would be false in
        # both cases. Name what was kept instead, so the model knows why the value it
        # sent did not take effect.
        if reason == "kept_stored_clause":
            return (
                f"Lesson was already stored{scope_note}, and it carries a NOT-clause "
                f"this submission did not include -- the stored clause was kept, not "
                f"removed. Nothing was written, and the lesson remains in effect: {rule}"
                f"{lost}"
            )
        return (
            f"Lesson was already stored{scope_note} and nothing was written. A "
            f"re-submit does not rewrite the stored category or NOT-clause, so those "
            f"keep the values they already had -- changing one means removing the "
            f"lesson and adding it again. It remains in effect: {rule}{lost}"
        )
    if outcome == "enriched":
        return f"Updated the stored lesson{scope_note} with the new clause: {rule}{lost}"
    # ``lost`` is interpolated on EVERY branch. ``unchanged`` and ``enriched`` are decided
    # before the dedup scan runs, so this save deletes nothing on them, but ``lost`` also
    # carries an earlier save's sweep notice, which any outcome can deliver. It renders to
    # the empty string when there is neither, so the uniform interpolation costs nothing
    # and means no future outcome can drop the warning by being added to a branch that
    # forgot it -- which is the mistake that made this field necessary in the first place.
    return f"Saved lesson{scope_note}: {rule}{lost}"


def _evicted_warning(d: dict[str, Any]) -> str:
    """The older lessons the store's row cap dropped to make room, or ``""``.

    Filtered like ``superseded``: this crosses HTTP, and a gateway that predates the
    field sends none.
    """
    raw = d.get("evicted")
    rows = [s for s in raw if isinstance(s, str) and s.strip()] if isinstance(raw, list) else []
    if not rows:
        return ""
    shown = "".join(f"\n  - {s}" for s in rows)
    return (
        f"\n\nWARNING -- the lesson store was at its row cap, so saving this REMOVED "
        f"{len(rows)} older stored lesson{'s' if len(rows) != 1 else ''} to make room:"
        f"{shown}\n"
        "Those are no longer in effect and will not appear in learn_list. Tell the user "
        "which ones were dropped, so they can re-add any that should stay."
    )


def _swept_warning(d: dict[str, Any]) -> str:
    """The lessons an earlier save's background contradiction check removed, or ``""``.

    That check deletes after its save has answered, so the gateway hands each delete
    to this session's next lesson call once, as ``swept``. Filtered like
    ``superseded``: this crosses HTTP. ``swept_dropped`` counts removals the gateway
    could not keep the details of.
    """
    raw = d.get("swept")
    rows = [
        r
        for r in (raw if isinstance(raw, list) else [])
        if isinstance(r, dict)
        and isinstance(r.get("removed"), str)
        and isinstance(r.get("cause"), str)
    ]
    dropped = d.get("swept_dropped")
    if not isinstance(dropped, int) or isinstance(dropped, bool) or dropped < 1:
        dropped = 0
    if not rows and not dropped:
        return ""
    shown = "".join(f"\n  - {r['removed']}\n    (contradicted by: {r['cause']})" for r in rows)
    if dropped:
        shown += f"\n  - {dropped} more, whose details were not kept"
    total = len(rows) + dropped
    return (
        f"\n\nWARNING -- after an earlier save in this session, a background check REMOVED "
        f"{total} stored lesson{'s' if total != 1 else ''} judged to contradict the "
        f"rule that save stored:{shown}\n"
        "Those are no longer in effect and will not appear in learn_list. Tell the user "
        "which ones were removed and by which rule, so they can restore any that should stay."
    )


def learn_list(name: str, args: dict[str, Any]) -> str:
    # Forwarded only when the caller named them, so an absent pair keeps the
    # route's own default window and the response says what that window was.
    window = {
        k: args[k]
        for k in ("limit", "offset")
        if isinstance(args.get(k), int) and not isinstance(args.get(k), bool)
    }
    path = "/api/lessons" + ("?" + urlencode(window) if window else "")
    d = mcp_core._get(path)
    # Surface transport/auth failures instead of rendering them as "no
    # lessons". ``_get`` returns ``{"error": ...}`` on a non-2xx, which has
    # no ``lessons`` key — reporting that as an empty list told the agent its
    # memory was empty when the real cause was an HTTP 403 from a mismatched
    # gateway credential, and sent a debugging session after the wrong bug.
    err_val = d.get("error")
    if err_val:
        return f"Error: {err_val}"
    withheld = d.get("lessons_withheld")
    if withheld == "memory_reads_disabled":
        return "Memory reads are disabled for this session."
    if isinstance(withheld, str) and withheld:
        # Withheld for another cause (a memory provider that could not answer): the
        # lessons are still stored, so an empty page must not read as "none saved".
        return f"Error: the lessons could not be read ({withheld}). Try again later."
    swept = _swept_warning(d)
    lessons = d.get("lessons", [])
    lines = _window_header(d, len(lessons))
    if not lessons:
        return ("\n".join(lines) if lines else "No lessons saved.") + swept
    for le in lessons:
        withheld = (
            " [WITHHELD: volatile_session_fact]"
            if le.get("withheld_reason") == "volatile_session_fact"
            else ""
        )
        key = le.get("key")
        lines.append(
            f"[{le.get('category', '?')}] {le['rule']}{withheld}"
            f"{_applies_suffix(le)}{_scope_suffix(le)}{_source_suffix(le)}"
            # The id a memory.send card names this lesson by.
            + (f" (id {key})" if isinstance(key, str) and key else "")
        )
    text = "\n".join(lines) + swept
    budget = reply_limit() - _LIST_RENDER_ROOM
    # One lesson past an engine's own limit goes out whole: the dispatcher saves it.
    over = length(text) > reply_limit() and len(lessons) > 1 if limited() else len(text) > budget
    if over:
        # ``sanitize_response`` cuts the TAIL of a response over the cap, and
        # the header above is the head -- so a page that renders past the cap
        # would say "Showing N" and then lose rows the model never sees. Refuse
        # the page and name a limit that fits instead of shipping that claim.
        shown = len(lessons)
        fits = max(1, min(shown - 1, shown * budget // length(text)))
        return (
            f"This page of {shown} lessons renders to {len(text)} characters, past the "
            f"{reply_limit()}-character tool response cap, so none of it is shown. "
            f"Pass limit={fits} with the same offset to read it in parts.{swept}"
        )
    return text


# Rows are rendered whole, so a page must fit under the response cap with room
# for the header line; past this the page is refused rather than cut.
_LIST_RENDER_ROOM = 512


def _window_header(body: dict[str, Any], shown: int) -> list[str]:
    """The ``showing N of M`` line, or nothing when the body carries every lesson.

    The route is the only lesson surface that omits rows, and this tool renders
    its body verbatim -- so a store past the window showed the model a subset
    with nothing to say so, and the ``deduped`` outcome of ``learn_add`` sent it
    here to find a stored lesson that sat exactly outside the newest window.
    The line names the offset that reaches the next older page when one exists;
    otherwise it only states the count, since the rows not shown are the newer
    ones the caller skipped on purpose. Both the older count and the next offset
    advance by the window the store consumed (the body's ``limit``), not by the
    rows shown: the route drops a row whose stored JSON does not decode, so a
    page can come back short while the store still skipped ``limit`` rows for
    it, and counting by the shorter number would overstate the rest and re-read
    that tail. An older gateway that sends no ``total`` renders no line: it has
    nothing truthful to say about the rest.
    """
    total = body.get("total")
    if not isinstance(total, int) or isinstance(total, bool) or total <= shown:
        return []
    offset = _window_int(body.get("offset"), 0)
    step = _window_int(body.get("limit"), shown) or shown
    header = f"Showing {shown} of {total} lessons"
    older = total - offset - step
    if older > 0:
        header += f"; {older} older not shown -- pass offset={offset + step} to list them"
    return [header + "."]


def _window_int(value: Any, default: int) -> int:
    """``value`` when the body carries it as a real integer, else ``default``."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return default


def _applies_suffix(row: dict[str, Any]) -> str:
    """Mark a row filed as a past finding; render nothing for a standing rule.

    Only ``on_topic`` is marked, because it is the only tier that changes whether
    the row arrives: a standing rule and an untiered row are both injected every
    session, so marking one of those two and not the other would show a
    difference the injection path does not make. Rendering the common case bare
    is the same policy ``_scope_suffix`` uses for a global row.

    This exists because the overflow notices point the reader HERE. A rule the
    model misfiled as a finding stops arriving on unrelated sessions, and without
    this marker the listing the notice recommends is the one place that cannot
    show why -- leaving re-tiering (``learn_update``) impossible to even
    diagnose.
    """
    if row.get("applies") == "on_topic":
        return " (applies: on_topic)"
    return ""


def _source_suffix(row: dict[str, Any]) -> str:
    """Render where the row came from, so a deliberately saved lesson reads apart from an extracted one.

    ``user_explicit`` is a lesson saved on purpose (``learn_add``, the dashboard
    or the CLI); ``consolidation`` is one the extractor inferred from chat
    history. An absent or blank key (a store that records no origin, or an older
    gateway) renders nothing.
    """
    source = row.get("source")
    if isinstance(source, str) and source.strip():
        return f" (source: {source.strip()})"
    return ""


def _scope_suffix(row: dict[str, Any]) -> str:
    """Render the row's ``repo_scope`` so same-rule rows in two scopes read apart.

    A lesson's identity is ``(rule, repo_scope)``, and ``learn_remove`` below
    takes that scope as its selector -- so a list that hid it showed two
    distinct lessons as one duplicated line and gave the model nothing to pass.
    Mirrors the route's per-row selector: a fragment names that scope, ``""``
    is the global row (rendered bare, the common case), and ``null`` marks a
    stored scope the store cannot use -- only the unselective remove reaches
    such a row, which is worth saying where the model decides what to send.
    An absent key (an older gateway) renders nothing.

    The JSONL tier is the second half of the selector: the list is a union of
    the global file and the active workspace's, and ``learn_remove`` defaults
    to the global file, so a row read from a workspace file says so --
    ``(workspace: NAME)`` -- and the model passes ``scope``/``workspace``
    back. Global-file rows and vector rows render nothing for it.
    """
    parts = []
    if "repo_scope" in row:
        scope = row["repo_scope"]
        if scope is None:
            parts.append(" (scope: unusable)")
        elif isinstance(scope, str) and scope:
            parts.append(f" (scope: {scope})")
    workspace = row.get("workspace")
    if row.get("scope") == "workspace" and isinstance(workspace, str) and workspace:
        parts.append(f" (workspace: {workspace})")
    return "".join(parts)


def learn_remove(name: str, args: dict[str, Any]) -> str:
    query = args["query"]
    payload: dict[str, Any] = {"rule": query}
    # Forward the scope discriminator only when the caller supplied a string.
    # An absent key leaves scope out of the match (delete every scope); a
    # present string -- INCLUDING an empty one, which targets the unscoped/
    # global rows -- makes the delete scope-selective. A JSON null arrives here
    # as None after schema validation and is treated as absent rather than
    # coerced: coercing it to "" would silently turn "no selector" into
    # "delete the global rows". The route distinguishes presence the same way,
    # so a bare rule still deletes across scopes and no existing caller changes.
    rs = args.get("repo_scope")
    if isinstance(rs, str):
        payload["repo_scope"] = rs
    # The JSONL tier, forwarded as ``learn_list`` reported it. The route picks
    # the file from these and defaults to the global one, so a row listed with
    # "(workspace: NAME)" is reachable only when both ride along; forwarded
    # only when the caller named them, so an absent pair keeps today's default.
    tier_scope = args.get("scope")
    workspace = args.get("workspace")
    # The pair is validated together before anything is sent: a workspace-tier
    # delete with no name would land on whichever file the route picks by
    # default, and a name without the tier would be ignored -- either way a
    # row the caller never pointed at. Nothing is deleted on a refused pair.
    if tier_scope == "workspace" and not workspace:
        return (
            "No lessons were removed: scope='workspace' needs the workspace name "
            "from the row's '(workspace: NAME)' marker in learn_list."
        )
    if workspace and tier_scope != "workspace":
        return (
            "No lessons were removed: 'workspace' is only meaningful together with "
            "scope='workspace'."
        )
    if tier_scope == "workspace" and workspace == "default":
        return (
            "No lessons were removed: 'default' is the global lessons file, which "
            "learn_list shows without a '(workspace: ...)' marker; omit scope to "
            "target it."
        )
    for key, value in (("scope", tier_scope), ("workspace", workspace)):
        if isinstance(value, str) and value:
            payload[key] = value
    # Forwarded only when set, so a call without it sends today's body.
    keep_one = args.get("keep_one") is True
    if keep_one:
        payload["keep_one"] = True
    d = mcp_core._delete("/api/lessons", payload)
    err_val = d.get("error")
    if err_val:
        # Same session-scope mapping as ``learn_add``, but dispatched on the
        # machine-readable ``code`` the delete route emits (and ``_delete``
        # preserves) rather than the error wording, so a rephrased message
        # cannot break the mapping. Make explicit that NOTHING was deleted, so
        # a remove-then-re-add consolidation knows it failed closed at step
        # one instead of assuming the destructive half went through.
        if d.get("code") == "unknown_session":
            return (
                "No lessons were removed: this session is not recognised "
                "by the gateway (no active slot, restricted key, or "
                "persisted history found for this session key). Retry "
                "from an established session (dashboard tab or Slack "
                "thread), or use `kirocrew learn remove` from a shell."
            )
        # The same 400 the create route emits when this process resolved no
        # session key; answered like ``learn_add`` so the two lesson writers
        # describe one condition in one voice.
        if d.get("code") == "missing_session_key":
            return (
                "No lessons were removed: learn_remove requires an established session"
                + mcp_core.strict_identity_diagnosis()
            )
        return f"Error: {err_val}"
    # The route answers ``ok: false`` when no row matched. Reporting that as a
    # removal would tell a remove-then-re-add consolidation its old lesson is
    # gone while it is still injected. A reply without the key reads as removed.
    if d.get("ok") is False:
        reason = d.get("reason")
        if isinstance(reason, str) and reason:
            # The store could not run the match (a memory provider that did not answer,
            # or more lessons than one scan reads), so whether anything matches is unknown.
            return f"No lessons were removed: the lesson store could not do it ({reason})."
        if keep_one:
            return f"No lessons were removed: no extra copies match: {query}"
        return f"No lessons were removed: nothing matches: {query}"
    if keep_one:
        return f"Removed extra copies of lessons matching: {query} (one of each kept)"
    return f"Removed lessons matching: {query}"


# What ``learn_update`` answers for each ``PATCH /api/lessons`` outcome.
_UPDATE_REPLIES = {
    "updated": "Lesson now applies {applies}: {rule}",
    "unchanged": "Lesson already applies {applies}; nothing changed.",
    "not_found": "No lesson was changed: no saved lesson has exactly this text.",
    "ambiguous": (
        "No lesson was changed: more than one lesson has this text. Pass its "
        "repo_scope (an empty string for the unscoped one); if they share a scope, "
        "remove the extra copy with learn_remove first."
    ),
    "conflict": (
        "No lesson was changed: it no longer applies {current}. Read it again with learn_list."
    ),
    "refused": "No lesson was changed: the memory store refused the new value.",
    "unsupported": (
        "No lesson was changed: this memory store cannot change a tier in place; "
        "use learn_remove and learn_add."
    ),
}


def learn_update(name: str, args: dict[str, Any]) -> str:
    # Governed like learn_add: the tier decides which sessions are given the lesson.
    _gov_mem = mcp_core._vet_memory_writes_governance(
        mcp_core._resolve_session_key(), "learn_update"
    )
    if _gov_mem:
        return f"Error: {_gov_mem}"
    payload = {
        k: args[k]
        for k in ("rule", "repo_scope", "current", "applies")
        if isinstance(args.get(k), str)
    }
    d = mcp_core._patch("/api/lessons", payload)
    err_val = d.get("error")
    if err_val:
        if d.get("code") == "missing_session_key":
            return (
                "No lesson was changed: learn_update requires an established session"
                + mcp_core.strict_identity_diagnosis()
            )
        return f"No lesson was changed: {err_val}"
    reason = d.get("reason")
    if d.get("outcome") == "unsupported" and reason in ("provider_unavailable", "too_many_lessons"):
        # The route names why it could not run the change: say that, not the in-place
        # tier text, which is true only of a store that cannot re-tier.
        return f"No lesson was changed: the lesson store could not do it ({reason})."
    reply = _UPDATE_REPLIES.get(str(d.get("outcome")), "No lesson was changed.")
    return reply.format(**payload)


#: What ``pinned_memory`` answers for each refusal the route names.
_PIN_REFUSALS = {
    "off": "Pinned memory is off (memory.pinned_memory).",
    "restricted_session": "Pinned memory cannot be changed in this session mode.",
    "shared_conversation": "{detail}",
    "external_message_turn": (
        "A message from outside Kiro Crew started this turn, and nothing from such a turn is "
        "saved to memory."
    ),
    "unsupported_chat": (
        "Pinned memory is not available in this chat: it works in ordinary chats and "
        "bot chats, not in scheduled or other automated sessions. Use an ordinary chat."
    ),
    "channel_chat": (
        "Pinned memory is not available in a chat connected to Slack or another channel. "
        "Use an ordinary chat."
    ),
    "binding_unknown": (
        "Nothing changed: this chat's memory store cannot be confirmed, so pinned memory "
        "is not available here. Use an ordinary chat."
    ),
    "no_identity": (
        "Nothing pinned: this memory store is too old to keep pins. Use an ordinary chat."
    ),
    "store_unavailable": "Nothing changed: this chat's memory store is not available right now.",
    "store_changed": (
        "Nothing changed: the pins were taken while this chat used another memory store. "
        "Unpin them first: op=list shows their kind and id."
    ),
    "store_mismatch": (
        "Nothing changed: this chat's saved memory binding and its session disagree on "
        "which memory it uses, so pinned memory is not available here. Pins already "
        "listed can still be unpinned."
    ),
    "provider_memory": (
        "Pinned memory is not available in this chat: another memory provider serves " "its memory."
    ),
    "no_transcript": (
        "Nothing changed: this chat has no saved transcript that can keep pins (none yet, "
        "or one in an old format). Use an ordinary chat."
    ),
    "not_in_bot_memory": (
        "Nothing pinned: that memory is not in this bot's memory. If it is a Global "
        "memory, copy it into this bot's memory first, then pin the copy."
    ),
    "already_pinned": "That memory is already pinned.",
    "pins_full": (
        "Nothing pinned: this chat holds as many pins as its saved transcript can keep. "
        "Unpin the ones it no longer needs first (op=list shows them, op=unpin removes one)."
    ),
    "not_live": (
        "Nothing pinned: no memory with that kind and id is live in this chat's memory. "
        "Use the id the Memory page or memory_recall shows."
    ),
    "not_pinned": "That memory is not pinned. List the pins with op=list.",
    "not_your_worker": (
        "Refused: chat must be a chat this chat started with session_create, using the "
        "same memory."
    ),
    "pinned_by_starter": (
        "Refused: the chat that started this one pinned that memory. Only that chat can "
        "unpin it, or you on a turn the person sent asking you to."
    ),
    "not_saved": (
        "Nothing changed: the chat's saved transcript could not be updated (it may have "
        "been deleted, or another change landed first). Try again."
    ),
    "writes_off": "Nothing saved or pinned: persistent memory writes are turned off.",
    "already_saved": (
        "Nothing saved or pinned: a memory like this one already exists. Find its id "
        "with memory_recall, then pin it with op=pin."
    ),
    "not_remembered": "Nothing pinned: the memory store did not save it ({detail}).",
    "saved_not_pinned": (
        "Saved as {kind} {id}, but not pinned ({detail}). It is in memory now; pin it "
        "later with op=pin, or remove it if it was only meant for this chat."
    ),
}


def _pin_answer(op: Any, d: dict[str, Any]) -> str:
    """The tool's text for one route answer *d* to *op*."""
    if not isinstance(d, dict):
        return "Error: the gateway did not answer."
    if d.get("error"):
        return f"Error: {d['error']}"
    if d.get("ok") is not True:
        reason = str(d.get("reason") or "")
        if op == "remember_and_pin" and reason == "restricted_session":
            # The route refuses the save with the code a temporary chat gets for every
            # op, but an incognito chat still pins and unpins existing memories.
            return "Nothing saved or pinned: this chat's session mode saves no new memories."
        text = _PIN_REFUSALS.get(reason, f"Refused: {reason or 'unknown reason'}")
        return text.format(
            detail=str(d.get("detail") or "refused"),
            kind=str(d.get("kind") or ""),
            id=str(d.get("id") or ""),
        )
    if op == "list":
        rows = d.get("pins") or []
        listed = (
            "\n".join(
                f"[{row.get('kind')} {row.get('id')}] "
                + (str(row.get("text") or "") if row.get("live") else "(no longer live)")
                for row in rows
            )
            if rows
            else "Nothing is pinned in this chat."
        )
        upkeep = _upkeep_lines(d.get("upkeep"))
        return listed + ("\n\n" + upkeep if upkeep else "")
    if d.get("outcome") == "pinned":
        before = "Already saved, so nothing new was saved. " if d.get("existing") else ""
        after = (
            " Your pins on that chat no longer all fit what one block sends; unpin the "
            "ones it no longer needs."
            if d.get("fits") is False
            else ""
        )
        return f"{before}Pinned {d.get('kind')} {d.get('id')}.{after}"
    return "Unpinned."


def _lesson_rule_max() -> int:
    """The longest rule the lessons route accepts, read from its own schema."""
    from kiro_crew.validation import LEARN_ADD_SCHEMA

    return next(f.max_len for f in LEARN_ADD_SCHEMA.fields if f.name == "rule")


def _upkeep_lines(upkeep: Any) -> str:
    """The ``list`` answer's upkeep part: the block's size against what one block sends."""
    if not isinstance(upkeep, dict):
        return ""
    chars, total = upkeep.get("chars"), upkeep.get("total")
    if isinstance(chars, int) and isinstance(total, int) and total:
        return f"Block: {chars:,} of {total:,} characters ({chars * 100 // total}%)."
    return ""


def _remember_lesson_and_pin(sk: str, content: str) -> str:
    """Save *content* as a lesson through the lessons route, then pin the lesson it landed on.

    The pin route checks every refusal first (``ready``), so nothing is written when the
    pin would be refused. The caller checked the memory-writes governance, as
    ``learn_add`` checks it.
    """
    body = {"op": "remember_and_pin", "kind": "directive", "content": content}
    ready = mcp_core._post("/api/pinned-memory", body, session_key=sk)
    if not isinstance(ready, dict) or ready.get("outcome") != "ready":
        return _pin_answer("remember_and_pin", ready)
    lesson = {"rule": content, "scope": "global", "pin_follows": True}
    saved = mcp_core._post("/api/lessons", lesson, session_key=sk)
    if not isinstance(saved, dict):
        return "Nothing pinned: the gateway did not confirm whether the lesson was saved."
    lost = _replaced_note(saved) + _evicted_warning(saved) + _swept_warning(saved)
    if saved.get("transport_error"):
        return (
            "Nothing pinned: the lesson may still be saved. Check learn_list before retrying."
            + lost
        )
    if saved.get("error"):
        return f"Nothing pinned: the lesson was not saved ({saved['error']})." + lost
    if saved.get("outcome") == "deduped":
        raw_winner = saved.get("winner")
        winner = raw_winner.strip() if isinstance(raw_winner, str) else ""
        # Deduplication matches on text, so the kept lesson can say the opposite
        # of the submission: name it as the one kept, never as one that covers it.
        winner_line = f"\nThe stored lesson that was kept: {winner}" if winner else ""
        return (
            "Nothing pinned: deduplication declined the save and kept an existing"
            " stored lesson, so nothing was saved."
            f"{winner_line}{lost}"
        )
    if saved.get("ok") is not True:
        return (
            f"Nothing pinned: the lesson was not saved ({saved.get('outcome') or 'refused'})."
            + lost
        )
    key = saved.get("key")
    if not isinstance(key, str) or not key:
        # The lessons file has no record id to pin.
        return (
            "Saved as a lesson, but it cannot be pinned: this memory keeps lessons in a "
            "file with no id to pin." + lost
        )
    d = mcp_core._post(
        "/api/pinned-memory", {"op": "pin", "kind": "directive", "id": key}, session_key=sk
    )
    if saved.get("outcome") == "unchanged":
        # The store already held this exact rule and the key is that row's: nothing was
        # written, so the pin's own answer (already pinned, no room) is told as it is,
        # never as a fresh save to remove.
        if isinstance(d, dict) and d.get("ok") is True:
            return _pin_answer("pin", {**d, "existing": True}) + lost
        return f"Already saved as directive {key}, so nothing new was saved. " + (
            _pin_answer("pin", d) + lost
        )
    if not isinstance(d, dict) or d.get("ok") is not True:
        # The lesson is saved whatever this answer is, so its key is never lost to an
        # error from the pin request.
        failed = d if isinstance(d, dict) else {}
        detail = str(failed.get("reason") or failed.get("error") or "the gateway did not answer")
        d = {
            "ok": False,
            "reason": "saved_not_pinned",
            "kind": "directive",
            "id": key,
            "detail": detail,
        }
    return _pin_answer("pin", d) + lost


def _replaced_note(saved: dict[str, Any]) -> str:
    """The lessons the save removed, named in full, as ``learn_add`` names them."""
    raw = saved.get("superseded")
    dropped = [x for x in raw if isinstance(x, str) and x.strip()] if isinstance(raw, list) else []
    if not dropped:
        return ""
    shown = "".join(f"\n  - {x}" for x in dropped)
    return (
        f"\n\nWARNING -- saving this lesson REMOVED {len(dropped)} stored "
        f"lesson{'s' if len(dropped) != 1 else ''} it contains or overlaps:{shown}\n"
        "Tell the user which ones were dropped."
    )


def pinned_memory(name: str, args: dict[str, Any]) -> str:
    sk, err = mcp_core.require_strict_session_key(
        "Refused: this session's identity could not be verified strictly, so its "
        "pinned memory cannot be read or changed. Sub-agents have none of their own."
    )
    if err:
        return err
    op = args.get("op")
    if "chat" in args and op == "remember_and_pin":
        # Refused before any save: the content would land in this chat, not the other.
        return (
            "Error: remember_and_pin does not take chat. Save the memory in this chat, "
            "then pin it on the other chat with op=pin."
        )
    if op == "remember_and_pin":
        _gov_mem = mcp_core._vet_memory_writes_governance(sk, "pinned_memory")
        if _gov_mem:
            return f"Error: {_gov_mem}"
        if args.get("kind") == "directive":
            content = _strip_wrapper_tags(args.get("content", ""))
            if not content:
                return "Error: content is required"
            rule_max = _lesson_rule_max()
            if not rule_max or len(content) <= rule_max:
                return _remember_lesson_and_pin(sk, content)
            # A lesson rule is kept short because lessons reach every chat's
            # context; a pin is sent whole to this chat only, so a longer
            # directive is saved as a fact and pinned instead of refused.
            body = {"op": "remember_and_pin", "kind": "fact", "content": content}
            d = mcp_core._post("/api/pinned-memory", body, session_key=sk)
            answer = _pin_answer(op, d)
            # A refusal's text can also begin "Pinned memory ...", and nothing was
            # saved then, so the route's own answer must say it took the save.
            if answer.startswith("Pinned") and isinstance(d, dict) and d.get("ok") is True:
                return (
                    f"Saved as a fact, because it is longer than the {rule_max} "
                    f"characters a lesson holds. {answer}"
                )
            return answer
    payload = {k: args[k] for k in ("op", "kind", "id", "content", "chat") if k in args}
    return _pin_answer(op, mcp_core._post("/api/pinned-memory", payload, session_key=sk))


def memory_rate(name: str, args: dict[str, Any]) -> str:
    """One verdict on one memory the agent used (RFC rfc-recall-reinforces, section 2).

    A rating is a memory write: refused, storing nothing, wherever ``learn_add`` is.
    """
    sk, err = mcp_core.require_strict_session_key(
        "Error: memory_rate requires an established session"
    )
    if err:
        return err
    gov = mcp_core._vet_memory_writes_governance(sk, "memory_rate")
    if gov:
        return f"Error: {gov}"
    body = {k: args[k] for k in ("id", "verdict", "replaced_by") if isinstance(args.get(k), str)}
    d = mcp_core._post("/api/memory/rate", body, session_key=sk)
    if not isinstance(d, dict):
        return "Error: the gateway did not answer."
    if d.get("error"):
        if d.get("transport_error"):
            return (
                f"Error: {d['error']}. The rating may still have been written; do not "
                "send it again today."
            )
        return f"Error: {d['error']}"
    outcome = d.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        return "Error: the gateway did not say what happened."
    pointer = d.get("replaced_by")
    if isinstance(pointer, str) and pointer:
        return f"{outcome}; replaced_by: {pointer}"
    return outcome


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "memory_recall": memory_recall,
    "memory_rate": memory_rate,
    "learn_add": learn_add,
    "learn_list": learn_list,
    "learn_remove": learn_remove,
    "learn_update": learn_update,
    "pinned_memory": pinned_memory,
}
