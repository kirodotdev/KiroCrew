"""The transcript rows the cancelled-turn restore reads after a Stop.

:func:`kiro_crew.context.build_cancelled_turn_preamble` reads a session's newest
rows through :func:`newest_turn_rows`, which decides where the stopped turn starts,
and hands what it keeps to ``replay.cancelled_turn_preamble``. This module only
filters rows: it never opens a log and never redacts.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

from kiro_crew.context_assembly import replay as _replay

#: Rows the cancelled-turn restore always reads, and the most it reads looking for
#: the stopped turn's opener: a turn that runs tools writes several rows per call.
CANCELLED_TURN_MIN_ROWS = 20
CANCELLED_TURN_MAX_ROWS = 1000


def is_stop_marker(row: dict) -> bool:
    """Whether *row* is a ``stop_event`` marker the dashboard writes on a Stop."""
    content = row.get("content")
    if row.get("role") != "system" or not isinstance(content, str) or not content:
        return False
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError):
        return False
    return isinstance(parsed, dict) and parsed.get("kind") == "stop_event"


def is_continuing_inject(row: dict) -> bool:
    """Whether *row* is an ``inject`` that continues a request (a recovery or replay)."""
    meta = row.get("meta")
    return isinstance(meta, dict) and meta.get("injectKind") in _replay._CONTINUING_INJECT_KINDS


def is_local_command_reply(row: dict) -> bool:
    """Whether *row* is the reply the dashboard wrote for a locally answered command."""
    meta = row.get("meta")
    return (
        row.get("role") == "assistant" and isinstance(meta, dict) and bool(meta.get("localCommand"))
    )


def newest_turn_rows(rows: Iterator[dict]) -> list[dict]:
    """The rows the cancelled-turn restore reads, oldest first, from *rows* newest first.

    Warm task briefs are skipped. The read keeps at least the newest 20 rows, and
    goes further back, up to ``CANCELLED_TURN_MAX_ROWS``, until it holds the
    stopped turn's opener: the newest turn-opener row that is not a steer, older
    than the newest ``stop_event`` marker, or the newest one when the rows hold no
    marker. An opener newer than that marker whose own run follows it (an
    ``assistant`` or ``tool`` row after it) opens the stopped turn instead: a
    channel Stop writes no marker, so the marker is an older Stop's. An opener with
    no run after it (a report saved after the Stop, a queued row) leaves the marker
    as this Stop's. When a wake (a ``nudge`` or ``subagent`` row) or an opener that
    ran opens the stopped turn, the rows start at it: the turns before it ended,
    and their request must not be restored as the one the Stop cut off. An
    ``inject`` row that may have opened a turn (one that does not continue a
    request) keeps the read to the newest 20 rows past it. A ``user`` row whose only
    replies are a locally answered command's (``meta.localCommand``) opens no turn
    and is no run: the model never saw it. A system notice about the session
    (``system_notice_kinds.is_system_notice``) is no run either and is left out, so
    a notice after the Stop leaves the marker as this Stop's.
    """
    from kiro_crew.system_notice_kinds import is_system_notice
    from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

    kept: list[dict] = []
    opener_at = -1
    marker_seen = False
    run_seen = False
    opener_ran = False
    inject_passed = False
    inject_ran = False
    # Rows newer than this one since the last opener candidate: local command
    # replies only, or a run. The command rows and the notices are left out of
    # what is returned, so the restore's own walk does not take the command as
    # the request, or a notice as the stopped turn's output.
    local_reply_pending = False
    run_pending = False
    left_out: set[int] = set()
    for row in rows:
        if is_warm_task_brief_message(row):
            continue
        kept.append(row)
        role = row.get("role")
        if is_system_notice(role, row.get("meta")):
            left_out.add(len(kept) - 1)
        elif is_local_command_reply(row):
            local_reply_pending = True
            left_out.add(len(kept) - 1)
        elif (
            role == "user"
            and local_reply_pending
            and not run_pending
            and not _replay._is_steer_row(row)
        ):
            local_reply_pending = False
            left_out.add(len(kept) - 1)
        elif not marker_seen and not (opener_ran or inject_ran) and is_stop_marker(row):
            # An opener newer than the newest marker with no run after it did not
            # open the stopped turn.
            marker_seen = True
            opener_at = -1
            inject_passed = False
        elif (
            opener_at < 0 and role in _replay._TURN_OPENER_ROLES and not _replay._is_steer_row(row)
        ):
            opener_at = len(kept) - 1
            opener_ran = not marker_seen and run_seen
        elif role in ("assistant", "tool"):
            run_seen = True
            run_pending = True
        elif opener_at < 0 and role == "inject" and not is_continuing_inject(row):
            # shortcut: an ``inject`` row is not read as the opener (a cron result
            # or a breadcrumb may sit inside a turn), so a turn a cron delivery
            # opened keeps the newest-20-row read, where the restore's walk can
            # still reach the request before it; count it as a wake once the
            # dashboard's turn-opening inject kinds are readable from this layer.
            inject_passed = True
            inject_ran = not marker_seen and run_seen
        if role in _replay._TURN_OPENER_ROLES:
            local_reply_pending = run_pending = False
        if len(kept) >= CANCELLED_TURN_MAX_ROWS:
            break
        if (opener_at >= 0 or inject_passed) and len(kept) >= CANCELLED_TURN_MIN_ROWS:
            break
    if opener_at >= 0 and (opener_ran or kept[opener_at].get("role") != "user"):
        del kept[opener_at + 1 :]
    if left_out:
        kept = [row for at, row in enumerate(kept) if at not in left_out]
    kept.reverse()
    return kept
