"""Transcript replay and recall projection: rows in, prompt text out.

The context builder reads a session's own transcript in :mod:`kiro_crew.context`
(the transcript-plumbing reads stay there) and hands the rows here. This module
owns what those rows become: the per-role row quotas, the delivery-identity merge
of a disk snapshot with the live window, the tail-heavy replay budget, the
thread-history fallback, and the cancelled- and interrupted-turn restores. It never
opens a log and never redacts; the caller applies redaction to what it returns.

New replay, recall and turn-restore projections belong here.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from collections.abc import Set as AbstractSet

from kiro_crew.context_assembly import budget as _budgets

# The conversation roles of a transcript. "inject" is included so cron results and
# /note breadcrumbs survive a session boundary and can still be recalled.
RECALL_ROLES: frozenset[str] = frozenset({"user", "assistant", "inject"})

# A sub-agent report and a monitor or AutoNudge wake: each opens a turn the reply
# after it answers.
_WAKE_ROLES = frozenset({"subagent", "nudge"})

# The roles a session replay and its thread-history fallback carry, and an agent's
# own read of a chat (its session history, a crew read, a history search excerpt, a
# memory's turns): the recall roles, plus each wake that opened a turn
# (``_opens_wake_turn``; a steered one is left out, ``is_steered_wake``).
REPLAY_ROLES: frozenset[str] = RECALL_ROLES | _WAKE_ROLES


# Strip Mode Identity blocks from injected context so cross-tab or history
# content from a different mode doesn't override the current prompt's identity.
_MODE_IDENTITY_RE = re.compile(r"## 🔒 Mode Identity.*?(?=\n## |\Z)", re.DOTALL)


_STOP_EVENT_CAP = 3  # max recent stop events to inject into LLM context
_STOP_EVENT_RESOLVED_STATES = frozenset({"stopped", "stop_failed_reset", "force_stopped"})


# Regex patterns for noise compression in assistant messages
_CODE_BLOCK_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_JSON_BLOB_RE = re.compile(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", re.DOTALL)


def _compress_assistant_message(text: str) -> str:
    """Reduce low-signal noise from assistant messages on the fallback path.

    Code blocks over 2K chars are replaced with a head/tail excerpt that
    preserves function signatures, imports, and structure.  JSON blobs
    over 1K chars are replaced with a truncation marker.
    """

    def _replace_code_block(m: re.Match[str]) -> str:
        body = m.group(1)
        if len(body) <= 2000:
            return m.group(0)
        lines = body.strip().splitlines()
        if len(lines) > 15:
            kept = lines[:10] + [f"  ... ({len(lines) - 15} lines omitted)"] + lines[-5:]
        else:
            truncated_body = body[:2000]
            kept = truncated_body.splitlines()
            kept.append(f"  ... ({len(body) - 2000} chars truncated)")
        lang_line = m.group(0).split("\n", 1)[0]  # ```lang
        return lang_line + "\n" + "\n".join(kept) + "\n```"

    result = _CODE_BLOCK_RE.sub(_replace_code_block, text)

    def _replace_json(m: re.Match[str]) -> str:
        if len(m.group(0)) <= 1000:
            return m.group(0)
        return "[tool output truncated]"

    result = _JSON_BLOB_RE.sub(_replace_json, result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result


# Roles that OPEN a turn in a dashboard transcript: the row an interrupted turn
# was answering. An ``inject`` row opens one only when its ``meta.injectKind`` is
# in the caller's *opener_inject_kinds* (a cron delivery, an app message, a
# synthesis); every other row between the opener and the resume -- tool cards,
# error and notice rows, a recovery inject such as an earlier Resume press -- is
# walked past.
_TURN_OPENER_ROLES = frozenset({"user", "nudge", "subagent"})

# Prefix that marks a mid-turn steer inside a restored turn's partial output.
_STEER_LABEL = "[Steered mid-turn]"

# The ``meta.steerState`` of a steer the turn never took: its teardown moved it to
# the queue, where it runs as its own turn (``STEER_STATE_REQUEUED`` in the
# dashboard's chat delivery). Spelled here because this layer does not import the
# dashboard; a test pins the two together.
_STEER_STATE_REQUEUED = "requeued"
# The ``meta.steerState`` of a steer the person took back before the turn read it
# (``STEER_STATE_RETRACTED``, same reason for the spelling): it never reached the
# turn either.
_STEER_STATE_RETRACTED = "retracted"
# The ``meta.steerState`` of a requeued steer whose own turn has since written its
# own row with the same text (``STEER_STATE_SUPERSEDED``, same reason for the
# spelling): the text ran as that turn, not as a redirect of this one.
_STEER_STATE_SUPERSEDED = "superseded"
_STEER_STATES_NOT_TAKEN = frozenset(
    {_STEER_STATE_REQUEUED, _STEER_STATE_RETRACTED, _STEER_STATE_SUPERSEDED}
)

# The ``meta.injectKind`` values of an ``inject`` row that continues the turn above
# it rather than opening one: a recovery (a Resume press, an automatic retry) and a
# replay of the user's own words (``_TURN_CONTINUING_INJECT_KINDS`` in the
# dashboard's transcript rows; same reason for the spelling, and a test pins them).
_CONTINUING_INJECT_KINDS = frozenset({"recovery", "user_replay"})


def _is_steer_row(row: dict) -> bool:
    """Whether *row* is a mid-turn steer: a ``user`` row whose ``meta.steer`` is True,
    or a wake row with it (a monitor loop's wake or a sub-agent's result steered
    into the turn, :func:`is_steered_wake`).

    A steer is delivered into a turn that is already running, so it never opens a
    turn even though its role is one that otherwise does.
    """
    meta = row.get("meta")
    return (
        row.get("role") in ("user", *_WAKE_ROLES)
        and isinstance(meta, dict)
        and meta.get("steer") is True
    )


def _opens_wake_turn(row: dict) -> bool:
    """Whether *row* is a monitor or AutoNudge wake (``nudge``) or a drained
    sub-agent result (``subagent``) that opened a turn with no ``user`` row.

    A wake steered into a running turn carries ``meta.steer`` and opens none. The
    replay, the session summary, regenerate and transfer all read openers here.
    """
    return row.get("role") in _WAKE_ROLES and not is_steered_wake(row)


def is_conversation_row(row: dict) -> bool:
    """Whether *row* takes a slot of the replay's conversation quota."""
    from kiro_crew.session_compaction_methods import is_rotation_notice

    if _is_steer_row(row) and row["meta"].get("steerState") == _STEER_STATE_RETRACTED:
        return False
    if is_rotation_notice(row):
        return False
    role = row.get("role")
    return role != "inject" and (role in RECALL_ROLES or _opens_wake_turn(row))


