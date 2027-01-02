"""A crewmate's worker reports back: its turn end wakes the crewmate's own thread.

``crew-mode.md``, "Conductor and worker". When a worker session the crewmate
created ends a turn, the gateway runs ONE hidden turn in the crewmate's pinned
thread (:func:`kiro_crew.dashboard.mate_welcome.dispatch_hidden_turn`) carrying a
bounded, scrubbed excerpt of the worker's reply as data (:func:`report_prompt`,
envelope ``[Worker report]``).

* **Only the crewmate's own workers**, linked in this process (``_lineage_minted``
  or ``_reports_to_creator``) or, after a restart or a revive, by the crew log's
  gateway-written session tree (:func:`_lineage_names`); transcript metadata
  alone wakes nobody. A
  crewmate's changed cron result reports the same way (:func:`note_cron_result`).
* **One wake per turn end, deferred while busy**: one pending entry per worker,
  delivered when the thread's own turn task ends, or when a thread that is not
  back yet is built (``owed_tabs.when_built``). A timer delivers it when a failed
  record write is retried (``mate_pending_writer``). Reports a usage limit held or
  refused start no turn by itself.
  Pending reports are held in memory and kept on disk while the bounded record
  has room; reports arriving after it is full remain in memory only. A worker
  turn that ends quietly
  (``nothing_to_do``, and no text written in the turn) reports nothing and
  wakes nobody, and neither does a crewmate's cron run that ends that way.

The same flush delivers a moved crewmate's one upgrade notice first
(:mod:`kiro_crew.mate_upgrade_notice`), the notice a thread owes once its
crewmate is set to another agent than the thread runs
(:func:`offer_rebind_notice`), then what the user did with the crewmate's
cards and commands (:func:`queue_user_action`,
:mod:`kiro_crew.dashboard.mate_user_actions`) as one ``[User action]`` turn,
then the reports, then the refs installed apps sent while the thread was busy
(:func:`app_wakes`, written by :mod:`kiro_crew.dashboard.app_bot_wake`) as one
turn with crew-log actor ``app``, so app wakes never hold a report back. The refs of
the owner's own program wait in the same store under a name no app can have and run
as their own turn (:mod:`kiro_crew.dashboard.crew_api_owner_bot_wake`); of the two,
what has waited longer goes first.
After a person's Stop (:func:`hold_after_stop`) the flush starts nothing until
the next turn starts in the thread (a person's message, a scheduled check-in, a
cron or patrol turn, a queued entry; :func:`release_stop_hold`), and that turn's
end delivers what was held. A spent usage limit holds reports until its reset
(:func:`mate_limited_reports._limit_holds`), and a report wake it refused leaves them owed
(:func:`mate_limited_reports._owe_again`) for the next ask (``ask_flush``).
Per-gateway state lives on the dashboard state object, never in module globals.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from kiro_crew import crewmate_prompts
from kiro_crew import members as members_mod
from kiro_crew import memory_startup
from kiro_crew.dashboard import mate_limited_reports as limited
from kiro_crew.dashboard import mate_pending_reports, mate_pending_writer, owed_tabs

logger = logging.getLogger(__name__)

#: The envelope a worker report opens with.
WORKER_REPORT_PREFIX = "[Worker report]"

#: How much of a worker's reply one report carries.
MAX_REPORT_CHARS = 4000
#: How long the single writer waits before retrying a failed write.
PENDING_WRITE_RETRY_SECS = mate_pending_writer.PENDING_WRITE_RETRY_SECS
#: How long an adopt waits for the kept record to drop a deleted Bot's reports.
HANDOVER_WRITE_TIMEOUT_SECS = 30.0

_BEGIN = "<<<worker reply"
_END = ">>>end of worker reply"

_PREAMBLE = crewmate_prompts.text("wake.preamble")

_GUIDANCE = crewmate_prompts.text("worker_report.guidance")


_MISSING_CAPABILITY_CHARS = 240
_LINE_DECORATION = " \t*_`#>-"


def _missing_capability_line(missing: str) -> str:
    """The line under a worker's gap: find it and raise the card."""
    return crewmate_prompts.fill("worker_report.missing_capability", missing=missing)


def missing_capability(text: str) -> str:
    """What a worker's reply says it was missing, from its ``MISSING CAPABILITY:`` line, else ``""``.

    The line may carry Markdown emphasis or a quote mark; the text after the
    prefix is cut to a bounded length. *text* is the already scrubbed excerpt.
    """
    from kiro_crew.mate_worker import MISSING_CAPABILITY_PREFIX

    prefix = MISSING_CAPABILITY_PREFIX.casefold()
    for line in text.splitlines():
        bare = line.strip(_LINE_DECORATION)
        if bare.casefold().startswith(prefix):
            what = bare[len(prefix) :].strip(_LINE_DECORATION)
            return " ".join(what.split())[:_MISSING_CAPABILITY_CHARS] or "(not named)"
    return _blocked_for_a_tool(text)


#: A step the worker says it could not do...
_BLOCKED = re.compile(r"\b(?:blocked|cannot|can't|can not|unable|could not|couldn't)\b", re.I)
#: ...for want of a named tool or server: "no issuetracker tool", "without the jira server".
_LACKED_TOOL = re.compile(
    r"\b(?:no|without|lacks?|lacking|missing)\s+(?:an?\s+|the\s+)?([A-Za-z][\w.-]{1,40})\s+"
    r"(?:tool|tools|server|mcp server)\b",
    re.I,
)


def _blocked_for_a_tool(text: str) -> str:
    """The gap a worker states in prose instead of the ``MISSING CAPABILITY:`` line.

    Round-5 Cove: "Step 2: blocked on issuetracker (no issuetracker tool)". Narrow on
    purpose: a line that says a step is blocked (or could not be done) AND names the
    tool or server it lacked. ``"the issuetracker tool"`` for that line, else ``""``.
    """
    for line in text.splitlines():
        if not _BLOCKED.search(line):
            continue
        lacked = _LACKED_TOOL.search(line)
        if lacked:
            noun = lacked.group(0).split()[-1].lower()
            return f"the {lacked.group(1)} {noun} (in the worker's words: {line.strip(_LINE_DECORATION)})"[
                :_MISSING_CAPABILITY_CHARS
            ]
    return ""


def is_crewmate_thread(slot: Any) -> bool:
    """Whether *slot* is a crewmate's own pinned thread on this gateway."""
    agent = getattr(slot, "agent", "")
    return (
        slot is not None
        and getattr(slot, "mode", "") == members_mod.DM_SLOT_MODE
        and isinstance(agent, str)
        and bool(agent)
        and agent != "default"
        and getattr(slot, "executor", "") != "remote"
    )


def _lineage_names(slot_key: str, creator_key: str) -> bool:
    """Whether the crew log's session tree names *creator_key* as *slot_key*'s parent.

    The gateway writes that edge at the child's first turn from its in-process
    witness, never from transcript metadata, so it survives a restart and a revive
    where the in-memory witness does not. An unknown tree (crew log off, projection
    unseeded) answers False. No I/O (``session_tree._slot_tree_parent``).
    """
    from kiro_crew.dashboard.session_control_parts.session_tree import _slot_tree_parent

    try:
        known, parent, _ = _slot_tree_parent(slot_key)
    except Exception:  # noqa: BLE001 - an unreadable tree attests nothing
        return False
    return bool(known) and parent == creator_key


def _attested_creator_key(slot: Any) -> str:
    """The session *slot*'s own record and a gateway witness both name as its creator, or ``""``."""
    creator_key = getattr(slot, "_created_by", "") or ""
    if not isinstance(creator_key, str) or not creator_key:
        return ""
    witnessed = getattr(slot, "_lineage_minted", False) or getattr(
        slot, "_reports_to_creator", False
    )
    if not witnessed and not _lineage_names(slot.key, creator_key):
        return ""
    return creator_key


def reporting_creator(state: Any, slot: Any) -> Any:
    """The crewmate thread *slot*'s turn end reports to, else ``None``."""
    creator_key = _attested_creator_key(slot)
    creator = state.get_slot(creator_key) if creator_key else None
    if creator is None or creator is slot or not is_crewmate_thread(creator):
        return None
    return creator


def _bound_elsewhere(slug: str, key: str, agent: str) -> bool:
    """Whether *slug*'s DM binding now names another thread or another Bot than thread
    *key* of *agent*. A missing or unreadable binding answers no. Blocking IO."""
    binding = members_mod.read_dm_binding(slug)
    if not isinstance(binding, dict):
        return False
    member = binding.get("member")
    return binding.get("slot_key") != key or (member is not None and member != agent)


