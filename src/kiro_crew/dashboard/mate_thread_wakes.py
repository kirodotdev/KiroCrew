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
  delivered when the thread's own turn task ends, never on a timer, never twice.
  Pending reports live in memory. A worker turn that ends quietly
  (``nothing_to_do``, and no text written in the turn) reports nothing and
  wakes nobody, and neither does a crewmate's cron run that ends that way.
* **One wake per worker event**: a report whose ``work_report`` a delivered
  ``[work-ledger wake]`` already brought the thread is dropped
  (:func:`_seen_by_ledger_wake`).

The same flush delivers a moved crewmate's one upgrade notice first
(:mod:`kiro_crew.mate_upgrade_notice`), the notice a thread owes once its
crewmate is set to another agent than the thread runs
(:func:`offer_rebind_notice`), then what the user did with the crewmate's
cards and commands (:func:`queue_user_action`,
:mod:`kiro_crew.dashboard.mate_user_actions`) as one ``[User action]`` turn,
then the reports, then the refs installed apps sent while the thread was busy
(:func:`app_wakes`, written by :mod:`kiro_crew.dashboard.app_bot_wake`) as one
turn with crew-log actor ``app``, so app wakes never hold a report back.
After a person's Stop (:func:`hold_after_stop`) the flush starts nothing until
the next turn starts in the thread (a person's message, a scheduled check-in, a
cron or patrol turn, a queued entry; :func:`release_stop_hold`), and that turn's
end delivers what was held.
Per-gateway state lives on the dashboard state object, never in module globals.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from kiro_crew import crewmate_prompts
from kiro_crew import members as members_mod

logger = logging.getLogger(__name__)

#: The envelope a worker report opens with.
WORKER_REPORT_PREFIX = "[Worker report]"

#: How much of a worker's reply one report carries.
MAX_REPORT_CHARS = 4000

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


def reporting_creator(state: Any, slot: Any) -> Any:
    """The crewmate thread *slot*'s turn end reports to, else ``None``."""
    creator_key = getattr(slot, "_created_by", "") or ""
    if not isinstance(creator_key, str) or not creator_key:
        return None
    witnessed = getattr(slot, "_lineage_minted", False) or getattr(
        slot, "_reports_to_creator", False
    )
    if not witnessed and not _lineage_names(slot.key, creator_key):
        return None
    creator = state.get_slot(creator_key)
    if creator is None or creator is slot or not is_crewmate_thread(creator):
        return None
    return creator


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
) -> str:
    """The hidden turn that hands crewmate *member* its workers' latest replies.

    The wake loop reads *member*'s *worker_spec* off the event loop and passes it
    in, which picks the servers a report names as ones
    its worker could not use (``mate_capability_catalog.unusable_line``), and
    *sign_ins* (:func:`_sign_ins`): per worker key, the servers that wait for a
    person to sign in and where that person does it, one line under that report
    (``mate_capability_catalog.sign_in_line``).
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


def _pending(state: Any) -> dict[str, dict[str, dict[str, Any]]]:
    pending = getattr(state, "_mate_wakes", None)
    if not isinstance(pending, dict):
        pending = {}
        state._mate_wakes = pending
    return pending


def _tasks(state: Any) -> dict[str, asyncio.Task[Any]]:
    tasks = getattr(state, "_mate_wake_tasks", None)
    if not isinstance(tasks, dict):
        tasks = {}
        state._mate_wake_tasks = tasks
    return tasks


def app_wakes(state: Any) -> dict[str, dict[str, list[str]]]:
    """App wakes waiting on each thread: thread key -> app name -> refs, in arrival order."""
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


def _put_back_app_refs(state: Any, key: str, refs_by_app: dict[str, list[str]]) -> None:
    """Hold *refs_by_app* on *key* again, ahead of any ref that arrived since."""
    held = app_wakes(state).setdefault(key, {})
    for app, refs in refs_by_app.items():
        held[app] = refs + [r for r in held.get(app, []) if r not in refs]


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
        _stop_holds(state).add(slot.key)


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
    """Whether no wake may start in thread *key*: a person's Stop or a Bot's Pause holds it.

    What is pending stays: the thread's next turn end, or Resume, schedules it again.
    """
    from kiro_crew import crew_pause

    return stop_held(state, key) or (slot is not None and crew_pause.holds_slot(slot))


def _idle(slot: Any) -> bool:
    return not slot.running and not getattr(slot, "_queue", None)


#: Entries one ledger-dedupe table keeps; the oldest goes first. A Bot's board holds
#: at most 32 items, and the worker table is emptied at each worker turn end.
_MAX_LEDGER_ENTRIES = 64


def _bounded(table: dict[str, Any], key: str, value: Any) -> None:
    """Set *table*[*key*] as its newest entry, dropping the oldest past the bound."""
    table.pop(key, None)
    table[key] = value
    while len(table) > _MAX_LEDGER_ENTRIES:
        table.pop(next(iter(table)))


def _state_dict(state: Any, name: str) -> dict[str, Any]:
    table = getattr(state, name, None)
    if not isinstance(table, dict):
        table = {}
        setattr(state, name, table)
    return table


def ledger_seq(state: Any) -> int:
    """The next number in this gateway's one order of report commits and wake turn starts.

    A counter rather than a clock: two events on a coarse clock (about 16 ms on
    Windows) read the same time, and then neither can be said to come first.
    """
    seq = int(getattr(state, "_mate_ledger_seq", 0) or 0) + 1
    state._mate_ledger_seq = seq
    return seq


def note_ledger_report(state: Any, worker_key: str, item_id: str, at: int) -> None:
    """Worker *worker_key* filed a ``work_report`` on *item_id*; *at* is :func:`ledger_seq`
    read right after the store commit, so a wake turn started after it reads that report.

    Its turn end tags its report with it (:func:`note_turn_end`).
    """
    if worker_key and item_id:
        _bounded(_state_dict(state, "_mate_ledger_reports"), worker_key, (item_id, at))


def note_ledger_wake(state: Any, thread_key: str, text: str) -> None:
    """A turn carrying ``[work-ledger wake]`` *text* started on crewmate thread *thread_key*.

    Held until that turn ends; a turn the model answered marks each item its
    report briefs name as seen at its start (:func:`_land_ledger_wakes`).
    """
    from kiro_crew.ledger_wake import report_wake_items

    items = report_wake_items(text)
    if not items or not is_crewmate_thread(state.get_slot(thread_key)):
        return
    now = ledger_seq(state)
    sent = _state_dict(state, "_mate_ledger_wakes_sent").setdefault(thread_key, {})
    for item_id in items:
        _bounded(sent, item_id, now)


def _land_ledger_wakes(state: Any, thread_key: str, answered: bool) -> None:
    """Thread *thread_key*'s turn ended: the wakes it carried are seen, if the model answered it."""
    sent = _state_dict(state, "_mate_ledger_wakes_sent").pop(thread_key, None)
    if not sent or not answered:
        return
    seen = _state_dict(state, "_mate_ledger_seen").setdefault(thread_key, {})
    for item_id, at in sent.items():
        _bounded(seen, item_id, at)