def is_steered_wake(row: dict) -> bool:
    """Whether *row* is a sub-agent report or a wake steered into a running turn
    (``meta.steer``). It opened no turn, so a read of a chat's ``REPLAY_ROLES`` rows
    leaves it out.
    """
    meta = row.get("meta")
    return row.get("role") in _WAKE_ROLES and isinstance(meta, dict) and meta.get("steer") is True


def _interrupted_opener_kind(row: dict) -> str:
    """A short name for the automated delivery that opened an interrupted turn."""
    role = row.get("role")
    if role == "nudge":
        return "a monitor loop cycle"
    if role == "subagent":
        return "a sub-agent completion"
    meta = row.get("meta")
    kind = meta.get("injectKind") if isinstance(meta, dict) else None
    return {
        "cron": "a scheduled job",
        "mcp_app": "an app message",
        "resource": "a resource subscription wake",
        "webhook": "a webhook message",
        "synthesis": "a sub-agent synthesis",
    }.get(kind if isinstance(kind, str) else "", "an automated message")


def _partial_turn_output(rows: list[dict], *, user_cap: int, assist_cap: int) -> str:
    """The partial output of an unfinished turn: its assistant text and the steers it took.

    *rows* are the rows after the one that opened the turn, in order. Both
    restores (Resume and Stop) read the partial output through this one rule, so
    the cap and a requeued steer are handled the same way in each. A system notice
    the gateway wrote into the turn (``system_notice_kinds.is_system_notice``) has
    the ``assistant`` role but is not the model's text: it is left out and spends
    none of the cap.
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.system_notice_kinds import is_system_notice

    if runtime_fabric_on():
        from kiro_crew import cut_answer_fabric  # noqa: PLC0415 -- on only

        rows = cut_answer_fabric.keep_end_of_turn(rows, assist_cap)
    # *assist_cap* bounds the assistant text alone, measured as if its chunks were
    # joined on their own, so a turn with no steer is cut exactly where it always
    # was. A steer line never spends that budget: a redirect the user sent after a
    # long stream is the line the model most needs, and a head cut would drop it.
    assistant_parts: list[str] = []
    assist_used = 0
    assist_full = False
    last_assist = -1
    for m in rows:
        text = str(m.get("content") or "").strip()
        if not text:
            continue
        if m.get("role") == "assistant":
            meta = m.get("meta")
            kind = meta.get("kind") if isinstance(meta, dict) else None
            # Only a string kind names a notice. The transcript is a file anyone can
            # hand-edit, and a kind of another type (a list, a dict) cannot be hashed
            # for the lookup: such a row is the turn's own text, not a failed restore.
            if assist_full or (isinstance(kind, str) and is_system_notice(m.get("role"), meta)):
                continue
            start = assist_used + (1 if last_assist >= 0 else 0)
            if start + len(text) <= assist_cap:
                assistant_parts.append(text)
                assist_used = start + len(text)
                last_assist = len(assistant_parts) - 1
                continue
            assist_full = True
            keep = assist_cap - start
            if keep >= 0:
                assistant_parts.append(text[:keep] + "… [truncated]")
            else:
                # The cap fell on the separator itself: the kept text ends with the
                # previous chunk, so the marker closes that chunk.
                assistant_parts[last_assist] += "… [truncated]"
        elif _is_steer_row(m) and m["meta"].get("steerState") not in _STEER_STATES_NOT_TAKEN:
            # A requeued steer did not redirect this turn: it waits in the queue as
            # its own turn, or the user dismissed it. Carrying it would have the
            # model act on it here and again when it drains. A taken-back steer
            # never reached the turn at all.
            if len(text) > user_cap:
                text = text[:user_cap] + "… [truncated]"
            assistant_parts.append(f"{_STEER_LABEL} {text}")
    return "\n".join(assistant_parts)


def opens_turn(row: dict, opener_inject_kinds: AbstractSet[str]) -> bool:
    """Whether *row* opened a turn: a request, or an automated delivery of one of the kinds."""
    if row.get("role") == "inject":
        meta = row.get("meta")
        return isinstance(meta, dict) and meta.get("injectKind") in opener_inject_kinds
    return row.get("role") in _TURN_OPENER_ROLES and not _is_steer_row(row)


def build_interrupted_turn_preamble(
    messages: list[dict],
    current: dict | None = None,
    *,
    opener_inject_kinds: AbstractSet[str] = frozenset(),
    user_cap: int = 8000,
    assist_cap: int = 4000,
) -> str:
    """Restore the interrupted turn for a backend that natively resumed without it.

    kiro-cli appends a prompt to its session log only once the model has
    answered it. When the process serving a turn dies mid-answer -- a gateway
    restart, a crash, a recycled runtime -- that turn's request is never written,
    so ``session/load`` brings the conversation back WITHOUT it. A resumed
    session gets no Kiro Crew replay (the native history is trusted to be
    complete), so a Resume pressed on that turn reaches the model as a bare
    "finish the user's most recent request" with the request missing: the model
    answers the turn before it, or reports there is nothing to continue.

    *messages* is the slot's transcript window, which still holds the turn (the
    turn-in-flight marker restores its opener after a restart). Walk back from
    *current* -- the resume row this turn is running, excluded -- to the row that
    opened the interrupted turn, collecting the assistant text it had streamed.
    A mid-turn steer (:func:`_is_steer_row`) is walked past rather than taken as
    the opener, and is carried in the partial output, in the order it was sent,
    under ``[Steered mid-turn]`` -- unless its ``steerState`` is ``requeued`` or
    ``superseded``, which means the turn never took it and it runs as its own turn,
    or ``retracted``, which means the person took it back before the turn read it.
    Returns "" when no opener is found. The caller mints the result AFTER the
    prompt's egress scrub (its markers are in ``_STRUCTURAL_MARKER_RES``); the
    payload is scrubbed here instead.
    """
    end = len(messages)
    if current is not None:
        for i in range(len(messages) - 1, -1, -1):
            if messages[i] is current:
                end = i
                break
    opener_idx = -1
    for i in range(end - 1, -1, -1):
        if opens_turn(messages[i], opener_inject_kinds):
            opener_idx = i
            break
    if opener_idx < 0:
        return ""
    user_text = str(messages[opener_idx].get("content") or "").strip()
    if not user_text:
        return ""
    assistant_text = _partial_turn_output(
        messages[opener_idx + 1 : end], user_cap=user_cap, assist_cap=assist_cap
    )
    if len(user_text) > user_cap:
        user_text = user_text[:user_cap] + "… [truncated]"
    # The frame is minted outside the prompt's egress scrub, so its payload is
    # scrubbed here: a transcript row must not carry a structural marker past it.
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    # A person's own request keeps the code it holds, as it did on its first send.
    typed = messages[opener_idx].get("role") == "user"
    user_text = ctx._neutralize_structural_markers(user_text, typed=typed)
    assistant_text = ctx._neutralize_structural_markers(assistant_text)
    # Only a ``user`` row is the person's own words. Every other opener is an
    # automated delivery (a monitor loop's cycle, a sub-agent's completion, a
    # cron/app/synthesis inject) and must not be framed as something the user
    # typed -- see docs/system-specs/common/injected-messages.md.
    opener = messages[opener_idx]
    if opener.get("role") == "user":
        whose = "It is the user's most recent request"
        heading = "Interrupted request"
    else:
        whose = (
            f"It is an automated delivery ({_interrupted_opener_kind(opener)}), not "
            "something the user typed, and it is the work"
        )
        heading = "Interrupted automated delivery"
    lines = [
        "[INTERRUPTED TURN — context restore]",
        "The turn below was cut off when the agent process serving this "
        "conversation stopped, so the restored conversation may not include it. "
        f"{whose}, the one you are being asked to carry on with. Tool calls it "
        "made may already have taken effect.",
        "",
        f"{heading}:\n{user_text}",
    ]
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew import cut_answer_fabric  # noqa: PLC0415 -- on only

        lines += cut_answer_fabric.already_shown(messages[opener_idx + 1 : end])
    if assistant_text:
        lines += ["", f"Partial response before the interruption:\n{assistant_text}"]
    lines.append("[END INTERRUPTED TURN]")
    return "\n".join(lines)


# ── Provider-Agnostic Session Replay ──


_REPLAY_BUDGET_CHARS = (
    80_000  # 80K chars ≈ 20K tokens — fits alongside system context in 200K window
)

# Per-row ceiling for ``inject`` content inside a replay. Conversation rows are
# uncapped here: they are the signal the replay exists to carry. An inject row
# only has to say that a cron ran or a note was left, so a breadcrumb is enough,
# and without a ceiling one chatty producer spends the whole tail-heavy budget on
# itself and evicts real history. Sized above the p75 real inject row so typical
# breadcrumbs pass through whole and only the outsized dumps are clipped.
_REPLAY_INJECT_CAP_CHARS = 2_000

# Share of the replay budget ``inject`` rows may spend between them. Conversation
# keeps the rest, which the per-row ceiling above cannot guarantee: it clips one
# row's content while leaving the total unbounded, so a tail of capped inject rows
# could spend the whole budget and leave no room for a single user turn.
_REPLAY_INJECT_BUDGET_DIVISOR = 4

# Row quota for ``inject`` rows, kept SEPARATE from the conversation quota because
# the row bound is applied by the query before any budgeting runs. Derived from the
# share above: at the per-row ceiling this many rows exactly fill it, so admitting
# more could never surface additional content.
_REPLAY_INJECT_MAX_ROWS = (
    _REPLAY_BUDGET_CHARS // _REPLAY_INJECT_BUDGET_DIVISOR
) // _REPLAY_INJECT_CAP_CHARS

_REPLAY_CONVERSATION_MAX_ROWS = 500

#: ``meta.notice`` on a conductor context cap notice row. A trim writes none
#: (``dashboard/chat_turn/context_cap.py``), but a transcript may still hold one, and
#: no replay carries it: the trimmed session learns of its trim from its seed.
CONTEXT_CAP_NOTICE = "context_cap"


def is_context_cap_notice(row: dict) -> bool:
    """Whether *row* is the conductor context cap's notice row."""
    meta = row.get("meta")
    return isinstance(meta, dict) and meta.get("notice") == CONTEXT_CAP_NOTICE


