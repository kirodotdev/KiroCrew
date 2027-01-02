"""Inject a finished workflow run's result back into the originating chat.

When a background workflow run reaches a terminal state, the registry fires
``on_done`` → this injects a summary + result into the chat session that started
it, so the agent can continue the conversation with the workflow's output (the
whole point of the chat integration). Mirrors ``cron_inject`` — appends to the
linked dashboard slot and persists to the conversation log so a follow-up turn
has it as context. LLM-derived text is redacted before delivery.

If the run had no originating session (e.g. launched from the Workflows tab with
no chat link), the result simply isn't injected — the tab already shows it.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.chat_names import ClearedName
from kiro_crew.chat_sandbox_floor import link_refused
from kiro_crew.credential_cut import MARK, cut_head
from kiro_crew.dashboard import owed_tabs
from kiro_crew.dashboard.chat_utils import dashboard_slot_key
from kiro_crew.dashboard.external_turns import child_report_mark
from kiro_crew.dashboard.slot_ownership import app_holds_gateway_key
from kiro_crew.dashboard.state import (
    MAX_LIVE_SLOTS,
    DashboardState,
    append_and_surface,
    live_slot_cap,
    load_window_off_loop,
    note_crew_log_class,
    row_mid,
)
from kiro_crew.history import append_if_absent_off_loop
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.session_surface import dashboard_tab_name

logger = logging.getLogger(__name__)


#: The name of the task that delivers a result, before the session key it goes to.
DELIVERY_TASK = "workflow-delivery:"


def _fallback_slot_at_cap(state: DashboardState, run_id: str) -> bool:
    """True (and one warning logged) when a new fallback slot would pass the ceiling.

    Every other allocator refuses at ``MAX_LIVE_SLOTS``; a fallback that skipped
    the test let a workflow whose origin is always gone fill the slot table, so
    the person's own new chat then answered 409 ``slot_cap_reached``. At the cap
    the result stays on the run record (``workflow_status``, the Runs view).
    """
    live, cap = state.live_slot_count(), live_slot_cap(MAX_LIVE_SLOTS)
    if live < cap:
        return False
    logger.warning(
        "workflow %s: result not delivered, its chat is gone and the live session"
        " ceiling (%d) is reached; read it with workflow_result",
        run_id,
        cap,
    )
    return True


def _origin_takes_no_link(run_id: str, origin: str) -> bool:
    """Whether a fallback slot linked to *origin* is refused: that chat has a sandbox floor.

    Blocking. Refused too when that cannot be told.
    """
    try:
        return link_refused(origin, f"dashboard:workflow-{run_id}")
    except OSError:
        return True


def _floored_origin_gets_no_tab(run_id: str) -> bool:
    """False (and one warning logged): the result stays on the run record, as at the ceiling."""
    logger.warning(
        "workflow %s: result not delivered, its chat is gone and has a sandbox floor, or"
        " that cannot be read; read it with workflow_result",
        run_id,
    )
    return False


# Matches absolute POSIX paths to a file with an extension (artifacts a workflow
# may have written, e.g. "/home/u/report.md"). Conservative: absolute only, must
# have a dotted file extension, so prose rarely false-matches. `+` reads like `-`:
# a temp dir or a `C++` folder holds it. A path right after `~`, `}`, `)` or `%` is
# relative to a home or a variable (`~/r.md`, `${HOME}/r.md`, `$(pwd)/r.md`,
# `%USERPROFILE%/r.md`): the first branch takes it with no group up to a space,
# quote, bracket, `,`, `;` or `|`, so the caller skips it and the scan never starts
# again inside it (`~/C++/notes/q3.md` and `~/a@b/q3.md` are not `/notes/q3.md` or `/q3.md`).
_PATH_RE = re.compile(
    r"(?:[~})%]/[^\s'\"`()\[\]{}<>,;|]*"
    r"|(?<![\w./])(/[\w.+\-]+(?:/[\w.+\-]+)+\.[A-Za-z0-9]{1,8})\b)"
)
# The Windows spelling, read on a Windows gateway only: a drive-letter path
# (`C:\work\Q3 plans\report.md`, `C:/Program Files (x86)/app/r.md`). Folder names
# may hold a space between words and parentheses; `~` is a short name (`RUNNER~1`).
# The folder loop is greedy, so a folder holding a dot (`v1.2.3`, `Node.js Projects`)
# stays inside the path, and it gives folders back until a file fits: prose after a
# file (`and/or`, `km/h`) never drops it. A folder word cannot end in a dot, as on
# Windows, so `notes.md. Next see docs\x.md` ends at `notes.md`. The cost:
# `C:\a\x.py and test\y.py` reads as one path, since it has a folder's shape. A file
# name with a space is not read: it cannot be told from prose that names a file
# further on. The POSIX branch never starts right after a drive colon (a lone
# letter, not the end of a word such as `Output:`), so a drive path this grammar
# rejects (or `https://host/C:/x/y.md`) is not listed as the `/x/y.md` that opens
# nothing.
_WINDOWS_PATH_RE = re.compile(
    r"(?<![\w./\\])([A-Za-z]:[\\/]"
    r"(?:[\w.+\-~()]*[\w+\-~()](?: [\w.+\-~()]*[\w+\-~()])*[\\/])*"
    r"[\w.+\-~]+\.[A-Za-z0-9]{1,8})(?![\w+\-~\\/]|\.[\w+\-~])"
    r"|(?<!\b[A-Za-z]:)" + _PATH_RE.pattern
)


def _collect_artifact_paths(value: object, out: list[str]) -> None:
    """Walk a JSON-able result collecting file-path-like strings (artifacts)."""
    if isinstance(value, str):
        pattern = _WINDOWS_PATH_RE if platform_compat.IS_WINDOWS else _PATH_RE
        for m in pattern.finditer(value):
            path = next((g for g in m.groups() if g), None)
            if path and path not in out:
                out.append(path)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_artifact_paths(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _collect_artifact_paths(v, out)


def _redact(text: str) -> str:
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


# The longest serialized result a completion message carries whole. A longer one is
# shown as a plain-text preview with a pointer to the complete value.
_MAX_RESULT_CHARS = 4000


def _summarize(snapshot: dict) -> str:
    """Build the chat message body from a terminal run snapshot."""
    name = snapshot.get("name") or snapshot.get("run_id", "")
    status = snapshot.get("status", "")
    run_id = snapshot.get("run_id", "")
    lines = ["[Workflow completion event]", f"Workflow `{name}` ({run_id}) → **{status}**"]
    if status == "finished":
        result = snapshot.get("result")
        try:
            body, fence = json.dumps(result, indent=2, default=str), "json"
        except Exception:  # noqa: BLE001
            body, fence = str(result), "text"
        if fence == "json":
            try:
                # Non-ASCII text reads as written and counts once against the cap.
                shown = json.dumps(result, indent=2, default=str, ensure_ascii=False)
                # A lone surrogate is not valid UTF-8, so that result keeps its \u escapes.
                shown.encode("utf-8")
                body = shown
            except Exception:  # noqa: BLE001
                pass
        if len(body) <= _MAX_RESULT_CHARS:
            lines.append(f"\nResult:\n```{fence}\n{body}\n```")
        else:
            # A cut JSON document is not JSON, so the preview is never labelled json.
            preview = cut_head(body, _MAX_RESULT_CHARS)
            kept = len(preview.removesuffix(MARK))
            lines.append(
                f"\nResult (truncated: first {kept} of {len(body)} characters;"
                f" the complete value is the `result` field of workflow_result('{run_id}')):"
                f"\n```text\n{preview}\n```"
            )
        # Surface any artifact file paths the run produced, so the chat agent can
        # open/act on them directly instead of digging through the result blob.
        artifacts: list[str] = []
        _collect_artifact_paths(result, artifacts)
        if artifacts:
            lines.append("\nArtifacts (open with your file tools):")
            lines.extend(f"- `{p}`" for p in artifacts[:20])
            if len(artifacts) > 20:
                lines.append(f"- … and {len(artifacts) - 20} more")
    # A returned result does not imply that its durable checkpoint succeeded.
    if snapshot.get("error"):
        lines.append(f"\nError: {snapshot['error']}")
    # A failed run is not necessarily an empty one: every agent call that completed
    # before the ceiling / cancel / crash is preserved on the record. Say so
    # explicitly — otherwise the reader assumes the whole run was lost and either
    # redoes the work or goes digging through the run JSON by hand.
    partial_count = snapshot.get("partial_result_count") or 0
    error_count = snapshot.get("agent_error_count") or 0
    if partial_count:
        lines.append(
            f"\n{partial_count} agent result(s) finished before the run ended and were "
            f"preserved — read them with `workflow_result('{run_id}')` under "
            "`partial_results` (keyed by agent call index)."
        )
    result_count = snapshot.get("agent_result_count") or 0
    if result_count:
        lines.append(
            f"\n{result_count} agent call result(s) recorded — read `agent_results` with "
            f"workflow_result('{run_id}'). Finished means the workflow function returned; "
            "required artifacts are not verified by this status."
        )
    if error_count:
        lines.append(f"{error_count} agent call(s) failed; each reason is under `agent_errors`.")
    lines.append(
        f"\nUse workflow_result('{run_id}') for the full event stream, or "
        f"workflow_rerun_subtree('{run_id}', …) to restart from a step."
    )
    return "\n".join(lines)


def _slot_key_from_session(session_key: str) -> str:
    """Map an originating session_key to the dashboard slot key it came from.

    A chat-launched run carries the session key of the chat that launched it,
    which for a channel-born tab is the channel's own key — so the slot name
    comes from the live tab rather than from stripping a ``dashboard:`` prefix
    such a key never had. An open Task Runner result chat is named apart from
    the key's fold, so its published tab name (``dashboard_tab_name``) is used.
    A ``workflow-<run>`` result tab is never an originating chat: it shows one
    closed chat's run result, so the lookup keeps the fold for its key and a
    second run mints its own ``workflow-<run_id>`` tab.

    A key that names no tab (a cron/legacy session, an already-bare slot key) is
    returned as-is: the caller looks it up and routes to the ``workflow-<id>``
    fallback slot on a miss.
    """
    fold = dashboard_slot_key(session_key) or session_key
    published = dashboard_tab_name(session_key)
    if published and not (published.startswith("workflow-") and published != fold):
        return published
    return fold


def inject_workflow_result(
    state: DashboardState,
    run_id: str,
    snapshot: dict,
    *,
    on_injected: Optional[Callable[[Any, dict], None]] = None,
    minted_line: Optional[dict] = None,
    takes_no_link: bool = False,
) -> bool:
    """Inject a terminal run's result into its ORIGINATING chat slot.

    The whole point of the chat integration: when a run finishes, its result must
    land in the SAME chat the user launched it from — appended to that slot AND
    broadcast live as a chat_message so it shows up without a manual fetch. Only if
    that slot no longer exists do we fall back to a dedicated ``workflow-<id>`` slot.

    ``on_injected(slot, snapshot)`` (optional) fires exactly once, only on a FRESH
    inject into the live ORIGINATING slot (never the ``workflow-<id>`` fallback, a
    dedup re-fire, or a UI-only run). The gateway uses it to auto-run an agent turn
    so the launching agent actually interprets the result — injecting the summary
    alone leaves it as a passive ``assistant`` message the model never acts on.

    ``minted_line`` is set only by :func:`inject_bound_workflow_result` when it has
    just minted the fallback slot: the linked transcript's metadata line it read,
    ``{}`` when unread. The fallback slot is titled and filed only by the delivery
    that minted it, so a re-fire leaves an existing one as it is.

    ``takes_no_link`` is that caller's off-loop answer that the originating chat has a
    sandbox floor: it gets no fallback slot.

    Returns True if injected, False if there was no originating session to route to
    (e.g. a UI-only run). Best-effort — never raises.
    """
    session_key = (snapshot.get("session_key") or "").strip()
    if not session_key:
        return False  # no chat to route back to (e.g. UI-only run)

    try:
        msg = _redact(_summarize(snapshot))

        # 1. Prefer the ORIGINATING slot (the chat the user launched it from).
        slot = None
        target_slot_key = _slot_key_from_session(session_key)
        if target_slot_key:
            getter = getattr(state, "get_slot", None)
            if getter is not None:
                slot = getter(target_slot_key)
        # The originating chat is live iff we found its slot above; the auto-turn
        # only makes sense there (the fallback slot has no agent watching it).
        is_originating = slot is not None

        # 2. Fall back to a dedicated workflow slot only if the chat is gone.
        if slot is None:
            if snapshot.get("memory_mode", "persistent") != "persistent":
                return False
            # Never adopt a slot an app owns or a script cron opened under the run's
            # key: linking it would hand that holder the originating session's transcript.
            if app_holds_gateway_key(state, f"workflow-{run_id}", "workflow.inject_result"):
                return False
            if takes_no_link:
                return _floored_origin_gets_no_tab(run_id)
            # A re-fire reuses its existing fallback slot; only a NEW slot is
            # an allocation, and every allocation tests the live ceiling.
            minted = state.get_slot(f"workflow-{run_id}") is None
            if minted and _fallback_slot_at_cap(state, run_id):
                return False
            slot = state.get_or_create_slot(name=ClearedName(f"workflow-{run_id}"))
            if not getattr(slot, "linked_session_key", ""):
                slot.linked_session_key = session_key
                # A reused ``workflow-<run_id>`` slot object can still hold the
                # PRIOR run's in-memory dismissed set. Leaving it in place while
                # the slot now links a DIFFERENT transcript would let the next
                # union-save fold those foreign tombstones into the newly-linked
                # transcript and suppress unrelated links there — the same silent,
                # permanent cross-transcript corruption the cron bind path clears
                # against. Empty the set and mark it dismissed-unhydrated so the
                # union carries only the linked transcript's own on-disk line; a
                # later readable restore replaces it authoritatively.
                slot._dismissed_source_links = set()
                slot.invalidate_source_links()
                slot._dismissed_hydrated = False
                # The originating session's chips-off switch is on that line
                # too and is not read here: saves write the stored value back.
                from kiro_crew.dashboard.slot_persistence.metadata_values import (
                    _mark_source_links_off_unread,
                )

                _mark_source_links_off_unread(slot)
                note_crew_log_class(state, slot)
                from kiro_crew.dashboard.transcript_binding import bind_transcript

                bind_transcript(state, slot)
            if minted or minted_line is not None:
                _title_and_file_fallback(state, run_id, snapshot, slot, minted_line or {})

        # Dedup: don't double-inject the same result on a re-fire.
        already = any(m.get("content") == msg for m in getattr(slot, "messages", []))
        if not already:
            # Carry the window copy's minted ``meta.mid`` (read off the append's
            # return via ``row_mid``) onto the durable copy below: one logical
            # message, one identity, so the bounded-read identity walk
            # recognises the persisted row instead of re-appending the
            # injection. append_and_surface delivers the live copy through
            # exactly one identity-carrying door — an unconditional explicit
            # frame here carries no ``meta.mid``, so the client renders the same
            # result twice whenever append's own broadcast also fires.
            # A run a webhook's turn started reports what that turn asked for, so its
            # result stays out of memory too.
            unsaved = child_report_mark(snapshot)
            window_mid = row_mid(
                append_and_surface(
                    state,
                    slot,
                    "assistant",
                    msg,
                    "msg msg-a",
                    meta={"kind": "workflow_result", **unsaved},
                )
            )
            # Persist so a follow-up chat turn has the result as context.
            try:
                if (
                    state.conversation_log is not None
                    and snapshot.get("memory_mode", "persistent") == "persistent"
                    and getattr(slot, "memory_mode", "persistent") == "persistent"
                ):
                    # inject_workflow_result runs on the event loop (invoked from
                    # the workflow runner's on_done inside an asyncio task), so
                    # offload the lock-backed disk append to a worker thread —
                    # otherwise the on-loop _locked path drops it under any
                    # concurrent holder. The slot.append above already surfaces
                    # the result to the live UI; this is the durable replay copy.
                    #
                    # Use append_if_absent (not a plain append): slot.append has
                    # already put this message into the DIRTY in-memory slot, so
                    # a periodic slot save may serialize it to disk before this
                    # durable copy runs. A plain append would then write it a
                    # SECOND time and the workflow result would be replayed twice
                    # after a restart. append_if_absent does the existence check
                    # under the SAME per-session lock the slot save takes, so the
                    # write collapses to a no-op when the save already landed it.
                    append_if_absent_off_loop(
                        state.conversation_log,
                        session_key,
                        "assistant",
                        msg,
                        mid=window_mid,
                        extra_meta=unsaved,
                    )
            except Exception:  # noqa: BLE001
                pass
            # Auto-run the launching agent on the fresh result, but ONLY in the
            # live originating chat (never the workflow-<id> fallback, which has
            # no agent watching it). The summary above is a passive ``assistant``
            # message the model won't act on by itself; ``on_injected`` lets the
            # gateway start an agent turn so the result is actually interpreted.
            if is_originating and on_injected is not None:
                try:
                    on_injected(slot, snapshot)
                except Exception:  # noqa: BLE001 - auto-turn is best-effort
                    pass
        # Nudge the UI / mark unread on the originating slot.
        try:
            state.broadcast_ws("workflow_result_injected", {"run_id": run_id, "slot": slot.key})
        except Exception:  # noqa: BLE001
            pass
        return True
    except Exception:  # noqa: BLE001 - injection is best-effort
        return False


def _title_and_file_fallback(
    state: DashboardState, run_id: str, snapshot: dict, slot: Any, line: dict
) -> None:
    """Title and file a fallback slot on the delivery that minted it.

    *line* is the linked transcript's readable metadata line (``{}`` when unread):
    the stored title and folder of a chat closed before its run finished. The
    run's own ``title`` / ``folder`` win; else the stored values, so the slot's
    first save does not write the defaults over that chat's name and filing; else
    the default title, unfiled.
    """
    # Opt-in per-run title for the fallback slot: a webhook-driven run
    # whose originating chat is always gone can name its own slot so many
    # runs of one workflow are told apart. Clean the title HERE, at the one
    # point every run path (the three HTTP handlers and the MCP tool)
    # converges on applying it to a slot, with the same display-text cleaner
    # a caller-explicit session title gets (redact, single line, bounded).
    from kiro_crew.dashboard.chat_cards import _clean as _clean_display_text
    from kiro_crew.dashboard.cron_inject import chat_folder_exists, chat_folder_refuses_store
    from kiro_crew.dashboard.slot_persistence.metadata_values import _rehydrate_slot_title
    from kiro_crew.workflows.registry import FALLBACK_TITLE_MAX

    fallback_title = _clean_display_text(snapshot.get("fallback_title") or "", FALLBACK_TITLE_MAX)
    stored_title = line.get("title")
    if fallback_title:
        slot.title = fallback_title
        # A caller-explicit title is pinned exactly as slot_create pins
        # one: mark it user-origin and bump the epoch, so a follow-up
        # turn's background auto-titling stands down instead of silently
        # replacing the caller's chosen name. The DEFAULT title below is
        # left un-pinned, keeping today's behaviour for a run that named
        # no title.
        slot._titled = True
        slot._title_origin = "user"
        slot._title_epoch += 1
    elif isinstance(stored_title, str) and stored_title:
        _rehydrate_slot_title(slot, stored_title, titled=True, metadata=line)
    else:
        slot.title = f"Workflow: {snapshot.get('name') or run_id}"
    # Opt-in filing: the folder id was resolved server-side by the run
    # handler to an EXISTING folder. A folder is used only when it still
    # exists at delivery (nothing is recreated) and is not in another
    # member's home for the slot's REAL store (the run handler checked the
    # caller's principal; cron_inject makes the same check). Failing both,
    # the slot stays unfiled -- fail-safe, no error.
    store = getattr(slot, "memory_store", "")
    for folder_id in ((snapshot.get("fallback_folder_id") or "").strip(), line.get("folder_id")):
        if (
            isinstance(folder_id, str)
            and chat_folder_exists(state, folder_id)
            and not chat_folder_refuses_store(state, folder_id, store)
        ):
            slot.folder_id = folder_id
            return


def _seed_line_binding(slot: Any, line: dict, agent_kind: str) -> None:
    """Give a fresh slot linked to a closed chat that chat's workspace and conductor.

    *line* is the transcript's readable metadata line, ``{}`` when unread.
    *agent_kind* is the namespace of the agent the slot was given from the run's
    record. The slot's saves then write the binding back instead of clearing it.
    """
    workspace = line.get("workspace")
    if isinstance(workspace, str) and workspace:
        slot.workspace = workspace
    stamp = line.get("crew_mode_agent")
    if isinstance(stamp, str) and stamp:
        slot.crew_mode_agent = stamp
    slot.agent_kind = agent_kind


def _seed_turn_timeout(state: DashboardState, slot: Any, meta: Optional[dict]) -> None:
    """Give a fresh slot linked to an existing transcript that transcript's turn time limit.

    *meta* is the transcript's readable metadata line, or ``None`` when it could
    not be read. Unread, the slot holds no limit of its own and is marked
    unhydrated, so its saves carry the on-disk value forward instead of
    replacing it with "follow the global". A live alias's limit stays either way.
    """
    from kiro_crew.dashboard.slot_persistence.metadata_values import _validate_turn_timeout_secs
    from kiro_crew.dashboard.transcript_binding import (
        mark_turn_timeout_unread,
        seed_turn_timeout_from_disk,
    )

    if meta is None:
        mark_turn_timeout_unread(state, slot)
        return
    seed_turn_timeout_from_disk(
        state, slot, _validate_turn_timeout_secs(meta.get("turn_timeout_secs"))
    )


def _read_line_status(log: Any, key: str) -> tuple[dict, bool, bool]:
    """The chat's metadata line, whether it is readable, and its effort marker. Blocking."""
    from kiro_crew.dashboard.chat_persistence import _has_validated_effort_marker

    meta, readable = log.get_metadata_status(key)
    marker = readable and _has_validated_effort_marker(meta.get("reasoning_effort"))
    return meta, readable, marker