def _seen_by_ledger_wake(state: Any, thread_key: str, report: dict[str, Any]) -> bool:
    """Whether *report* only repeats a ``[work-ledger wake]`` this thread's Bot already had.

    True when the worker's turn filed a ``work_report`` and a wake naming that item
    started a turn of this thread after the report's commit, and the model answered
    that turn, so its ledger reads saw the report. A report
    that names a capability gap or a server the worker could not use stays: the
    wake carries neither.
    """
    ledger = report.get("ledger")
    if not ledger or report.get("unusable") or missing_capability(report.get("reply", "")):
        return False
    item_id, at = ledger
    seen_at = _state_dict(state, "_mate_ledger_seen").get(thread_key, {}).get(item_id)
    return seen_at is not None and seen_at > at


def _drop_seen_reports(state: Any, key: str) -> None:
    """Drop thread *key*'s pending reports a work-ledger wake already delivered."""
    reports = _pending(state).get(key)
    if not reports:
        return
    for worker, report in list(reports.items()):
        if _seen_by_ledger_wake(state, key, report):
            reports.pop(worker)
            logger.info(
                "worker report from %s on %s dropped (%d reply chars): a work-ledger wake "
                "already delivered it",
                report.get("key", worker),
                key,
                len(report.get("reply") or ""),
            )
    if not reports:
        _pending(state).pop(key, None)