# Appended where the replay cuts a row's content short.
_TRUNCATED_MARK = "…[truncated]"


def _replay_identity(row: dict) -> tuple | None:
    """Delivery identity, never a global text-equality deduplication key."""
    meta = row.get("meta")
    if not isinstance(meta, dict):
        meta = {}
    for field in ("mid", "sendId"):
        value = meta.get(field)
        if isinstance(value, str) and value:
            return (field, value, row.get("role"))
    ts = row.get("ts")
    if ts:
        return ("legacy", ts, row.get("role"), row.get("content"))
    return None


def _merge_replay_rows(
    disk: list[dict],
    pending: list[dict],
    current: dict | None,
    excluded: list[dict] | None = None,
) -> list[dict]:
    """Reconcile one snapshot before quota selection, budgeting and formatting.

    *excluded* rows are left out of both sides, by object and by delivery
    identity: a Regenerate's previous reply stays in the window and on disk
    while the turn re-asks its question, and must not reach the replay as an
    answer to nothing.
    """
    from kiro_crew.history import transcript_sort_key

    current_id = _replay_identity(current) if current is not None else None
    excluded_objs = {id(row) for row in excluded or ()}
    excluded_ids = {i for i in (_replay_identity(row) for row in excluded or ()) if i is not None}
    rows: list[dict] = []
    positions: dict[tuple, deque[int]] = defaultdict(deque)
    for row in disk:
        identity = _replay_identity(row)
        if current_id is not None and identity == current_id:
            continue
        if identity is not None and identity in excluded_ids:
            continue
        if identity is not None:
            positions[identity].append(len(rows))
        rows.append(row)
    for row in pending:
        identity = _replay_identity(row)
        if row is current or (current_id is not None and identity == current_id):
            continue
        if id(row) in excluded_objs or (identity is not None and identity in excluded_ids):
            continue
        matches = positions.get(identity) if identity is not None else None
        if matches:
            rows[matches.popleft()] = row
        else:
            rows.append(row)
    # Timestamps from each writer share the transcript ordering contract. Keep
    # insertion order for legacy fixtures/rows with no timestamp at all.
    if rows and all(row.get("ts") for row in rows):
        rows.sort(key=lambda row: transcript_sort_key(row["ts"]))
    return rows