def _mint_result_tab(
    state: DashboardState,
    name: str,
    origin: str,
    agent: str,
    agent_kind: str,
    execution: Any,
    line: Optional[dict],
    effort_marker: bool,
) -> Any:
    """Mint the result tab of a closed chat *origin* from the run's *execution* record.

    *agent* and *agent_kind* are the record's agent; *line* is the chat's readable
    metadata line, ``None`` when unread, and *effort_marker* the off-loop marker read
    for its effort. A tab that joins a live tab holding an agent (an earlier result
    tab on the same chat) keeps that tab's whole agent unit, store included, so
    neither the line's unit, older than a switch the live tab has not saved yet, nor
    the run's store is written; a lone tab gets the run's store. The line's model and
    effort apply likewise, unless a live tab holds a chosen model unit.
    """
    from kiro_crew.dashboard.slot_persistence.metadata_values import (
        _mark_source_links_off_unread,
        _restore_model_fields,
        _restore_source_links_off,
    )
    from kiro_crew.dashboard.tab_marks import seed_tab_marks
    from kiro_crew.dashboard.transcript_binding import (
        agent_holders,
        joined_agent_holder,
        live_model_outranks_disk,
        seed_project_line,
    )

    held = agent_holders(state)
    slot = state.get_or_create_slot(
        name=name, agent=agent, linked_session_key=origin, memory_mode=execution.memory_mode
    )
    _seed_turn_timeout(state, slot, line)
    if line is not None and not live_model_outranks_disk(state, slot):
        _restore_model_fields(slot, line, cfg=None, effort_marker=effort_marker)
    if not joined_agent_holder(slot, held):
        slot.memory_store = execution.store.legacy_name
        _seed_line_binding(slot, line or {}, agent_kind)
    # The chips-off switch comes from the same read, or stays on disk; the pin,
    # tags, colour and project directory are the line's, which a new tab starts
    # from and its saves write back.
    if line is not None:
        _restore_source_links_off(slot, line)
        seed_tab_marks(state, slot, line)
        seed_project_line(state, slot, line)
    else:
        _mark_source_links_off_unread(slot)
    return slot