async def _flush(state: Any, key: str) -> None:
    """Deliver *key*'s pending reports as one hidden turn once the thread is idle."""
    from kiro_crew.dashboard.mate_welcome import (
        app_is_stopping,
        dispatch_hidden_turn,
        hidden_turn_language,
        with_language,
    )

    while True:
        # A report a work-ledger wake already brought this Bot costs no second turn.
        _drop_seen_reports(state, key)
        # Every turn below but the app wake carries the language sentence of
        # wake.preamble and the notice texts, which names the configured tag once
        # one is set (mate_welcome.with_language). A config read, so it runs off the loop,
        # only when an idle thread is owed such a turn, and before the checks
        # below read the thread again.
        language, language_read = "", False
        current = state.get_slot(key)
        if (
            current is not None
            and _idle(current)
            and (
                _pending(state).get(key)
                or _user_actions(state).get(key)
                or key in _notices(state)
                or key in _kept_notices(state)
                or key in _rebind_notices(state)
            )
        ):
            language, language_read = (
                await asyncio.to_thread(
                    hidden_turn_language, "", getattr(current, "reply_language", "")
                ),
                True,
            )
        slot = state.get_slot(key)
        if language_read and (slot is not current or getattr(slot, "is_closing", False)):
            # The same fence as after the report reads below: the thread was closed
            # or replaced during the read, so nothing starts and what is pending stays.
            return
        reports = _pending(state).get(key)
        apps = app_wakes(state).get(key)
        actions = _user_actions(state).get(key)
        owed = (
            key in _notices(state)
            or key in _kept_notices(state)
            or key in _rebind_notices(state)
            or bool(apps)
        )
        if not (reports or owed or actions) or slot is None or not is_crewmate_thread(slot):
            # Nothing to say, or the thread is gone: what is pending stays, and
            # the thread's next turn end schedules this again.
            return
        if app_is_stopping(state):
            # A restart cuts the worker whose turn end brought us here; a wake
            # started now would be cut too and leave the crewmate's thread
            # reading as interrupted. Nothing is popped.
            return
        if wake_held(state, key, slot):
            # A person stopped this thread: all of it waits for the end of the
            # next turn that starts in it. A paused Bot's waits for Resume.
            return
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
            from kiro_crew.dashboard.mate_user_actions import prompt as user_action_prompt

            _user_actions(state).pop(key, None)
            not_listed = _user_action_drops(state).pop(key, 0)
            dispatch_hidden_turn(
                state,
                slot,
                with_language(user_action_prompt(actions, not_listed), language, in_thread=True),
                human_seen=False,
            )
            logger.info("user action note started on %s (%d line(s))", key, len(actions))
            continue
        if _idle(slot) and apps and not reports:
            # Waiting reports go first (below), so a steady run of app wakes
            # cannot hold a worker's report back.
            from kiro_crew.dashboard.app_bot_wake import still_granted, wake_prompt

            # A ref held while the Bot was busy goes only to an app that still holds
            # `wake` and this Bot now: the grant files are read off the loop.
            # The read runs on a copy: a wake that arrives meanwhile is added to the
            # live entry, stays there, and is checked on the next pass.
            slug = members_mod.slug_from_dm_slot_key(key) or ""
            snapshot = {app: list(refs) for app, refs in apps.items()}
            granted = await asyncio.to_thread(still_granted, slug, snapshot)
            if (
                state.get_slot(key) is not slot
                or not is_crewmate_thread(slot)
                or getattr(slot, "is_closing", False)
                or wake_held(state, key, slot)
            ):
                # The same fence as the report turn below: the thread was closed,
                # replaced or stopped during the read, so nothing starts and the refs stay.
                return
            _take_app_refs(state, key, snapshot)
            dropped = sorted(set(snapshot) - set(granted))
            if dropped:
                logger.info("app wake on %s dropped for %s: no longer granted", key, dropped)
            if not granted:
                continue
            if not _idle(slot):
                _put_back_app_refs(state, key, granted)
                continue
            apps = granted
            # The app's Bot wake is its own automation: quiet, though app turns chime.
            dispatch_hidden_turn(
                state, slot, wake_prompt(apps), human_seen=False, actor="app", sound_automation=True
            )
            logger.info("app wake started on %s (%s)", key, ", ".join(sorted(apps)))
            continue
        # The Dashboard line reads the page store: off the loop, before the idle check.
        slug = (members_mod.slug_from_dm_slot_key(key) or "") if reports else ""
        page = await asyncio.to_thread(page_line, slug) if slug else ""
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
        if (slug or worker_spec is not None) and (
            state.get_slot(key) is not slot
            or not is_crewmate_thread(slot)
            or getattr(slot, "is_closing", False)
            or wake_held(state, key, slot)
        ):
            # The thread was closed, replaced or stopped during the read: no wake on
            # it, and what is pending stays for the thread's next turn end.
            return
        # A rebind notice is offered from inside the thread's own turn, and the
        # turn-end tail schedules app wakes before that turn has released the
        # slot, so both wait for the turn to end; the other notices wait for a
        # later turn end to schedule them again.
        if not reports and not apps and not actions and key not in _rebind_notices(state):
            return
        if reports and _idle(slot) and not language_read:
            # The thread went idle during the reads above: the next pass reads the tag.
            continue
        if reports and _idle(slot):
            _pending(state).pop(key, None)
            dispatch_hidden_turn(
                state,
                slot,
                with_page(
                    with_language(
                        report_prompt(
                            list(reports.values()),
                            slot.agent,
                            worker_spec=worker_spec,
                            sign_ins={
                                worker: (names, sign_in_where.get(worker, ""))
                                for worker, names in sign_in_names.items()
                            },
                        ),
                        language,
                        in_thread=True,
                    ),
                    page,
                ),
                human_seen=False,
                sound_automation=True,
            )
            for names in sign_in_names.values():
                _sign_in_told(state).setdefault(key, set()).update(names)
            logger.info("worker report woke %s (%d worker(s))", key, len(reports))
            return
        task = getattr(slot, "task", None)
        if not isinstance(task, asyncio.Future) or task.done():
            return
        await asyncio.wait({task})