def _merge_candidates(
    rows: Iterable[dict],
    live: list[dict],
    *,
    conv_max: int,
    inject_max: int,
    newest_first: bool = False,
    session_key: str = "",
) -> list[dict]:
    """The disk rows, oldest first, that decide a replay merged with the live window.

    *rows* are the disk rows oldest first (*newest_first*: the other way round); *live* is every row the merge matches
    them against (the window, the current message, the excluded rows). The replay's
    merge, filters, ``/clear`` cut and quotas give the same rows over this subset as
    over all of *rows*, while only a few hundred rows are held. The subset keeps,
    for both orders the merge can produce (by timestamp when every row has one,
    else by position): the newest rows each quota can admit and the newest
    ``/clear`` row; a compaction notice tied to a rotation method
    (``is_rotation_notice``) takes no quota slot, since the replay leaves it out.
    It also keeps every row a *live* row can match by
    delivery identity, and one row with no timestamp if any has none, so the
    merge picks the same order.
    """
    import heapq
    import itertools

    from kiro_crew.clear_command import is_conversation_reset_row, is_replay_boundary_row
    from kiro_crew.history import transcript_sort_key
    from kiro_crew.session_compaction_methods import is_rotation_notice
    from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

    live_ids = {i for i in map(_replay_identity, live) if i is not None}
    limits = {"conv": conv_max, "inject": inject_max}
    newest_by_pos: dict[str, deque[tuple]] = {
        kind: deque(maxlen=limit) for kind, limit in limits.items()
    }
    newest_by_ts: dict[str, list[tuple]] = {"conv": [], "inject": []}
    keep: dict[int, dict] = {}
    clear_by_ts: tuple | None = None
    clear_by_pos: tuple | None = None
    untimed = False
    for count, row in enumerate(rows):
        pos = -count if newest_first else count
        if (
            row.get("role") not in REPLAY_ROLES
            and row.get("ts")
            and not is_conversation_reset_row(row, session_key)
        ):
            continue  # no replay carries it, and it settles no order
        if _replay_identity(row) in live_ids:
            keep[pos] = row
            continue
        ts = row.get("ts")
        if not ts and not untimed:
            untimed = True
            keep[pos] = row
        if is_warm_task_brief_message(row) or is_context_cap_notice(row):
            continue
        order = (transcript_sort_key(ts), pos, row) if ts else None
        if is_replay_boundary_row(row, session_key):
            if clear_by_pos is None or not newest_first:
                clear_by_pos = (None, pos, row)
            if order is not None and (clear_by_ts is None or order[:2] > clear_by_ts[:2]):
                clear_by_ts = order
            continue
        if _is_steer_row(row) and row["meta"].get("steerState") == _STEER_STATE_RETRACTED:
            continue
        if is_rotation_notice(row):
            continue
        role = row.get("role")
        if role == "inject":
            kind = "inject"
        elif role in RECALL_ROLES or _opens_wake_turn(row):
            kind = "conv"
        else:
            continue
        if not limits[kind]:
            continue
        if not newest_first or len(newest_by_pos[kind]) < limits[kind]:
            newest_by_pos[kind].append((None, pos, row))
        if order is not None:
            heap = newest_by_ts[kind]
            if len(heap) < limits[kind]:
                heapq.heappush(heap, order)
            else:
                heapq.heappushpop(heap, order)
    newest_clear = [clear for clear in (clear_by_ts, clear_by_pos) if clear is not None]
    held = itertools.chain(*newest_by_pos.values(), *newest_by_ts.values(), newest_clear)
    for _key, pos, row in held:
        keep[pos] = row
    return [keep[pos] for pos in sorted(keep)]