def page_line(slug: str) -> str:
    """The line that sends a worker report's news to crewmate *slug*'s Dashboard page.

    A worker report is where a dispatched job's state changes, and the check-ins that
    otherwise ask for the page (``goal_reminder``) run only with a goal and a switch
    on. So the wake names the page's own fields: a page in force with fields the
    crewmate writes gets ``worker_report.dashboard_fields`` naming them; a tab still
    on the suggestions page gets ``dashboard_agentic.SUGGESTIONS_LINE``, the turn
    block's build-your-page line. No line with ``agent.crew_panel`` off (no page
    tools), or for a page whose every field is folded. TOTAL: a page that
    cannot be read costs the line. Blocking IO.
    """
    if not slug:
        return ""
    try:
        from kiro_crew import dashboard_agentic

        if not members_mod.crew_panel_enabled():
            return ""
        if dashboard_agentic.tab_shows_suggestions(slug):
            return dashboard_agentic.SUGGESTIONS_LINE
        page = dashboard_agentic.page_in_force(slug)
        if page is None:
            return ""
        names = sorted(dashboard_agentic.agentic_fields(page[1]))
    except Exception:
        logger.debug("worker report for %s: page lookup failed", slug, exc_info=True)
        return ""
    if not names:
        return ""
    return crewmate_prompts.fill("worker_report.dashboard_fields", fields=", ".join(names))


def board_line(member: str, mounted: bool | None = None) -> str:
    """The line that sends a worker-report wake to the rest of *member*'s board.

    A busy Bot spends most of its turns on worker reports, and a stale item or an
    unanswered report raises its own wake only once, so the report turn is where
    the rest of the board gets read. Only for a Bot whose chat mounts the work
    ledger (``member_mate_tools.member_has_ledger_tools``) and holds the dispatch
    tools the patrol rule teaches: *mounted* is the live session's own answer
    (:func:`dispatch_mounted`), and with no live answer the configured one decides
    (``goal_reminder.member_has_session_tools``), the same gate the operating-mode
    block uses. TOTAL. Blocking IO.
    """
    from kiro_crew.dashboard.goal_reminder import member_has_session_tools
    from kiro_crew.member_mate_tools import member_has_ledger_tools

    try:
        ledger = bool(member) and member_has_ledger_tools(member)
        held = ledger and (mounted if mounted is not None else member_has_session_tools(member))
    except Exception:
        logger.debug("worker report for %s: ledger lookup failed", member, exc_info=True)
        return ""
    return crewmate_prompts.text("worker_report.board") if held else ""


def dispatch_mounted(state: Any, slot: Any) -> bool | None:
    """Whether the live session on *slot* took the dispatch mount, or None when unknown.

    The live provider's ``member_dispatch_mounted``, which the composer that built
    its MCP array records. Attribute reads only, so it is safe on the loop; any
    failure answers None.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key

    try:
        get_provider = getattr(getattr(state, "sessions", None), "get_provider", None)
        provider = get_provider(effective_session_key(slot)) if get_provider is not None else None
        mounted = getattr(provider, "member_dispatch_mounted", None)
    except Exception:
        logger.debug("dispatch mount read failed for %s", getattr(slot, "key", ""), exc_info=True)
        return None
    return mounted if isinstance(mounted, bool) else None


def with_page(prompt: str, page: str) -> str:
    """*prompt* (:func:`report_prompt`) closed by *page* (:func:`page_line`), when any."""
    return f"{prompt}\n\n{page}" if page else prompt


def _excerpt(text: str) -> tuple[str, bool]:
    from kiro_crew.member_goals import scrub_text

    clean = scrub_text(text).strip().replace(_END, "")
    if len(clean) <= MAX_REPORT_CHARS:
        return clean, False
    return clean[:MAX_REPORT_CHARS].rstrip(), True


def report_prompt(
    reports: list[dict[str, Any]],
    member: str = "",
    *,
    worker_spec: dict[str, Any] | None = None,
    sign_ins: dict[str, tuple[list[str], str]] | None = None,
    links: dict[str, str] | None = None,
) -> str:
    """The hidden turn that hands crewmate *member* its workers' latest replies.

    The wake loop reads *member*'s *worker_spec* off the event loop and passes it
    in, which picks the servers a report names as ones
    its worker could not use (``mate_capability_catalog.unusable_line``), and
    *sign_ins* (:func:`_sign_ins`): per worker key, the servers that wait for a
    person to sign in and where that person does it, one line under that report
    (``mate_capability_catalog.sign_in_line``). *links* (:func:`_session_links`):
    per worker key, the link that opens that session beside the thread; without
    it, the path each report stores (:func:`_record_report`).
    """
    from kiro_crew.mate_capability_catalog import sign_in_line, unusable_line

    lines = [WORKER_REPORT_PREFIX + " " + _PREAMBLE.rstrip(), ""]
    for report in reports:
        turns = report["turns"]
        ended = (
            crewmate_prompts.text("worker_report.ended_one")
            if turns == 1
            else crewmate_prompts.fill("worker_report.ended_many", turns=turns)
        )
        lines.append(
            crewmate_prompts.fill(
                "worker_report.session", title=report["title"], key=report["key"], ended=ended
            )
        )
        link = report.get("link", "") if links is None else links.get(report["key"], "")
        if link:
            lines.append(crewmate_prompts.fill("worker_report.session_link", url=link))
        text, cut = _excerpt(report["reply"])
        cut = cut or bool(report.get("cut"))
        if not text:
            lines.append(crewmate_prompts.text("worker_report.no_reply"))
        else:
            lines.append(
                crewmate_prompts.text("worker_report.latest") + (", cut short:" if cut else ":")
            )
            lines.extend([_BEGIN, text, _END])
            missing = missing_capability(text)
            if missing:
                lines.append(_missing_capability_line(missing))
        unusable = unusable_line(worker_spec or {}, report.get("unusable") or {})
        if unusable:
            lines.append(unusable)
        names, where = (sign_ins or {}).get(report["key"], ([], ""))
        if names:
            lines.append(sign_in_line(names, where))
        lines.append("")
    lines.append(_GUIDANCE)
    return "\n".join(lines)


def _worker_spec(member: str) -> dict[str, Any]:
    """*member*'s worker spec, or ``{}`` when it cannot be read. Blocking."""
    from kiro_crew.mate_capability_catalog import worker_spec

    try:
        return worker_spec(member)
    except Exception:  # noqa: BLE001 - an unreadable spec names no server; the report still goes
        logger.debug("worker report for %s: worker spec unreadable", member, exc_info=True)
        return {}


def _sign_in_told(state: Any) -> dict[str, set[str]]:
    """Per Bot thread, the servers a wake already named as waiting for a sign-in.

    A server is named once per thread, until a worker session of that Bot reports
    it ready (:func:`_record_report`). Held in memory: a restart names it again.
    """
    told = getattr(state, "_mate_sign_in_told", None)
    if not isinstance(told, dict):
        told = {}
        state._mate_sign_in_told = told
    return told


def _sign_ins(
    state: Any, thread_key: str, reports: list[dict[str, Any]], worker_spec: dict[str, Any]
) -> dict[str, list[str]]:
    """Per worker key, the servers its report names as waiting for a sign-in, not yet told.

    Only servers *worker_spec* mounts (``mate_capability_catalog.sign_in_servers``),
    each once across *reports*: one sign-in serves every worker of the Bot, since a
    remote server's sign-in is kept per url, not per session. Only a worker with a
    chat on this gateway, the place the owner signs in: a scheduled run's report
    (``note_cron_result``) has none and keeps the plain unusable line. No I/O.
    """
    from kiro_crew.mate_capability_catalog import sign_in_servers

    told = _sign_in_told(state).get(thread_key, set())
    seen: set[str] = set()
    out: dict[str, list[str]] = {}
    for report in reports:
        if state.get_slot(report["key"]) is None:
            continue
        names = [
            name
            for name in sign_in_servers(worker_spec, report.get("unusable") or {})
            if name not in told and name not in seen
        ]
        if names:
            seen.update(names)
            out[report["key"]] = names
    return out


def _sign_in_where(keys: list[str]) -> dict[str, str]:
    """Per worker key, where its owner signs in: the worker chat's dashboard link. Blocking.

    The link is built like the code channel board's (``board.links.link_builder``):
    the configured dashboard origin, or the tunnel when ``slack.use_tunnel_url`` opts
    in, and NEVER a click token, because the wake's reply is mirrored to a Slack
    thread or Discord DM other people may read. It opens the chat only for someone
    already signed in to the dashboard. With no configured origin the chat is named
    by its session key instead.
    """
    from kiro_crew.slack.code_channels.board.links import link_builder

    link = link_builder()
    where: dict[str, str] = {}
    for key in keys:
        url = link(key)
        where[key] = (
            crewmate_prompts.fill("worker_report.sign_in_link", url=url)
            if url
            else crewmate_prompts.fill("worker_report.sign_in_key", key=key)
        )
    return where