async def inject_bound_workflow_result(
    state: DashboardState, run_id: str, snapshot: dict, *, on_injected=None
) -> bool:
    """Deliver using the run's captured identity without reselecting its memory."""
    import asyncio

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.execution_context import (
        bind_session_execution,
        execution_from_record,
        member_config_for_id,
        read_session_execution,
    )

    try:
        # The delivery appends to the originating tab's rows. A tab restored as a
        # sidebar row loads its window first, with the read off the loop; every
        # lookup below reads the slot again after this await.
        origin = snapshot.get("session_key", "")
        # Off the loop, before every lookup below. A chat has its floor from its birth on.
        takes_no_link = False
        if isinstance(origin, str) and origin:
            takes_no_link = await asyncio.to_thread(_origin_takes_no_link, run_id, origin.strip())
        getter = getattr(state, "get_slot", None)
        if isinstance(origin, str) and origin and callable(getter):
            # Right after a restart either tab may still be on its way back.
            for name in (_slot_key_from_session(origin), f"workflow-{run_id}"):
                if not await owed_tabs.until_settled(state, name):
                    logger.warning(
                        "workflow %s: the gateway stops before its chat is back; read the result"
                        " with workflow_result",
                        run_id,
                    )
                    return False
            live = getter(_slot_key_from_session(origin))
            if live is not None:
                await load_window_off_loop(live)
        execution = execution_from_record(snapshot, required=False)
        if execution is None:
            if snapshot.get("memory_store") or snapshot.get("member_id"):
                return False
            return inject_workflow_result(
                state, run_id, snapshot, on_injected=on_injected, takes_no_link=takes_no_link
            )
        origin = snapshot.get("session_key", "")
        if not isinstance(origin, str) or not origin:
            return False
        # Capture the live target before awaiting config/metadata I/O. Recheck
        # that same slot after the await rather than selecting another member.
        minted_line: Optional[dict] = None
        slot = state.get_slot(_slot_key_from_session(origin))
        if slot is not None:
            admitted = await asyncio.to_thread(read_session_execution, origin)
            if (
                state.get_slot(slot.key) is not slot
                or effective_session_key(slot) != origin
                or admitted is None
                or admitted.store != execution.store
                or getattr(slot, "memory_store", "") != execution.store.legacy_name
            ):
                return False
            if getattr(slot, "memory_mode", "persistent") != execution.memory_mode:
                return False
        else:
            if execution.memory_mode != "persistent":
                return False
            if takes_no_link:
                return _floored_origin_gets_no_tab(run_id)
            agent, agent_kind = execution.template_id, "template"
            if execution.member_id is not None:
                config = await asyncio.to_thread(KiroCrewConfig.load)
                agent, _ = member_config_for_id(config, execution.member_id)
                agent_kind = "member"
            fallback_name = ClearedName(f"workflow-{run_id}")
            slot = state.get_slot(fallback_name)
            if slot is not None and (
                getattr(slot, "linked_session_key", "") != origin
                or getattr(slot, "memory_store", "") != execution.store.legacy_name
                or getattr(slot, "memory_mode", "persistent") != execution.memory_mode
            ):
                return False
            # Test the ceiling before binding anything for a slot that will
            # not be created; the test runs again at the allocation below.
            if slot is None and _fallback_slot_at_cap(state, run_id):
                return False
            # Bind the original identity when the parent is absent.
            # The new visible slot inherits it before any provider can start.
            await asyncio.to_thread(bind_session_execution, origin, execution)
            # The transcript's own turn time limit is read before a fresh slot
            # exists, so the slot never saves "follow the global" over it.
            limit_meta: dict = {}
            limit_readable = effort_marker = False
            log = getattr(state, "conversation_log", None)
            if slot is None and log is not None:
                try:
                    limit_meta, limit_readable, effort_marker = await asyncio.to_thread(
                        _read_line_status, log, origin
                    )
                except Exception:  # noqa: BLE001 - an unread limit stays deferred below
                    limit_meta, limit_readable, effort_marker = {}, False, False
            if (
                state.get_slot(_slot_key_from_session(origin)) is not None
                or state.get_slot(fallback_name) is not slot
            ):
                return False
            if slot is None:
                if _fallback_slot_at_cap(state, run_id):
                    return False
                line = limit_meta if limit_readable else None
                slot = _mint_result_tab(
                    state, fallback_name, origin, agent, agent_kind, execution, line, effort_marker
                )
                minted_line = line or {}
            on_injected = None
        delivered = dict(snapshot)
        delivered["memory_mode"] = execution.memory_mode
        return inject_workflow_result(
            state,
            run_id,
            delivered,
            on_injected=on_injected,
            minted_line=minted_line,
            takes_no_link=takes_no_link,
        )
    except (OSError, ValueError, RuntimeError):
        return False