# Conversation rows admitted by the bounded recall sites. Mirrors ``recent()``'s
# own ``max_messages`` default so the fallback keeps the window it always had.
_RECALL_FALLBACK_MAX_ROWS = 20


def _quota_tail(
    messages: list[dict],
    *,
    conv_max: int,
    inject_max: int,
    skip_rotation_notices: bool = False,
) -> list[dict]:
    """:func:`_quota_tail_newest_first` over *messages*, which are oldest first."""
    return _quota_tail_newest_first(
        reversed(messages),
        conv_max=conv_max,
        inject_max=inject_max,
        skip_rotation_notices=skip_rotation_notices,
    )


#: What a replay still reads once its conversation quota is full: notes, and the
#: person's rows, one of which may be the ``/clear`` it ends at.
_NOTE_ROLES = frozenset({"inject", "user"})

#: The roles a replay read parses: its own, and the ``notice`` row a landed
#: ``reset_conversation`` leaves, which it ends at but never carries.
BOUNDARY_READ_ROLES: frozenset[str] = REPLAY_ROLES | {"notice"}


class _ReplayRoles:
    """The roles a quota read can still use, as it walks a chat newest first.

    :meth:`skip` lets the archive reader pass over the other lines unparsed, so a
    quota a chat never fills does not cost a parse of its whole archive.
    """

    def __init__(self, conv_max: int, *, reset_boundary: bool = False) -> None:
        # Imported here: that module imports this one.
        from kiro_crew.history_archive_tail import other_role

        self._other_role = other_role
        self._conv_max = conv_max
        self._wanted: AbstractSet[str] = frozenset()
        # A replay ends at a landed reset's ``notice`` row, so it reads that role too.
        extra = frozenset({"notice"}) if reset_boundary else frozenset()
        self._open_roles = REPLAY_ROLES | extra
        self._note_roles = _NOTE_ROLES | extra

    def over(self, rows: Iterator[dict]) -> Iterator[dict]:
        self._wanted = frozenset()  # a reader may start over
        roles = REPLAY_ROLES
        left = self._conv_max
        for row in rows:
            # The role is tested here first: most rows are tool steps.
            if row.get("role") in roles and is_conversation_row(row):
                left -= 1
            self._wanted = self._open_roles if left > 0 else self._note_roles
            yield row
            if left <= 0:
                break
        yield from rows  # the quota is full: nothing is left to count

    def skip(self, raw: bytes) -> bool:
        return bool(self._wanted) and self._other_role(raw, self._wanted)