def _session_links(reports: list[dict[str, Any]], origin: str, *, mirrored: bool) -> dict[str, str]:
    """Per worker key, the link its report hands the Bot (:func:`_record_report`). No I/O.

    The Bot's reply also goes to the Slack thread or Discord DM *mirrored* from its
    thread, where a dashboard path opens nothing: there the path is put over *origin*
    (``dashboard.urls.configured_link_origin``), and with no origin the report gives none and names the
    session by its key. An unmirrored thread is passed no *origin*: its report gets
    the path, which the dashboard always opens in place.
    """
    return {
        report["key"]: origin + report["link"]
        for report in reports
        if report.get("link") and (origin or not mirrored)
    }


def _mirrored(state: Any, slot: Any) -> bool:
    """Whether thread *slot*'s replies also go to a Slack thread or Discord DM. No I/O.

    Both deliveries are stored under the thread's session key, not its slot key, and
    each is sent on its own: the non-Slack mirror binding (``get_mirror_link``) and the
    Slack thread link (``get_slack_link``). Either counts unless the owner disconnected
    it, which keeps its binding but stops its replies; each reads its own pause check
    (``mirror_is_paused``, ``slack_mirror_is_paused``), as its delivery does. A session
    store without one of the readers has none of that delivery.
    """
    from kiro_crew.dashboard.chat_utils_slack_options import (
        mirror_is_paused,
        slack_mirror_is_paused,
    )
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    sessions = getattr(state, "sessions", None)
    session_key = effective_session_key(slot)
    get_mirror_link = getattr(sessions, "get_mirror_link", None)
    link = get_mirror_link(session_key) if get_mirror_link is not None else None
    binding = link is not None and link.channel_type != "slack"
    if binding and not mirror_is_paused(state, session_key):
        return True
    get_slack_link = getattr(sessions, "get_slack_link", None)
    thread = get_slack_link is not None and all(get_slack_link(session_key))
    return thread and not slack_mirror_is_paused(state, session_key)


def _pending(state: Any) -> dict[str, dict[str, dict[str, Any]]]:
    pending = getattr(state, "_mate_wakes", None)
    if not isinstance(pending, dict):
        pending = {}
        state._mate_wakes = pending
    return pending


def _delivering(state: Any) -> dict[str, dict[str, dict[str, Any]]]:
    """Report batches taken from the pending map until dispatch is decided, or until
    their Bot is removed (:func:`forget_reports_of`)."""
    delivering = getattr(state, "_mate_wakes_delivering", None)
    if not isinstance(delivering, dict):
        delivering = {}
        state._mate_wakes_delivering = delivering
    return delivering


def _pending_generation(state: Any) -> int:
    """The generation of the current in-memory pending map."""
    return mate_pending_writer.generation(state)


def _pending_changed(state: Any) -> int:
    """Wake the one writer after a caller changes the pending map."""
    return mate_pending_writer.changed(state)


async def _written(state: Any, generation: int) -> bool:
    """Whether the writer durably recorded *generation*."""
    return await mate_pending_writer.written(state, generation)


async def _shielded_written(state: Any, generation: int) -> tuple[bool, bool]:
    """Observe the writer result even when the flush caller is cancelled."""
    return await _shielded(_written(state, generation))


async def _written_then_bound_elsewhere(
    state: Any, generation: int, slug: str, key: str, agent: str
) -> tuple[bool, bool]:
    """``(landed, bound elsewhere)``: the delivery write's result, then, once it landed,
    whether *slug*'s binding has left thread *key* (:func:`_bound_elsewhere`)."""
    landed = await _written(state, generation)
    moved = bool(slug) and landed and await asyncio.to_thread(_bound_elsewhere, slug, key, agent)
    return landed, moved


async def _shielded(work: Any) -> tuple[Any, bool]:
    """``(result, cancelled)`` of *work*, run to its end even when the caller is cancelled."""
    waiter = asyncio.create_task(work)
    cancelled = False
    while True:
        try:
            return await asyncio.shield(waiter), cancelled
        except asyncio.CancelledError:
            if waiter.cancelled():
                raise
            cancelled = True


async def restore_pending_reports(state: Any) -> None:
    """Start the record owner and schedule every pending thread. Never raises."""
    try:
        state._mate_pending_restore_gate = not getattr(state, "_mate_wakes_taken_back", False)
        mate_pending_writer.start(state)
        # The writer's first step performs the read. Yield until that step has
        # either merged the file or armed its retry.
        await asyncio.sleep(0)
    except Exception:
        logger.warning("pending worker reports could not be restored", exc_info=True)
        return
    for key in list(_pending(state)):
        schedule_flush(state, key)


async def offer_notices_then_restore_reports(state: Any) -> None:
    """The start's notice pass (:func:`offer_upgrade_notices`), then the kept reports'
    read-back (:func:`restore_pending_reports`): a thread owed a notice has it queued
    before a kept report can be given. Never raises."""
    await offer_upgrade_notices(state)
    await restore_pending_reports(state)


async def drain_pending_writes(state: Any) -> bool:
    """Bound shutdown on the latest write requested by pending reports."""
    return await mate_pending_writer.drain(state)


def _tasks(state: Any) -> dict[str, asyncio.Task[Any]]:
    tasks = getattr(state, "_mate_wake_tasks", None)
    if not isinstance(tasks, dict):
        tasks = {}
        state._mate_wake_tasks = tasks
    return tasks


def app_wakes(state: Any) -> dict[str, dict[str, list[str]]]:
    """App wakes waiting on each thread: thread key -> app name -> refs, in arrival order.

    A name with a colon is no app's: it holds the owner's program's refs
    (``crew_api_owner_bot_wake.is_owner_entry``).
    """
    wakes = getattr(state, "_mate_app_wakes", None)
    if not isinstance(wakes, dict):
        wakes = {}
        state._mate_app_wakes = wakes
    return wakes


def _take_app_refs(state: Any, key: str, taken: dict[str, list[str]]) -> None:
    """Remove *taken*'s refs from *key*'s held wakes, keeping any that arrived since."""
    held = app_wakes(state).get(key)
    if not held:
        return
    for app, refs in taken.items():
        left = [r for r in held.get(app, []) if r not in refs]
        if left:
            held[app] = left
        else:
            held.pop(app, None)
    if not held:
        app_wakes(state).pop(key, None)


def _notices(state: Any) -> set[str]:
    """Threads whose claimed upgrade notice is still to be delivered."""
    notices = getattr(state, "_mate_notices", None)
    if not isinstance(notices, set):
        notices = set()
        state._mate_notices = notices
    return notices


def _notice_prompts(state: Any) -> dict[str, str]:
    """The prompt of each thread's claimed upgrade notice, when it names what changed."""
    prompts = getattr(state, "_mate_notice_prompts", None)
    if not isinstance(prompts, dict):
        prompts = {}
        state._mate_notice_prompts = prompts
    return prompts


def _kept_notices(state: Any) -> dict[str, str]:
    """Threads whose claimed kept notice (its prompt) is still to be delivered."""
    kept = getattr(state, "_mate_kept_notices", None)
    if not isinstance(kept, dict):
        kept = {}
        state._mate_kept_notices = kept
    return kept


#: The envelope the hidden rebind-notice turn opens with.
REBIND_NOTICE_PREFIX = "[Agent change]"


def _rebind_notices(state: Any) -> dict[str, str]:
    """Threads whose rebind notice (its prompt) is still to be delivered."""
    rebind = getattr(state, "_mate_rebind_notices", None)
    if not isinstance(rebind, dict):
        rebind = {}
        state._mate_rebind_notices = rebind
    return rebind


def offer_rebind_notice(state: Any, slot: Any, agent: str, recorded_agent: str) -> None:
    """Have crewmate thread *slot* tell its user it keeps running *recorded_agent*.

    Its crewmate is now set to *agent*, which a new chat runs
    (:mod:`kiro_crew.dashboard.member_rebind_notice`). Offered from inside the
    thread's turn; the flush scheduled here waits for that turn to end and then
    runs one hidden turn, and a thread whose turn has no task to wait on gets it
    at a later turn end (:func:`note_turn_end`). A later offer replaces one not
    yet delivered. Held in memory only: a restart before the delivery loses it,
    and the thread's notice row stays.
    """
    _rebind_notices(state)[slot.key] = REBIND_NOTICE_PREFIX + crewmate_prompts.fill(
        "rebind_notice", agent=agent, recorded=recorded_agent
    )
    schedule_flush(state, slot.key)