def _keep(state: Any, task: asyncio.Task[Any]) -> None:
    """Hold *task* in the state's background set so it is not collected mid-flight."""
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def schedule_flush(state: Any, key: str) -> None:
    """Start *key*'s flush unless one is already waiting on its thread."""
    tasks = _tasks(state)
    running = tasks.get(key)
    if running is not None and not running.done():
        return

    async def run() -> None:
        try:
            await _flush(state, key)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("worker report for %s failed", key, exc_info=True)
        finally:
            if tasks.get(key) is task:
                tasks.pop(key, None)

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
    ledger: tuple[str, int] | None = None,
) -> None:
    """Hold worker *key*'s latest reply for crewmate thread *thread_key* and schedule the wake.

    One entry per worker (*worker*, else *key*), replaced and counted by its
    later turn ends; the entry names *key*, the session that ended. The reply
    is held as its excerpt (at most :data:`MAX_REPORT_CHARS`) with a cut flag, and
    beside it the servers the worker session's *mcp_report* says it cannot use
    (``mate_capability_catalog.session_unusable``). *ledger* is the ``(item, time)``
    of the ``work_report`` the turn filed (:func:`note_ledger_report`), which a
    delivered work-ledger wake can cover (:func:`_seen_by_ledger_wake`).
    """
    from kiro_crew.mate_capability_catalog import session_unusable

    reports = _pending(state).setdefault(thread_key, {})
    worker = worker or key
    prior = reports.get(worker)
    text, cut = _excerpt(reply)
    reports[worker] = {
        "key": key,
        "title": title,
        "reply": text,
        "cut": cut,
        "turns": (prior["turns"] + 1) if prior else 1,
        "unusable": session_unusable(mcp_report),
        "ledger": ledger,
    }
    # A server this worker's session reports ready is signed in: a later
    # sign-in it waits for is news again.
    ready = (mcp_report or {}).get("ready")
    told = _sign_in_told(state).get(thread_key)
    if told and isinstance(ready, list):
        told.difference_update(name for name in ready if isinstance(name, str))
    schedule_flush(state, thread_key)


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
        thread = state.get_slot(thread_key) if thread_key else None
        if thread is None or not is_crewmate_thread(thread):
            return False
        title = crewmate_prompts.fill("worker_report.cron_title", name=getattr(job, "name", ""))
        # A stateless job keys each run apart; its runs are still one worker.
        _record_report(
            state,
            thread.key,
            session_key,
            title,
            reply_text or "",
            mcp_report,
            worker=f"cron:{job.id}",
        )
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


def note_turn_end(
    state: Any,
    slot: Any,
    reply_text: str | None,
    *,
    quiet_end: bool = False,
    answered: bool = False,
) -> None:
    """Called once at the end of every top-level turn. Never raises.

    A worker's turn end records its report for its crewmate and schedules the
    wake; *reply_text* is ``None`` for a turn that ended before it reached the
    model, which reports nothing. *quiet_end* is an applied ``nothing_to_do``
    ending a turn that wrote no reply text: a quiet cycle, which reports nothing
    either and leaves a report already pending as it was. A
    crewmate thread's own turn end schedules the delivery of anything still
    pending for it. *answered* says the turn reached the provider and the model
    wrote text or called a tool, which is what lets a work-ledger wake it carried
    cover a report (:func:`_land_ledger_wakes`).
    """
    try:
        from kiro_crew.messaging.driver import strip_steering_markers

        # A steer ack is protocol, so a quiet end that folded a steer is still quiet.
        quiet = quiet_end and not strip_steering_markers(reply_text or "").strip()
        # The work_report this turn filed, if any: it belongs to this turn alone.
        ledger = _state_dict(state, "_mate_ledger_reports").pop(slot.key, None)
        creator = reporting_creator(state, slot) if reply_text is not None and not quiet else None
        if creator is not None:
            _record_report(
                state,
                creator.key,
                slot.key,
                slot.display_title,
                reply_text if isinstance(reply_text, str) else "",
                slot.mcp_report_payload(),
                ledger=ledger,
            )
        elif is_crewmate_thread(slot):
            _land_ledger_wakes(state, slot.key, answered)
            if (
                _pending(state).get(slot.key)
                or app_wakes(state).get(slot.key)
                or _user_actions(state).get(slot.key)
                or slot.key in _notices(state)
                or slot.key in _kept_notices(state)
                or slot.key in _rebind_notices(state)
            ):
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