def _quota_tail_newest_first(
    rows: Iterable[dict],
    *,
    conv_max: int,
    inject_max: int,
    skip_rotation_notices: bool = False,
) -> list[dict]:
    """The newest rows under separate conversation and ``inject`` row quotas, oldest first.

    *rows* run newest first, and are read only until both quotas are full.

    A steer the person took back (``steerState: retracted``) is left out.

    A role-filtered tail slice lets a run of ``inject`` rows longer than the bound be
    the entire read, so conversation disappears. Counting the two quotas separately
    lets notes reach the model without competing with user/assistant turns for the
    same slots.

    Rows are handed out with their image references stripped
    (:func:`~kiro_crew.image_refs.strip_image_refs`). A row's picture belonged to an
    earlier turn and cannot travel in a text vehicle, so the reference is the only
    thing that would arrive: either as a path the prompt builder re-inlines --
    resurrecting an image a compaction already dropped -- or, once the file is gone,
    as prose naming a picture the model cannot see.

    *skip_rotation_notices* leaves out every compaction notice tied to a
    rotation method (``session_compaction_methods.is_rotation_notice``). Such a
    row is status for the person, not conversation, and counted by the
    successor's replay it would spend tail budget the rotation's projection
    already charged. The session replay always passes it: such rows exist only
    where a turn or a rotation read a rotation method, so a transcript without
    one admits every row as before.
    """
    from kiro_crew.image_refs import strip_image_refs
    from kiro_crew.session_compaction_methods import is_rotation_notice

    kept: list[dict] = []
    conv = inj = 0
    for m in rows:
        if conv >= conv_max and inj >= inject_max:
            break  # no older row can be kept
        # `.get`, not `[...]`: the transcript is a file anyone can hand-edit, and
        # one row with no `role` or `content` would otherwise raise out of every
        # context build for the chat. A row with no role is not a turn either way.
        role = m.get("role")
        if _is_steer_row(m) and m["meta"].get("steerState") == _STEER_STATE_RETRACTED:
            # Taken back before the turn read it: it was never part of the
            # conversation, and its text was cleared when it was taken back.
            continue
        if skip_rotation_notices and is_rotation_notice(m):
            continue
        if role == "inject":
            if inj >= inject_max:
                continue
            inj += 1
        elif role in RECALL_ROLES or _opens_wake_turn(m):
            if conv >= conv_max:
                if inj >= inject_max:
                    break
                continue
            conv += 1
        else:
            continue
        kept.append({"role": role, "content": strip_image_refs(m.get("content", ""))})
    kept.reverse()
    return kept


def replay_scale(window_tokens: int | None) -> float:
    """The factor the replay's per-window figures scale by: window over reference, in [0.2, 1.0].

    Replay is a separate, existing tail-history allowance, not background
    capacity. Small-window replay limits are preserved; larger windows cannot
    enlarge it beyond the reference allowance.
    """
    return max(
        0.2,
        min(1.0, _budgets._effective_window(window_tokens) / _budgets._REFERENCE_WINDOW_TOKENS),
    )


def replay_budget_chars(
    window_tokens: int | None, *, budget_chars: int = _REPLAY_BUDGET_CHARS
) -> int:
    """Characters of conversation tail a session replay carries for *window_tokens*.

    The one tail figure: :func:`replay_text` renders under it, and a rotation
    compaction projects its successor's usage from it. *budget_chars* is the
    budget at the reference window (see :func:`replay_text`).
    """
    return round(budget_chars * replay_scale(window_tokens))