def _user_actions(state: Any) -> dict[str, list[str]]:
    """Each thread's queued ``[User action]`` lines (:mod:`mate_user_actions`), oldest first."""
    queued = getattr(state, "_mate_user_actions", None)
    if not isinstance(queued, dict):
        queued = {}
        state._mate_user_actions = queued
    return queued


def _user_action_drops(state: Any) -> dict[str, int]:
    """How many of each thread's oldest ``[User action]`` lines the cap let go."""
    drops = getattr(state, "_mate_user_action_drops", None)
    if not isinstance(drops, dict):
        drops = {}
        state._mate_user_action_drops = drops
    return drops


def queue_user_action(state: Any, key: str, line: str, *, once: bool = False) -> bool:
    """Queue *line* for crewmate thread *key* and schedule its delivery.

    Delivered with every other line queued by then as one hidden turn once the
    thread is idle (:func:`_flush`): a busy thread is never steered. At most
    ``mate_user_actions.MAX_PENDING_LINES`` lines wait; the oldest is dropped, and
    the count of dropped lines is said once in that turn.
    With *once*, a line already waiting on that thread is not queued a second time.
    """
    from kiro_crew.dashboard.mate_user_actions import MAX_PENDING_LINES

    slot = state.get_slot(key)
    if slot is None or not is_crewmate_thread(slot) or not line:
        return False
    lines = _user_actions(state).setdefault(key, [])
    if once and line in lines:
        return True
    lines.append(line)
    over = len(lines) - MAX_PENDING_LINES
    if over > 0:
        del lines[:over]
        drops = _user_action_drops(state)
        drops[key] = drops.get(key, 0) + over
    schedule_flush(state, key)
    return True


def _notice_checked(state: Any) -> set[str]:
    checked = getattr(state, "_mate_notice_checked", None)
    if not isinstance(checked, set):
        checked = set()
        state._mate_notice_checked = checked
    return checked


async def offer_upgrade_notice(state: Any, slot: Any) -> bool:
    """Queue crewmate thread *slot*'s upgrade notice when it owes one. Once per thread.

    The notice is claimed on disk before it is queued, so it is posted at most
    once ever; a restart between the claim and the delivery loses it, which is
    the safe direction.
    """
    if not is_crewmate_thread(slot) or slot.key in _notice_checked(state):
        return False
    _notice_checked(state).add(slot.key)
    from kiro_crew.mate_upgrade_notice import (
        claim_kept_notice,
        claim_notice_prompt,
        claim_policy_notice,
    )

    binding = await asyncio.to_thread(members_mod.read_dm_binding_for_slot, slot.key)
    slug = members_mod.slug_from_dm_slot_key(slot.key)
    if not binding or binding.get("member") != slot.agent or not slug:
        return False
    prompt = await asyncio.to_thread(claim_notice_prompt, slug, slot.agent)
    if prompt:
        _notices(state).add(slot.key)
        _notice_prompts(state)[slot.key] = prompt
    # Owed when a start put back the restrictions an earlier upgrade dropped
    # (``mate_policy_repair``); delivered after a moved notice still owed, which
    # it corrects. Else a crewmate the migration left where it was says why, once.
    kept, held = await asyncio.to_thread(claim_policy_notice, slug, slot.agent)
    if held:
        _notify_held(state, slot.agent)
    if not kept and not prompt:
        kept = await asyncio.to_thread(claim_kept_notice, slug, slot.agent)
    if kept:
        _kept_notices(state)[slot.key] = kept
    elif not prompt:
        return False
    schedule_flush(state, slot.key)
    return True


def _notify_held(state: Any, name: str) -> None:
    """Put one bell note for Bot *name* whose limits now ask a person, and keep asking."""
    from urllib.parse import quote

    try:
        state.notify(
            "agent",
            "A Bot now asks before some actions",
            f"Some limits set for {name} could not be applied as written. It now asks "
            "you before each action they cover, and it keeps asking. Approve or decline "
            "each one when it asks.",
            url=f"/members?member={quote(name, safe='')}",
            i18n={"id": "bot_limits_held", "params": {"name": name}},
        )
    except Exception:  # noqa: BLE001 - the chat notice still carries it
        logger.warning("held-limits bell note failed for %r", name, exc_info=True)


async def offer_upgrade_notices(state: Any) -> None:
    """Offer every open crewmate thread its upgrade notice. Never raises."""
    for slot in list(getattr(state, "_slots", {}).values()):
        try:
            await offer_upgrade_notice(state, slot)
        except Exception:
            logger.warning(
                "upgrade notice check failed for %s", getattr(slot, "key", "?"), exc_info=True
            )


def _stop_holds(state: Any) -> set[str]:
    """Threads a person stopped from the dashboard, until the next turn starts in one."""
    holds = getattr(state, "_mate_stop_holds", None)
    if not isinstance(holds, set):
        holds = set()
        state._mate_stop_holds = holds
    return holds


def hold_after_stop(state: Any, slot: Any) -> None:
    """A person pressed Stop on *slot*: a crewmate thread starts no wake turn for now."""
    if is_crewmate_thread(slot):
        from kiro_crew.dashboard import crew_api_owner_bot_wake

        _stop_holds(state).add(slot.key)
        slot._person_stops = getattr(slot, "_person_stops", 0) + 1
        crew_api_owner_bot_wake.note_stop(state, slot)


def release_stop_hold(state: Any, key: str) -> None:
    """A new turn starts in thread *key*: end its hold, schedule the delivery for that turn's end.

    The flush waits on that turn whatever its depth, as on any busy thread
    (:func:`_flush`); an upgrade or kept notice keeps its own rule, the next idle
    turn end. A thread that held nothing starts no task.
    """
    holds = _stop_holds(state)
    if key in holds:
        holds.remove(key)
        schedule_flush(state, key)


def stop_held(state: Any, key: str) -> bool:
    """Whether a person's Stop holds thread *key* (:func:`hold_after_stop`)."""
    return key in _stop_holds(state)


def wake_held(state: Any, key: str, slot: Any) -> bool:
    """Whether no wake may start in thread *key*: a person's Stop or a Bot's Pause holds it,
    or a Resume still runs, which continues the stopped turn first, or the remote credential
    that woke the Bot is not known to work.

    What is pending stays: the thread's next turn end, the end of Resume, or the answer about
    the credential schedules it again.
    """
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import remote_woken

    return (
        stop_held(state, key)
        or (slot is not None and (crew_pause.holds_slot(slot) or crew_pause.resume_running(key)))
        or remote_woken.holds_wake(state, key)
    )


def forget_reports_of(state: Any, slug: str) -> list[str]:
    """Drop the reports held for every thread of Bot *slug*, and those whose removal write
    runs, and have the record rewritten; the thread keys dropped. A wake already sent is left
    to its turn, and a limit that refuses that turn does not make it owed again
    (``limited.forget_bot``)."""
    limited.forget_bot(state, slug)
    gone = []
    for held in (_pending(state), _delivering(state)):
        for key in [k for k in held if members_mod.slug_from_dm_slot_key(k) == slug]:
            held.pop(key)
            gone += [key] if key not in gone else []
    if gone:
        mate_pending_writer.changed(state)
        logger.info("dropped the worker reports of removed Bot %r (%d thread(s))", slug, len(gone))
    return gone