def replay_text(
    messages: list[dict],
    model_window: int | None,
    *,
    budget_chars: int = _REPLAY_BUDGET_CHARS,
    clip_newest: bool = False,
    render_line: Callable[[str], str] | None = None,
) -> str:
    """The tail-heavy replay of *messages* within the window-scaled replay budget.

    Keeps as many recent messages as fit, newest first. ``inject`` rows are clipped
    to a per-row ceiling and spend their own share of the budget, so conversation is
    never starved by breadcrumbs. The newest row is kept whatever its size; with
    *clip_newest* it is clipped to the budget with the folded truncation mark (see
    ``build_session_replay``). When supplied, *render_line* receives each formatted
    line after the inject cap and before budget checks. Rows are otherwise returned
    unchanged; the caller owns redaction and punctuation folding.

    *budget_chars* is the budget at the reference window: ``_REPLAY_BUDGET_CHARS``
    for every cold start but the conductor context cap's trim, which passes a
    larger one.
    """
    factor = replay_scale(model_window)
    replay_budget = replay_budget_chars(model_window, budget_chars=budget_chars)
    inject_cap = max(1, min(replay_budget, round(_REPLAY_INJECT_CAP_CHARS * factor)))
    truncated_mark = _TRUNCATED_MARK
    if clip_newest:
        from kiro_crew import context as ctx  # circular import: the facade imports this owner

        truncated_mark = _TRUNCATED_MARK.translate(ctx._MULTIBYTE_TABLE)

    # Reserved so conversation cannot be starved by breadcrumbs: inject rows spend
    # their own share and older ones are skipped, while the scan keeps looking for
    # user/assistant rows rather than stopping at the first inject row that spills.
    inject_budget = max(1, replay_budget // _REPLAY_INJECT_BUDGET_DIVISOR)

    lines: list[str] = []
    total = 0
    inject_total = 0
    for m in reversed(messages):
        role = m["role"].title()
        content = m.get("content", "")
        if m["role"] == "inject" and len(content) > inject_cap:
            room = inject_cap - len(truncated_mark) if clip_newest else inject_cap
            content = content[: max(0, room)] + truncated_mark
        line = f"{role}: {content}"
        if clip_newest and render_line is not None:
            line = render_line(line)
        if m["role"] == "inject" and inject_total + len(line) > inject_budget and lines:
            continue
        if total + len(line) > replay_budget and lines:
            break
        if clip_newest and not lines and len(line) > replay_budget:
            line = line[: max(0, replay_budget - len(truncated_mark))] + truncated_mark
        lines.append(line)
        total += len(line) + 2  # +2 for separator
        if m["role"] == "inject":
            inject_total += len(line) + 2

    lines.reverse()
    return "\n\n".join(lines)


#: Tool results a context-cap trim's seed names, newest kept; one line each.
TOOL_POINTER_MAX_ROWS = 100
#: A pointer's tool label and argument summary are cut to these many chars.
_POINTER_TOOL_CHARS = 40
_POINTER_ARGS_CHARS = 80


def _pointer_args(raw: object) -> str:
    """A tool call's stored input as one short line: its command, path or query first."""
    text = raw if isinstance(raw, str) else ""
    try:
        parsed = json.loads(text) if text else None
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        inner = parsed.get("arguments")
        fields = inner if isinstance(inner, dict) else parsed
        for name in ("command", "path", "query", "url", "pattern"):
            value = fields.get(name)
            if isinstance(value, str) and value:
                text = value
                break
        else:
            text = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    return " ".join(text.split()).replace("|", "/")[:_POINTER_ARGS_CHARS]


def tool_pointer_text(rows: list[dict], session_key: str) -> str:
    """One line per stored tool result in *rows*, newest last, or ``""``.

    ``tool_call_id | tool | args | size``: the id ``get_chat_session(tool_call_id=...)``
    reads back. A trimmed session's seed carries it, so a tool result that left the
    model's context can still be named and fetched. Returned unredacted; the caller
    redacts.
    """
    # Function scope: this owner imports no kiro_crew module at module scope.
    from kiro_crew.tool_row_prefix import strip_tool_row_lead

    # An approved call stores two rows under one id; the newest one stands for both.
    by_id: dict[str, str] = {}
    for row in rows:
        meta = row.get("meta") if isinstance(row, dict) else None
        if row.get("role") != "tool" or not isinstance(meta, dict):
            continue
        call_id = meta.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        label = strip_tool_row_lead(str(row.get("content") or "")).strip()
        label = " ".join(label.split()).replace("|", "/")[:_POINTER_TOOL_CHARS] or "tool"
        output = meta.get("output")
        size = len(output) if isinstance(output, str) else 0
        by_id.pop(call_id, None)
        by_id[call_id] = (
            f"{call_id} | {label} | {_pointer_args(meta.get('input'))} | {size:,} chars"
        )
    lines = list(by_id.values())
    if not lines:
        return ""
    dropped = len(lines) - TOOL_POINTER_MAX_ROWS
    header = (
        f"[Tool results not in context, newest last; session_key: {session_key}. "
        "Format: tool_call_id | tool | args | output size.]"
    )
    if dropped > 0:
        header += f"\n({dropped} older results not listed.)"
    return header + "\n" + "\n".join(lines[-TOOL_POINTER_MAX_ROWS:])


def thread_history_text(recent: list[dict], caps: _budgets._ResolvedCaps) -> str:
    """The fallback thread-history body for a fresh session, or ``""``.

    Spends ``caps.history_fallback`` newest-first, compressing assistant noise and
    clipping each row. Returned unredacted; the caller redacts and frames it.
    """
    budget = caps.history_fallback
    # Per-message cap scales WITH the section budget: keeping the
    # fixed 8k cap while the budget shrinks on a small window
    # meant one big recent message (~8k) could exceed the whole
    # scaled history budget and drop ALL history. Bounding it at
    # the budget guarantees at least the newest message fits.
    per_message_cap = min(
        caps.per_message,
        max(0, budget - len("Assistant: ") - len("…[truncated]")),
    )
    # The row quota alone cannot protect conversation here: this
    # loop spends the budget newest-first, and notes are the newest
    # rows, so a few large ones exhaust it before any user or
    # assistant turn is reached. Reserve a share for notes and skip
    # the ones that spill, exactly as the replay path does, so the
    # scan keeps looking for conversation instead of stopping.
    inject_cap = max(1, min(budget, _REPLAY_INJECT_CAP_CHARS))
    inject_budget = max(1, budget // _REPLAY_INJECT_BUDGET_DIVISOR)
    inject_spent = 0
    history_lines: list[str] = []
    for m in reversed(recent):
        content = _MODE_IDENTITY_RE.sub("", m["content"])
        if m["role"] == "assistant":
            content = _compress_assistant_message(content)
        row_cap = inject_cap if m["role"] == "inject" else per_message_cap
        if len(content) > row_cap:
            content = content[:row_cap] + "…[truncated]"
        line = f"{m['role'].title()}: {content}"
        if m["role"] == "inject" and inject_spent + len(line) > inject_budget and history_lines:
            continue
        if budget - len(line) < 0:
            break
        history_lines.append(line)
        budget -= len(line)
        if m["role"] == "inject":
            inject_spent += len(line)
    if not history_lines:
        return ""
    history_lines.reverse()
    return "\n".join(history_lines)


def stop_event_notes(messages: list[dict]) -> str:
    """Short system notes for the recent resolved ``stop_event`` rows in *messages*."""
    notes: list[str] = []
    for m in reversed(messages):
        if len(notes) >= _STOP_EVENT_CAP:
            break
        if m.get("role") != "system":
            continue
        content = m.get("content", "")
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            continue
        if (
            isinstance(data, dict)
            and data.get("kind") == "stop_event"
            and data.get("state") in _STOP_EVENT_RESOLVED_STATES
        ):
            notes.append("[User stopped the previous turn mid-execution.]")
    if not notes:
        return ""
    notes.reverse()
    return "\n".join(notes) + "\n\n"


def _replay_holds_user_row(replay: str, content: str) -> bool:
    """Whether *replay* holds a ``user`` row of exactly *content*.

    ``replay_text`` writes each row as ``User: <content>`` and joins the rows with a
    blank line, and ``build_session_replay`` then folds the multi-byte punctuation of
    the whole text. *content* gets the same image-reference strip and fold, and the
    match runs between two row boundaries, so a longer row that opens with the same
    words is not a hit.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.image_refs import strip_image_refs

    row = strip_image_refs(content).translate(ctx._MULTIBYTE_TABLE)
    return f"\n\nUser: {row}\n\n" in f"\n\n{replay}\n\n"


def cancelled_turn_preamble(
    recent: list[dict],
    *,
    user_cap: int,
    assist_cap: int,
    newest_request: bool = False,
    replay: str = "",
) -> str:
    """The ``[PREVIOUS TURN WAS CANCELLED …]`` restore for *recent* rows, or ``""``.

    Scans backwards for a ``stop_event`` marker, then takes the user message
    that opened the turn before it plus the assistant text and any mid-turn
    steers in between. A steer the person took back (``steerState: retracted``)
    keeps its row with its text cleared and is stepped past, so *recent* must
    carry each row's ``meta``.

    *newest_request*: the caller persists the new message only after this runs,
    so a request after the marker is the stopped one and the marker is an older
    surface's Stop (a channel Stop writes none). The dashboard, whose drained
    queue row can already sit after its own marker, leaves it off.

    *replay*: the history replay the same prompt carries. The backend drops the
    stopped turn from its own log, and a replay built from the transcript puts that
    turn back as ordinary rows, so a replay that holds the stopped request makes the
    restore a second copy and it is left out (``""``). The replay keeps the newest
    rows that fit its budget; when the stopped request row is not among them the
    restore stays, since nothing else names the request.
    """
    if not recent:
        return ""
    # Look for a stop_event marker (dashboard writes these; Slack does not).
    # If present, it bounds the cancelled turn. Otherwise fall back to "last
    # user turn" — safe because (a) ``prev_turn_cancelled`` is a one-shot
    # flag consumed right before this function runs, and (b) callers persist
    # the NEW user message to ``conversation_log`` only AFTER the preamble
    # is built (see handler.py save_conversation_turn / chat.py _flush_segment),
    # so ``recent()`` at this moment contains only prior turns and the most
    # recent user entry is the cancelled one.
    stop_idx = -1
    for i in range(len(recent) - 1, -1, -1):
        if recent[i].get("role") != "system":
            continue
        content = recent[i].get("content", "")
        if not isinstance(content, str) or not content:
            continue
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict) and parsed.get("kind") == "stop_event":
                stop_idx = i
                break
        except (ValueError, TypeError):
            continue
    if newest_request and any(
        row.get("role") == "user" and not _is_steer_row(row) for row in recent[stop_idx + 1 :]
    ):
        stop_idx = -1
    # Find the most recent user message. If a stop_event was found, the user
    # message must precede it; otherwise just take the latest user entry.
    boundary = stop_idx if stop_idx >= 0 else len(recent)
    user_idx = -1
    for i in range(boundary - 1, -1, -1):
        row = recent[i]
        if row.get("role") != "user":
            continue
        if _is_steer_row(row) and row["meta"].get("steerState") == _STEER_STATE_RETRACTED:
            continue
        user_idx = i
        break
    # A steer is a user row, but it was injected into the turn rather than opening
    # it. When the newest user row is one, the request the turn answered is the
    # nearest row before it that could have opened a turn, provided that row is a
    # plain user row. A recovery or user-replay inject continues the turn, so the
    # walk steps past it. A nudge, a sub-agent completion or any other inject row
    # may be the opener, and a window that holds no opener has none to name: both
    # keep the steer as the request.
    if user_idx >= 0 and _is_steer_row(recent[user_idx]):
        for i in range(user_idx - 1, -1, -1):
            role = recent[i].get("role")
            meta = recent[i].get("meta")
            continuing = (
                isinstance(meta, dict) and meta.get("injectKind") in _CONTINUING_INJECT_KINDS
            )
            if (role == "inject" and not continuing) or (
                role in _TURN_OPENER_ROLES and not _is_steer_row(recent[i])
            ):
                if role == "user":
                    user_idx = i
                break
    if user_idx < 0:
        return ""
    if replay and _replay_holds_user_row(replay, recent[user_idx].get("content") or ""):
        return ""
    # Collect the partial output between user_idx and the boundary: the assistant
    # text and the steers the turn took, by the same rule as the Resume restore.
    user_text = (recent[user_idx].get("content") or "").strip()
    assistant_text = _partial_turn_output(
        recent[user_idx + 1 : boundary], user_cap=user_cap, assist_cap=assist_cap
    )
    if len(user_text) > user_cap:
        user_text = user_text[:user_cap] + "… [truncated]"
    lines = [
        "[PREVIOUS TURN WAS CANCELLED BY THE USER — context restore]",
        "The following user request was interrupted mid-response. "
        "Do not emit any standalone acknowledgment of the cancellation. "
        "Use this restored context silently and respond only to the current "
        "user request, referencing the interrupted work only when the "
        "current request depends on it.",
        "",
        f"Cancelled user request:\n{user_text}",
    ]
    if assistant_text:
        lines += ["", f"Partial assistant response before cancel:\n{assistant_text}"]
    lines.append("[END PREVIOUS TURN]")
    return "\n".join(lines)