async def hand_over_thread(state: Any, thread_key: str) -> bool:
    """Drop what deleted Bot thread *thread_key* holds before another Bot takes the key.

    A Bot that adopts a deleted Bot's kept memory store derives the same thread key.
    A delete that closed no worker (the CLI's) leaves the deleted Bot's reports held
    here and in the kept record, and its workers running. So the reports held for the
    key go, the kept ones too once the writer reads the record (``_merge_loaded``),
    and the open sessions it created, including those a restore holds until the
    session tree confirms the thread as their creator, and those that sent the reports
    held or out for delivery, are fenced: what they report later is never held. The fence
    is kept in the record, so it outlives a restart, and lifts for a worker the thread
    sends to again (:func:`lift_fence`), which now works for the adopting Bot. Called
    once the thread is closed, so it starts no worker after the fence is built. A
    scheduled run's session is not fenced: the schedule outlives the delete under the
    same member id, so its later runs are the adopting Bot's. Returns whether the
    record has dropped them and keeps every fenced key, so the adopt is refused
    rather than leaving them for the next start.
    """
    from kiro_crew.dashboard.snapshot_commit import slots_with_a_close_in_flight

    fenced = [
        key
        for key, slot in [
            *list(getattr(state, "_slots", {}).items()),
            *slots_with_a_close_in_flight(state),
        ]
        if thread_key
        in (getattr(slot, "_created_by", ""), getattr(slot, "_unconfirmed_creator", ""))
    ]
    # A batch out for delivery is the deleted Bot's too: dropped below, so the record this
    # call waits for does not keep it. ``_flush`` starts no turn for a batch that is gone.
    for batch in (_pending(state).get(thread_key), _delivering(state).get(thread_key)):
        fenced += [
            entry["key"]
            for worker, entry in (batch or {}).items()
            if isinstance(entry.get("key"), str) and not worker.startswith("cron:")
        ]
    fence_kept = _add_fenced_workers(state, fenced)
    limited.forget_thread(state, thread_key)  # what its running wake carries is not owed
    _handed_over(state).add(thread_key)
    counts = _hand_over_counts(state)
    counts[thread_key] = counts.get(thread_key, 0) + 1
    going = _delivering(state).pop(thread_key, None)
    if _pending(state).pop(thread_key, None) or going:
        logger.info("dropped the worker reports of deleted Bot thread %s", thread_key)
    generation = mate_pending_writer.changed(state)
    try:
        landed = await asyncio.wait_for(
            mate_pending_writer.written(state, generation), HANDOVER_WRITE_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        return False
    if not fence_kept:
        # A worker fenced in memory only would report to the adopting Bot after a
        # restart, so the adopt is refused rather than acknowledged.
        logger.warning(
            "the hand-over fence of deleted Bot thread %s does not fit the kept record",
            thread_key,
        )
    return landed and fence_kept


def _handed_over(state: Any) -> set[str]:
    """Thread keys :func:`hand_over_thread` handed to another Bot. Held in memory."""
    keys = getattr(state, "_mate_handed_over_threads", None)
    if not isinstance(keys, set):
        keys = set()
        state._mate_handed_over_threads = keys
    return keys


def _hand_over_counts(state: Any) -> dict[str, int]:
    """How many times each thread key was handed over in this process."""
    counts = getattr(state, "_mate_hand_over_counts", None)
    if not isinstance(counts, dict):
        counts = {}
        state._mate_hand_over_counts = counts
    return counts


def hand_over_count(state: Any, thread_key: str) -> int:
    """How many times *thread_key* was handed over, so a send can tell one came since."""
    return _hand_over_counts(state).get(thread_key, 0) if thread_key else 0


def _fenced_workers(state: Any) -> set[str]:
    """Every session fenced for this process, including memory-only keys."""
    fenced = getattr(state, "_mate_fenced_workers", None)
    if not isinstance(fenced, set):
        fenced = set()
        state._mate_fenced_workers = fenced
    return fenced


def _durable_fenced_workers(state: Any) -> set[str]:
    """The bounded subset of fenced sessions kept across a restart."""
    fenced = getattr(state, "_mate_durable_fenced_workers", None)
    if not isinstance(fenced, set):
        fenced = set()
        state._mate_durable_fenced_workers = fenced
    return fenced


def _add_fenced_workers(state: Any, keys: list[str]) -> bool:
    """Fence *keys* in memory and admit each to the independent durable bound.

    Returns whether every key is in the kept fence, so it outlives a restart.
    """
    memory = _fenced_workers(state)
    durable = _durable_fenced_workers(state)
    for key in keys:
        if key in durable:
            continue
        # A key fenced in memory only by an earlier, refused hand-over is admitted
        # again, so a retry can use room the kept fence has gained since.
        memory.add(key)
        if len(key) > mate_pending_reports.MAX_FENCE_KEY_CHARS:
            logger.warning(
                "hand-over fence key is too long for the kept record: %s stays in memory only",
                key,
            )
            continue
        if len(durable) >= mate_pending_reports.MAX_FENCED_KEYS:
            # shortcut: the cap fixes the fence's disk size, and the adopt past it is
            # refused. Upgrade to a compact indexed record if real hand-overs can leave
            # more live workers than this.
            logger.warning(
                "hand-over fence reached its kept-key limit: %s stays in memory only",
                key,
            )
            continue
        durable.add(key)
    return all(key in durable for key in keys)


def _lifted_before_read_back(state: Any) -> set[str]:
    """The workers a send lifted before the record, and the fence in it, was read back."""
    lifted = getattr(state, "_mate_fence_lifted_before_read_back", None)
    if not isinstance(lifted, set):
        lifted = set()
        state._mate_fence_lifted_before_read_back = lifted
    return lifted


def lift_fence(state: Any, key: str) -> int | None:
    """Hold worker *key*'s reports again and return the requested write generation.

    Before read-back, the generation covers both reading the stored fence and writing
    its subtraction. ``None`` means no durable fence held the key.
    """
    in_flight = _lift_generations(state)
    if not getattr(state, "_mate_wakes_taken_back", False):
        lifted = _lifted_before_read_back(state)
        if key in lifted:
            return in_flight.get(key)
        lifted.add(key)
        _fenced_workers(state).discard(key)
        _durable_fenced_workers(state).discard(key)
        in_flight[key] = mate_pending_writer.changed(state)
        return in_flight[key]
    fenced = _fenced_workers(state)
    durable = _durable_fenced_workers(state)
    was_durable = key in durable
    fenced.discard(key)
    durable.discard(key)
    if was_durable:
        in_flight[key] = mate_pending_writer.changed(state)
        logger.info("lifted the hand-over fence of %s: its creator thread sent to it", key)
    # A repeat send waits on the same write as the send that lifted the key.
    return in_flight.get(key)


def _lift_generations(state: Any) -> dict[str, int]:
    """The write generation that removes each lifted key from the record, until it lands."""
    generations = getattr(state, "_mate_fence_lift_generations", None)
    if not isinstance(generations, dict):
        generations = {}
        state._mate_fence_lift_generations = generations
    return generations


def forget_written_lifts(state: Any, through: int) -> None:
    """Drop the lift entries a write through generation *through* has kept on disk."""
    generations = _lift_generations(state)
    for key in [key for key, wanted in generations.items() if wanted <= through]:
        del generations[key]


def has_pending_report(state: Any, key: str) -> bool:
    """Whether a worker report waits for thread *key* or is being removed."""
    return bool(_pending(state).get(key) or _delivering(state).get(key))


def has_pending(state: Any, key: str) -> bool:
    """Whether anything waits for the flush of thread *key*."""
    return bool(app_wakes(state).get(key) or _pending(state).get(key)) or goes_before_wakes(
        state, key
    )


def goes_before_wakes(state: Any, key: str) -> bool:
    """Whether a report, an answer or a notice waits, which :func:`_flush` sends before
    any app's or program's wake. A report that was never sent and waits for an ask is none."""
    passed = limited.wakes_may_pass(state, key) and not limited._may_send_held(
        state, key, state.get_slot(key)
    )
    return bool(
        (_pending(state).get(key) and not passed)
        or _delivering(state).get(key)
        or _user_actions(state).get(key)
        or key in _notices(state)
        or key in _kept_notices(state)
        or key in _rebind_notices(state)
    )


def _idle(slot: Any) -> bool:
    """No turn runs and nothing queued would start one: a held restored card
    waits for a person, so it does not keep a wake waiting."""
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry

    return not slot.running and not holds_sendable_entry(getattr(slot, "_queue", None))


def _fenced(state: Any, key: str, slot: Any) -> bool:
    """A read in :func:`_flush` ended on a thread that is not *slot*'s to run now. True when
    another thread now holds *key*: the flush runs again on it, since nothing else would
    for what waits there. While *slot*'s close is still going on it may yet be refused, so
    the owner's waiting refs are looked at again later."""
    from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake

    current = state.get_slot(key)
    if current is not None and current is not slot:
        return True
    if current is slot and getattr(slot, "is_closing", False):
        owner_wake._look_again(state)
    return False


def _again(state: Any) -> set[str]:
    """The keys whose flush was asked for while one already ran."""
    again = getattr(state, "_crewmate_flush_again", None)
    if again is None:
        again = set()
        state._crewmate_flush_again = again
    return again


async def _flush(state: Any, key: str) -> bool:
    """Deliver *key*'s pending reports as one hidden turn once the thread is idle."""
    from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
    from kiro_crew.dashboard import wake_lineage
    from kiro_crew.dashboard.mate_welcome import (
        app_is_stopping,
        dispatch_hidden_turn,
        hidden_turn_language,
        with_language,
    )
    from kiro_crew.dashboard.member_message_notes import thread_url
    from kiro_crew.dashboard.state import is_turn_interrupted, load_window_off_loop

    while True:
        # Every turn below but the app wake carries the language sentence of
        # wake.preamble and the notice texts, which names the configured tag once
        # one is set (mate_welcome.with_language). A config read, so it runs off the loop,
        # only when an idle thread is owed such a turn, and before the checks
        # below read the thread again.
        language, language_read = "", False
        current = state.get_slot(key)
        if current is not None and _idle(current) and goes_before_wakes(state, key):
            language, language_read = (
                await asyncio.to_thread(
                    hidden_turn_language, "", getattr(current, "reply_language", "")
                ),
                True,
            )
        # The last read before the owner's turn below, and before any return, so a held
        # thread's owner refs end too when their Bot is gone. With none waiting this
        # returns without a wait.
        runnable = await owner_wake.settle(state, key)
        slot = state.get_slot(key)
        if language_read and (slot is not current or getattr(slot, "is_closing", False)):
            # The same fence as after the report reads below: the thread the language was
            # read for was closed or replaced during these two reads, so nothing starts
            # and what is pending stays.
            return _fenced(state, key, current)
        if not language_read and slot and _idle(slot) and goes_before_wakes(state, key):
            continue  # owed such a turn only since `settle`: the next pass reads the tag
        reports = _pending(state).get(key)
        held = app_wakes(state).get(key) or {}
        if reports and slot and not limited._may_send_held(state, key, slot):
            # Held: it, and the wakes behind a limit, wait for an ask after the hold (ask_flush).
            reports = None
            if not limited.wakes_may_pass(state, key):
                held = {}
        apps = {app: refs for app, refs in held.items() if not owner_wake.is_owner_entry(app)}
        # What has waited longer goes first: the owner's program's refs, or the apps'.
        first = next((name for name in held if name in apps or name in runnable), "")
        owner = "" if first in apps else first
        actions = _user_actions(state).get(key)
        owed = (
            key in _notices(state)
            or key in _kept_notices(state)
            or key in _rebind_notices(state)
            or bool(held)
        )
        if not (reports or owed or actions) or slot is None or not is_crewmate_thread(slot):
            # Nothing to say, or the thread is gone: what is pending stays, and
            # the thread's next turn end schedules this again.
            return False
        if app_is_stopping(state):
            # A restart cuts the worker whose turn end brought us here; a wake
            # started now would be cut too and leave the crewmate's thread
            # reading as interrupted. Nothing is popped.
            return False
        if wake_held(state, key, slot):
            # A person stopped this thread: all of it waits for the end of the
            # next turn that starts in it. A paused Bot's waits for Resume.
            return False
        if _idle(slot) and key in _notices(state):
            # The upgrade notice goes first, as its own turn; the loop then
            # waits on that turn before any report follows.
            from kiro_crew.mate_upgrade_notice import NOTICE_PROMPT

            _notices(state).discard(key)
            prompt = with_language(
                _notice_prompts(state).pop(key, NOTICE_PROMPT), language, in_thread=True
            )
            dispatch_hidden_turn(state, slot, prompt, human_seen=False, sound_automation=True)
            logger.info("upgrade notice started on %s", key)
            continue
        if _idle(slot) and key in _kept_notices(state):
            dispatch_hidden_turn(
                state,
                slot,
                with_language(_kept_notices(state).pop(key), language, in_thread=True),
                human_seen=False,
                sound_automation=True,
            )
            logger.info("kept notice started on %s", key)
            continue
        if _idle(slot) and key in _rebind_notices(state):
            dispatch_hidden_turn(
                state,
                slot,
                with_language(_rebind_notices(state).pop(key), language, in_thread=True),
                human_seen=False,
            )
            logger.info("rebind notice started on %s", key)
            continue
        if _idle(slot) and actions:
            # What the user did with the crewmate's cards or commands: its own
            # turn, before any worker report, so a report never reads as news
            # the user's answer already made stale.
            from kiro_crew.dashboard.handlers import guide_turn_origin as turn_origin
            from kiro_crew.dashboard.mate_user_actions import prompt as user_action_prompt

            _user_actions(state).pop(key, None)
            not_listed = _user_action_drops(state).pop(key, 0)
            answered = turn_origin.take_answered_cards(state, key)
            if dispatch_hidden_turn(
                state,
                slot,
                with_language(user_action_prompt(actions, not_listed), language, in_thread=True),
                human_seen=False,
            ):
                turn_origin.note_card_answer_turn(state, slot, answered)
            logger.info("user action note started on %s (%d line(s))", key, len(actions))
            continue
        if _idle(slot) and owner and not reports:
            if getattr(slot, "is_closing", False):
                # A close is under way and may yet be refused: the refs stay.
                return _fenced(state, key, slot)
            if not owner_wake.start_turn(state, slot, owner):
                # A pause landed first: the refs stay, and Resume schedules this again.
                return False
            continue
        if _idle(slot) and apps and not reports:
            # Waiting reports go first (below), so a steady run of app wakes
            # cannot hold a worker's report back.
            from kiro_crew.dashboard.app_bot_wake import left_chat, still_granted, wake_prompt

            # A ref held while the Bot was busy goes only to an app that still holds
            # `wake` and this Bot now: the files are read off the loop, in one call, the
            # grant last. The read runs on a copy: a wake that arrives meanwhile is added to the
            # live entry, stays there, and is checked on the next pass.
            slug = members_mod.slug_from_dm_slot_key(key) or ""
            snapshot = {app: list(refs) for app, refs in apps.items()}

            def _read() -> tuple[bool, dict[str, list[str]]]:
                # In a chat the Bot has left nothing runs.
                moved = left_chat(slug, key)
                return moved, {} if moved else still_granted(slug, snapshot)

            moved, granted = await asyncio.to_thread(_read)
            if (
                state.get_slot(key) is not slot
                or not is_crewmate_thread(slot)
                or getattr(slot, "is_closing", False)
                or wake_held(state, key, slot)
            ):
                # The same fence as the report turn below: the thread was closed,
                # replaced or stopped during the read, so nothing starts and the refs stay.
                return _fenced(state, key, slot)
            dropped = {app: refs for app, refs in snapshot.items() if app not in granted}
            if dropped:
                _take_app_refs(state, key, dropped)
                logger.info(
                    "app wake on %s dropped for %s: %s",
                    key,
                    sorted(dropped),
                    "the Bot has another chat now" if moved else "no longer granted",
                )
            if not granted or not _idle(slot) or goes_before_wakes(state, key):
                # A turn started, or one that goes first came due, during the read: the
                # refs keep their place.
                continue
            _take_app_refs(state, key, granted)
            apps = granted
            # The app's Bot wake is its own automation: quiet, though app turns chime.
            dispatch_hidden_turn(
                state, slot, wake_prompt(apps), human_seen=False, actor="app", sound_automation=True
            )
            logger.info("app wake started on %s (%s)", key, ", ".join(sorted(apps)))
            continue
        if reports and getattr(state, "_mate_pending_restore_gate", False):
            # The saved copy must merge before a new report can be removed. The
            # merge schedules every key after startup has taken the record back.
            return False
        if reports and _idle(slot):
            # Off the loop: a thread rebuilt at a start has not read its rows yet, and the
            # cut-turn and limit checks below read them.
            await load_window_off_loop(slot)
        if (
            reports
            and not held
            and _idle(slot)
            and mate_pending_writer.all_from_record(reports)
            and is_turn_interrupted(getattr(slot, "messages", []))
        ):
            # The stop cut this thread's own turn. The restart's resume continues it,
            # or the person does, and that turn's end schedules this again. A report's
            # turn in front of it would leave the cut turn without an answer and take
            # its Resume away. News of this process, a report or an app's wake, starts
            # a turn here as it does without a kept report, and brings that one along.
            return _fenced(state, key, slot)
        # The Dashboard line reads the page store: off the loop, before the idle check.
        slug = (members_mod.slug_from_dm_slot_key(key) or "") if reports else ""
        page = await asyncio.to_thread(page_line, slug) if slug else ""
        board = (
            await asyncio.to_thread(board_line, slot.agent, dispatch_mounted(state, slot))
            if reports
            else ""
        )
        page = "\n\n".join(part for part in (board, page) if part)
        # Only a mirrored thread's session links go over the origin (_session_links),
        # so only a mirrored thread reads it: a config read, off the loop, before the
        # lines below read the batch. The dispatch reads the mirror state again.
        from kiro_crew.dashboard.urls import configured_link_origin

        origin = (
            await asyncio.to_thread(configured_link_origin)
            if reports and _mirrored(state, slot)
            else ""
        )
        # A report naming servers its worker session could not use is matched
        # against the worker's spec, a file read, so that runs off the loop too.
        worker_spec = None
        if reports and any(r.get("unusable") for r in reports.values()):
            worker_spec = await asyncio.to_thread(_worker_spec, slot.agent)
        # A server waiting for a sign-in gets where its owner signs in: the
        # link reads the config, so it is built off the loop too.
        sign_in_names = (
            _sign_ins(state, key, list(reports.values()), worker_spec)
            if reports and worker_spec
            else {}
        )
        sign_in_where = (
            await asyncio.to_thread(_sign_in_where, list(sign_in_names)) if sign_in_names else {}
        )
        if sign_in_names and (
            not reports
            or _sign_ins(state, key, list(reports.values()), worker_spec or {}) != sign_in_names
        ):
            # A worker's report changed during the read (it signed in, or a new
            # one arrived): build the lines again from what is held now.
            continue
        if reports and (
            _pending(state).get(key) is not reports
            or state.get_slot(key) is not slot
            or not is_crewmate_thread(slot)
            or getattr(slot, "is_closing", False)
            or wake_held(state, key, slot)
        ):
            # The thread was closed, replaced or stopped during the read, or its
            # reports were dropped (its Bot was deleted): no wake on it, and what is
            # still pending stays for the thread's next turn end.
            return _fenced(state, key, slot)
        # A rebind notice is offered from inside the thread's own turn, and the
        # turn-end tail schedules app wakes before that turn has released the
        # slot, so both wait for the turn to end; the other notices wait for a
        # later turn end to schedule them again.
        if not reports and not held and not actions and key not in _rebind_notices(state):
            return False
        if reports and _idle(slot) and not language_read:
            # The thread went idle during the reads above: the next pass reads the tag.
            continue
        if reports and _idle(slot) and not memory_startup.memory_prepared():
            # A turn is refused while memory is not prepared, and the removal below
            # would lose the batch: it stays pending and kept. A preparation still
            # under way is waited for; a failed or stopped one leaves the batch for
            # the next start.
            try:
                await memory_startup.wait_for_memory_preparation(
                    lambda: getattr(state, "memory_startup_task", None), bounded=False
                )
            except memory_startup.MemoryStartupUnavailable:
                return False
            if not memory_startup.memory_prepared():
                return False
            continue
        if reports and _idle(slot):
            if limited._limit_holds(slot) or limited._held_when_asked(state, key):
                # A wake now would meet the same spent limit, or the reads above ran past
                # the reset of the hold the asking event came in. The reports, and the wakes
                # behind them, wait for an ask after the hold (ask_flush).
                limited.mark_held(state, key)
                return False
            # The record keeps the batch, marked as one whose turn is starting, until just
            # before its prompt goes to the model (``limited.before_send``): a crash
            # before that leaves it for the next start, and one after it can never deliver
            # it twice. A wake a usage limit refuses owes it again
            # (``limited._owe_again``), so a refusal the Bot had in fact received can
            # deliver it twice.
            generation = mate_pending_writer.take_for_delivery(state, key, reports)
            limited.taken(state, key)
            if generation is None:
                # Shutdown closed removals before observing pending work. The saved
                # report stays pending for the next process.
                return False
            if generation == 0:
                continue
            try:
                # The binding is read last, after that write and with no await
                # before the dispatch: a Bot deleted and made again under this name while
                # this thread stayed open has bound its new thread, and these reports are
                # the old Bot's, which a turn here would run under the new Bot's agent.
                (landed, moved), cancelled = await _shielded(
                    _written_then_bound_elsewhere(state, generation, slug, key, slot.agent)
                )
                if _delivering(state).get(key) is not reports:
                    # Its Bot was removed during the write, and the batch with it.
                    if cancelled:
                        raise asyncio.CancelledError
                    return False
                waited = False
                declined = (
                    cancelled
                    or not landed
                    or moved
                    or _user_actions(state).get(key)
                    or key in _notices(state)
                    or key in _kept_notices(state)
                    or key in _rebind_notices(state)
                    or state.get_slot(key) is not slot
                    or not is_crewmate_thread(slot)
                    or getattr(slot, "is_closing", False)
                    or wake_held(state, key, slot)
                    or not _idle(slot)
                    or (waited := limited._limit_holds(slot))
                )
                if declined:
                    restore_generation = mate_pending_writer.return_from_delivery(
                        state, key, reports
                    )
                    await _shielded_written(state, restore_generation)
                    if cancelled:
                        raise asyncio.CancelledError
                    if waited or limited._limit_holds(slot):
                        limited.mark_held(state, key)
                    return _fenced(state, key, slot)
                for worker, report in reports.items():
                    # A session's report from before this thread was back (_report_to_creator).
                    # A scheduled run's (note_cron_result) has no link: it is none of the
                    # Bot's sessions.
                    if not worker.startswith("cron:") and not report.get("link"):
                        mate_pending_writer.grow(report, link=thread_url(slot.agent, worker))
                mirrored = _mirrored(state, slot)
                superseded = _superseded_turns(state, key, reports)
                told = [
                    {**report, "turns": report["turns"] + superseded.get(worker, 0)}
                    for worker, report in reports.items()
                ]
                prompt = with_page(
                    with_language(
                        report_prompt(
                            told,
                            slot.agent,
                            worker_spec=worker_spec,
                            sign_ins={
                                worker: (names, sign_in_where.get(worker, ""))
                                for worker, names in sign_in_names.items()
                            },
                            links=_session_links(
                                list(reports.values()),
                                origin if mirrored else "",
                                mirrored=mirrored,
                            ),
                        ),
                        language,
                        in_thread=True,
                    ),
                    page,
                )
                started = dispatch_hidden_turn(
                    state, slot, prompt, human_seen=False, sound_automation=True
                )
                if started is False:
                    restore_generation = mate_pending_writer.return_from_delivery(
                        state, key, reports
                    )
                    await _shielded_written(state, restore_generation)
                    return False
                wake_lineage.note_report_turn(state, slot, tuple(reports))
                signs_in = {name for names in sign_in_names.values() for name in names}
                if signs_in:
                    _sign_in_told(state).setdefault(key, set()).update(signs_in)
                logger.info("worker report woke %s (%d worker(s))", key, len(reports))
                unsent = limited._unsent(state)
                for other, (older, *_rest) in limited._carried(state).items():
                    # A chat closed under this key may still carry older reports of these
                    # workers: refused later, they would reach the Bot after the newer ones.
                    kept = other in unsent and not unsent[other].leaving
                    for worker in reports.keys() & older.keys() if other.key == key else ():
                        mate_pending_writer.take_over(reports[worker], older.pop(worker), kept=kept)
                limited.note_wake(state, slot, reports, signs_in, prompt)
                return False
            finally:
                if _delivering(state).get(key) is reports:
                    _delivering(state).pop(key, None)
        task = getattr(slot, "task", None)
        if not isinstance(task, asyncio.Future) or task.done():
            return False
        _turn_waits(state)[key] = slot  # nothing is held: schedule_flush may cancel this
        try:
            await asyncio.wait({task})
        finally:
            if _turn_waits(state).get(key) is slot:
                _turn_waits(state).pop(key, None)


def _superseded_turns(state: Any, key: str, reports: dict[str, Any]) -> dict[str, int]:
    """The turn ends of older reports from the workers in *reports* that a chat closed under
    *key* still carries: the wake going out now counts them, as it takes them over."""
    turns: dict[str, int] = {}
    for other, (older, *_rest) in limited._carried(state).items():
        for worker in reports.keys() & older.keys() if other.key == key else ():
            turns[worker] = turns.get(worker, 0) + older[worker]["turns"]
    return turns


def _turn_waits(state: Any) -> dict[str, Any]:
    """The keys whose flush waits on a turn's end, and the thread it waits on."""
    return vars(state).setdefault("_crewmate_flush_turn_waits", {})


def flush_reads(state: Any, key: str) -> bool:
    """Whether *key*'s flush runs and waits on no turn: it may have taken what the next turn
    gets already, so a ref that arrives now can go in the one after."""
    return key in _tasks(state) and key not in _turn_waits(state)


def _keep(state: Any, task: asyncio.Task[Any]) -> None:
    """Hold *task* in the state's background set so it is not collected mid-flight."""
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def schedule_flush(state: Any, key: str) -> None:
    """Start *key*'s flush, or, when one already runs, have it run once more after it
    ends: the one running may be reading for a thread that has since been replaced."""
    tasks = _tasks(state)
    running = tasks.get(key)
    if running is not None and not running.done():
        waited = _turn_waits(state).get(key)
        if waited is None or waited is state.get_slot(key):
            _again(state).add(key)
            return
        # It waits on the turn of a chat that left the table: a new one starts now.
        del tasks[key], _turn_waits(state)[key]
        running.cancel()

    async def run() -> None:
        again = False
        try:
            again = await _flush(state, key)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("worker report for %s failed", key, exc_info=True)
        finally:
            if tasks.get(key) is task:
                tasks.pop(key, None)
        if key in _again(state):
            _again(state).discard(key)
            again = True
        if again:
            schedule_flush(state, key)

    task = asyncio.get_running_loop().create_task(run())
    tasks[key] = task


def _record_report(
    state: Any,
    thread_key: str,
    key: str,
    title: str,
    reply: str,
    mcp_report: dict[str, Any] | None = None,
    *,
    worker: str = "",
    link: str = "",
) -> int:
    """Hold worker *key*'s latest reply for crewmate thread *thread_key*.

    One entry per worker (*worker*, else *key*), replaced and counted by its
    later turn ends; the entry names *key*, the session that ended, and its
    *link* when it has one. The reply is held as its excerpt (at most
    :data:`MAX_REPORT_CHARS`) with a cut flag, and beside it the servers the
    worker session's *mcp_report* says it cannot use
    (``mate_capability_catalog.session_unusable``). The async writer owns
    persistence; this returns the generation that contains the report.
    """
    from kiro_crew.mate_capability_catalog import session_unusable

    if key in _fenced_workers(state):
        logger.info("dropped a report from %s, a worker of a deleted Bot", key)
        return _pending_generation(state)
    reports = _pending(state).setdefault(thread_key, {})
    limited.ask_flush(state, thread_key, state.get_slot(thread_key))
    worker = worker or key
    prior = reports.get(worker)
    text, cut = _excerpt(reply)
    entry = {
        "key": key,
        "title": title,
        "reply": text,
        "cut": cut,
        "turns": (prior["turns"] + 1) if prior else 1,
        "unusable": session_unusable(mcp_report),
        **({"link": link} if link else {}),
    }
    if prior is not None:
        mate_pending_writer.carry_durable(entry, prior)
    mate_pending_writer.mark_durable(state, thread_key, worker, entry)
    reports[worker] = entry
    # A server this worker's session reports ready is signed in: a later
    # sign-in it waits for is news again.
    ready = (mcp_report or {}).get("ready")
    told = _sign_in_told(state).get(thread_key)
    if told and isinstance(ready, list):
        told.difference_update(name for name in ready if isinstance(name, str))
    generation = _pending_changed(state)
    schedule_flush(state, thread_key)
    return generation


def _is_jobs_own_cron_key(job: Any, session_key: str) -> bool:
    """Whether *session_key* is a key ``build_cron_session_context`` mints for *job*."""
    stable = f"cron:{getattr(job, 'id', '')}"
    return bool(getattr(job, "id", "")) and (
        session_key == stable or session_key.startswith(stable + ":")
    )


async def note_cron_result(
    state: Any,
    job: Any,
    session_key: str,
    reply_text: str,
    *,
    mcp_report: dict[str, Any] | None = None,
    quiet_end: bool = False,
) -> bool:
    """Report a crewmate's scheduled turn to its thread, as one of its workers. Never raises.

    The caller decides the result CHANGED; this decides whose it is, from
    attested state only: *session_key* is *job*'s own ``cron:`` key, its capture
    names ``job.member_id``, and the turn ran on that crewmate's worker. Then it
    takes the worker path, with *mcp_report* (the cron session's own MCP report
    payload, :func:`provider_mcp_payload`) standing in for the worker slot's.
    *quiet_end* is the caller's verdict that the run ended on ``nothing_to_do``
    with no reply text: a quiet run reports nothing and leaves a report already
    pending as it was, as a worker's quiet turn end does (:func:`note_turn_end`).
    Returns whether a report was recorded.
    """
    if quiet_end:
        return False
    try:
        member = getattr(job, "member_id", "") or ""
        if not isinstance(member, str) or not member or not _is_jobs_own_cron_key(job, session_key):
            return False
        from kiro_crew.execution_context import execution_from_record
        from kiro_crew.mate_worker import cron_worker_execution, is_own_worker_execution

        record = getattr(job, "execution_context", None)
        if not isinstance(record, dict):
            return False
        execution = execution_from_record({"execution_context": record})
        if execution.member_id != member:
            return False
        # Either shape is that crewmate's worker turn: a job its worker created
        # captured the worker's own record, and one its chat (or 1.0) created
        # captured a member selection the fire runs on the worker.
        if not is_own_worker_execution(execution) and (
            await asyncio.to_thread(cron_worker_execution, execution) is None
        ):
            return False
        binding = await asyncio.to_thread(members_mod.read_dm_binding, member)
        thread_key = binding.get("slot_key") if isinstance(binding, dict) else ""
        if thread_key:
            # Right after a restart the thread may still be on its way back.
            await owed_tabs.wait_for_tab(state, thread_key, owed_tabs.WORK_WAIT_SECONDS)
        thread = state.get_slot(thread_key) if thread_key else None
        if thread is None or not is_crewmate_thread(thread):
            return False
        title = crewmate_prompts.fill("worker_report.cron_title", name=getattr(job, "name", ""))
        # A stateless job keys each run apart; its runs are still one worker.
        generation = _record_report(
            state,
            thread.key,
            session_key,
            title,
            reply_text or "",
            mcp_report,
            worker=f"cron:{job.id}",
        )
        await asyncio.shield(_written(state, generation))
        return True
    except Exception:
        logger.warning("cron report for %s failed", session_key, exc_info=True)
        return False


def provider_mcp_payload(provider: Any) -> dict[str, Any] | None:
    """*provider*'s own session MCP report payload, or None. Never raises.

    Read through the declared ``LLMProvider.mcp_session_report`` contract; a
    provider that keeps no report, one whose read fails, and a payload that is
    not a dict all read as no report.
    """
    try:
        report = provider.mcp_session_report() if provider is not None else None
        payload = report.payload() if report is not None else None
    except Exception:  # noqa: BLE001 - a missing report is never worth a lost wake
        logger.debug("Failed to read the session MCP report", exc_info=True)
        return None
    return payload if isinstance(payload, dict) else None


def _report_to_creator(state: Any, slot: Any, reply_text: object) -> bool:
    """Record worker *slot*'s turn end for its crewmate; whether it has one to report to.

    A crewmate whose thread is still coming back after a restart gets the report once it is
    there. It is kept on disk from now on like any other, so a stop before that loses nothing.
    """
    creator = reporting_creator(state, slot)
    creator_key = _attested_creator_key(slot) if creator is None else creator.key
    if creator is None and not (
        members_mod.slug_from_dm_slot_key(creator_key) and owed_tabs.owes(state, creator_key)
    ):
        return False
    from kiro_crew.dashboard.member_message_notes import thread_url

    worker = slot.key
    _record_report(
        state,
        creator_key,
        worker,
        slot.display_title,
        reply_text if isinstance(reply_text, str) else "",
        slot.mcp_report_payload(),
        # Opens this session in the Bot's side panel, beside its thread. It names the Bot, so
        # a thread that is not back yet has it from its flush.
        link=thread_url(creator.agent, worker) if creator is not None else "",
    )
    if creator is not None:
        return True

    owed_tabs.ask(state, creator_key)
    owed_tabs.when_built(state, creator_key, lambda: schedule_flush(state, creator_key))
    return True


def note_turn_end(
    state: Any, slot: Any, reply_text: str | None, *, quiet_end: bool = False
) -> None:
    """Called once at the end of every top-level turn. Never raises.

    A worker's turn end records its report for its crewmate and schedules the
    wake; *reply_text* is ``None`` for a turn that ended before it reached the
    model, which reports nothing. *quiet_end* is an applied ``nothing_to_do``
    ending a turn that wrote no reply text: a quiet cycle, which reports nothing
    either and leaves a report already pending as it was. A
    crewmate thread's own turn end schedules the delivery of anything still
    pending for it.
    """
    try:
        from kiro_crew.messaging.driver import strip_steering_markers

        # A steer ack is protocol, so a quiet end that folded a steer is still quiet.
        quiet = quiet_end and not strip_steering_markers(reply_text or "").strip()
        reports = reply_text is not None and not quiet
        if reports and _report_to_creator(state, slot, reply_text):
            return
        if is_crewmate_thread(slot):
            if state.get_slot(slot.key) is slot:  # a closed chat's late end asks for nothing
                limited.ask_flush(state, slot.key, slot)
            limited._owe_again(state, slot)
            if has_pending(state, slot.key):
                schedule_flush(state, slot.key)
            if slot.key not in _notice_checked(state):
                # A thread that was not open at startup is offered its notice here.
                _keep(
                    state, asyncio.get_running_loop().create_task(offer_upgrade_notice(state, slot))
                )
    except Exception:
        logger.warning(
            "worker report bookkeeping failed for %s", getattr(slot, "key", "?"), exc_info=True
        )
