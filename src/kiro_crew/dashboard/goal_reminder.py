"""A crewmate's check-ins: Daily Goal Reminder, Weekly report, Monthly review, Heartbeat.

The four switches in a crewmate's Proactive section (its Schedules tab,
``PUT /api/members/{slug}/goals/schedules``) are
stored in the goal record (:mod:`kiro_crew.member_goals`), and each switch keeps
exactly ONE gateway-owned schedule in step with it, through the cron store's
installer key (``managed_by``, ``goal-<cadence>:<slug>``), so no switch can ever
have two schedules and none touches another's:

* on -> that cadence's old schedule (if any) is removed and a fresh one created
  at the shared time of day: daily ``M H * * *``, weekly ``M H * * <weekday>``,
  monthly ``M H <day> * *``, in the user's timezone; the heartbeat runs on its
  interval instead (``*/10 * * * *``, ``*/30 * * * *``, ``0 * * * *``,
  ``0 */2 * * *``, ``0 */4 * * *``, :func:`cron_expr_for`), its hours narrowed
  to its active hours when it has them (``0 8-19 * * *`` for 08:00 to 20:00);
* off -> that cadence's schedule is removed.

When a schedule fires, the gateway's cron callback hands the job here
(:func:`fire`) instead of running it as an ordinary cron turn: the prompt is
built from the CURRENT goal record and dispatched as one gateway-authored turn
in the crewmate's pinned thread (:func:`mate_welcome.dispatch_hidden_turn`), so
the user sees only the crewmate's reply. That turn is not one the user sent, so
``update_self`` and most cards refuse inside it; the goal tools (readings,
``save_goal_report``) are admitted there on purpose
(``handlers.member_goals``), and so are the crewmate's own goal, milestones and
check-ins cards (``set_goal``, ``set_key_results``, ``set_check_ins``), which
any turn in its own thread may raise (``handlers.guide.REQ_OWN_GOAL_TURN``).
Nothing changes until the user presses the card.

The weekly and monthly prompts carry the tasks the crewmate finished in the
period, read from its work ledger (the same items the Crew board shows,
:func:`finished_tasks`). The weekly and monthly turns end with ``save_goal_report``: the gateway saves the
report as an artifact under ``Crewmates/<name>/Reports`` (:func:`save_report`),
remembers it on the goal record, and sends one notification linking it; the
crewmate's reply in the thread is one short line, never the report itself.

The heartbeat (RFC "Crewmate heartbeat") is the one check-in that does the work
rather than reporting on it: its turn looks at the goals, milestones and open
work-ledger items, moves forward what it can, records the result where the
user looks (the work ledger, the Dashboard tab, milestone readings) and ends
with ``nothing_to_do`` unless the user would lose something by not hearing now
(:func:`heartbeat_prompt`). That quiet end is admitted because a hidden turn is
opened by the gateway, not by a person (``session_directive_apply._nothing_to_do``
refuses it only on a user-facing or channel turn). The turn's text is shown in
the chat like any reply, so the prompt asks for ``nothing_to_do`` with no text
before it whenever nothing can move forward. Long work goes to a worker
session when the crewmate's member backend mounts the ``session_*`` tools
(:func:`member_has_session_tools`); otherwise it is done in small steps across
wakes. Either way the next wake is the patrol. A heartbeat that fires while the gateway is stopping
starts no turn (:func:`gateway_stopping`), and so does one that fires while a
monitor loop drives the thread (:func:`_monitor_loop_drives`). While a
milestones card of the crewmate's waits on the user, the wake proposes no new
milestones (:func:`milestones_card_waiting`). Only the owner's route and an
applied card write the switch, so the crewmate cannot turn its own heartbeat on.
A thread or channel linked to the chat gets only a wake's final reply, so a
quiet wake posts nothing there (``mirror_reply_only``).

A check-in that fires with the thread closed, a turn already running, its switch
off or no goal left does nothing that time.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from kiro_crew import crewmate_prompts, member_goals, member_goals_hours
from kiro_crew import members as members_mod
from kiro_crew import session_directive
from kiro_crew.dashboard_templates.page_look import PAGE_LOOK

logger = logging.getLogger(__name__)

#: Installer key prefix per cadence; the rest is the member slug.
MANAGED_PREFIXES = {c: f"goal-{c}:" for c in member_goals.CADENCES}

#: Who the cron store records as removing a check-in schedule.
_ACTOR = "dashboard"
_SOURCE = "goal_checkins"

#: Where reports are filed, under the crewmate's display name.
REPORTS_FOLDER = "Crewmates/{name}/Reports"

#: How far back the weekly report and the monthly review look at readings.
_WINDOW_SECS = {
    member_goals.CADENCE_WEEKLY: 7 * 24 * 3600,
    member_goals.CADENCE_MONTHLY: 31 * 24 * 3600,
}


def managed_key(slug: str, cadence: str = member_goals.CADENCE_DAILY) -> str:
    return MANAGED_PREFIXES[cadence] + members_mod.validate_slug(slug)


def cadence_of(job: Any) -> str | None:
    key = getattr(job, "managed_by", "")
    if not isinstance(key, str):
        return None
    for cadence, prefix in MANAGED_PREFIXES.items():
        if key.startswith(prefix):
            return cadence
    return None


def is_reminder_job(job: Any) -> bool:
    """Whether *job* is one of a crewmate's goal check-ins (daily, weekly, monthly, heartbeat).

    The one predicate every list that leaves them out reads: the Proactive
    section's switches are their only control, so ``GET /api/crons`` (the
    Schedule page and a crewmate's schedule list, which filters it) omits them while
    the cron store keeps running them.
    """
    return cadence_of(job) is not None


#: The heartbeat's minute field and hour step per interval (minutes), on the
#: clock's own marks: a 30-minute heartbeat runs at :00 and :30.
_HEARTBEAT_FIELDS = {
    10: ("*/10", ""),
    30: ("*/30", ""),
    60: ("0", ""),
    120: ("0", "/2"),
    240: ("0", "/4"),
}


def heartbeat_interval(schedules: dict[str, Any]) -> int:
    """The record's heartbeat interval in minutes, the default when it holds none."""
    value = schedules.get("interval")
    if isinstance(value, int) and member_goals.is_heartbeat_interval(value):
        return value
    return member_goals.DEFAULT_HEARTBEAT_INTERVAL


def cron_expr_for(cadence: str, schedules: dict[str, Any]) -> str:
    """The cron expression for *cadence* at the record's shared time (or interval)."""
    if cadence == member_goals.CADENCE_HEARTBEAT:
        minutes, step = _HEARTBEAT_FIELDS[heartbeat_interval(schedules)]
        hours = member_goals_hours.active_hours(schedules)
        # The whole day keeps ``*``, so a heartbeat without active hours keeps its
        # schedule and run history. A range always has both ends: a bare hour
        # would read as a once-a-day expression to the cron store's jitter.
        whole_day = hours == member_goals_hours.ACTIVE_HOURS_ALL_DAY
        span = "*" if whole_day else f"{hours[0]}-{hours[1] - 1}"
        return f"{minutes} {span}{step} * * *"
    hour, minute = (int(x) for x in str(schedules["time"]).split(":"))
    if cadence == member_goals.CADENCE_WEEKLY:
        return f"{minute} {hour} * * {int(schedules['weekday'])}"
    if cadence == member_goals.CADENCE_MONTHLY:
        return f"{minute} {hour} {int(schedules['month_day'])} * *"
    return f"{minute} {hour} * * *"


async def reminder_jobs(crons: Any, slug: str, cadence: str | None = None) -> list[Any]:
    keys = (
        {managed_key(slug, cadence)}
        if cadence
        else {managed_key(slug, c) for c in member_goals.CADENCES}
    )
    return [j for j in await crons.list_jobs_async(include_disabled=True) if j.managed_by in keys]


async def live_cadences(crons: Any, slug: str) -> set[str]:
    """The check-ins of *slug* that have a job. An unreadable store reads as none."""
    return {c for c in (cadence_of(j) for j in await reminder_jobs(crons, slug)) if c}


async def running_cadences(crons: Any, slug: str) -> set[str]:
    """The check-ins of *slug* whose job is enabled, so it fires.

    A job paused outside the Schedules tab (``kirocrew cron pause``) is still
    listed by :func:`live_cadences`, but the scheduler skips it.
    """
    return {c for j in await reminder_jobs(crons, slug) if j.enabled and (c := cadence_of(j))}


_NAMES = {
    member_goals.CADENCE_DAILY: "Daily goal reminder",
    member_goals.CADENCE_WEEKLY: "Weekly report",
    member_goals.CADENCE_MONTHLY: "Monthly review",
    member_goals.CADENCE_HEARTBEAT: "Heartbeat",
}


async def sync_schedule(
    crons: Any,
    slug: str,
    label: str,
    schedules: dict[str, Any],
    resume: Collection[str] = (),
    hold: Mapping[str, str] | None = None,
) -> None:
    """Make the store hold exactly the schedules *schedules* asks for, one per switch.

    A cadence whose job already matches (one job, same cron expression,
    timezone and name) is left as it is, run history included: saving one
    switch must not wipe the history of the others. A cadence that changed has
    its old schedule removed first, then a fresh one added with a new id when
    its switch is on: the cron store's installer contract replaces a managed
    job that way (no replace-in-place), so a run in flight only removes a dead
    one. A cadence whose jobs are all paused stays paused, its fresh job paused
    too, unless it is in *resume*: the save turned that switch on, and a paused
    job that otherwise matches is resumed in place (or added again when it was
    removed since it was listed). *hold* maps a cadence to the id of a job to
    pause again (a card's Undo of its resume): while that job is listed, the
    cadence ends paused. A resume or hold that also changes the timing edits the
    same job in the write that resumes or pauses it.
    """
    from kiro_crew.cron_service.schedule import LOCAL_TIMEZONE, default_timezone_name

    # Every cadence takes the zone the record names, else the default zone's NAME
    # ("local" unless one is configured), so it keeps following the computer when
    # it travels. One exception: while that default is "local", an untouched
    # cadence saved before "local" became the default (on UTC, or with no zone)
    # keeps that zone, id and run history. A cadence explicitly set to UTC and
    # then cleared looks the same, so it stays on UTC until its time changes.
    named_tz = schedules.get("timezone") or ""
    tz = named_tz or default_timezone_name()
    keeps_legacy_zone = not named_tz and tz == LOCAL_TIMEZONE
    for cadence in member_goals.CADENCES:
        jobs = await reminder_jobs(crons, slug, cadence)
        wanted = bool(schedules.get(cadence))
        expr = cron_expr_for(cadence, schedules) if wanted else None
        name = f"{_NAMES[cadence]}: {label}"[:200]
        paused = (bool(jobs) and not any(j.enabled for j in jobs) and cadence not in resume) or (
            (hold or {}).get(cadence) in {j.id for j in jobs}
        )
        if (
            wanted
            and len(jobs) == 1
            and jobs[0].schedule.kind == "cron"
            and jobs[0].schedule.cron_expr == expr
            and (
                jobs[0].timezone == tz
                or (keeps_legacy_zone and (jobs[0].timezone or "") in ("UTC", ""))
            )
            and jobs[0].name == name
        ):
            if jobs[0].enabled != paused or await crons.enable_job_async(
                jobs[0].id, enabled=not paused
            ):
                continue
            # The job was removed since it was listed: a fresh one is added below.
        elif (
            wanted
            and len(jobs) == 1
            and jobs[0].enabled == paused
            and await crons.enable_job_async(
                jobs[0].id,
                enabled=not paused,
                edits={"name": name, "cron_expr": expr, "timezone": tz},
            )
        ):
            # A resume or hold that also changes the timing keeps the same job.
            continue
        for job in jobs:
            await crons.remove_job_async(job.id, actor=_ACTOR, source=_SOURCE)
        if not wanted:
            continue
        await crons.add_managed_job_async(
            managed_key(slug, cadence),
            name=name,
            message=f"{_NAMES[cadence]} for {label}. It runs in the Bot's own chat.",
            cron_expr=cron_expr_for(cadence, schedules),
            timezone=tz,
            silent=True,
            hide_in_chat=True,
            # Stored only, never read: the cron callback hands this job to
            # fire(), which runs it as a full turn in the Bot's own thread
            # (its context, its history), so neither flag shapes the wake or
            # its cost. They stay so the job does not read as a persistent,
            # full-context agent job to the Schedule board and the
            # cron-cost-optimize scan, which would then advise flipping a
            # flag the gateway owns. test_cron_flags_by_job_kind.py pins that
            # a check-in runs in the Bot's thread whatever these flags say.
            persistent_session=False,
            minimal_context=True,
            # Created paused in the same write, as a user pause leaves it.
            enabled=not paused,
        )


_PREAMBLE = crewmate_prompts.text("wake.preamble")


def _movement_lines(rec: dict[str, Any], cadence: str) -> str:
    since = time.time() - _WINDOW_SECS[cadence]
    lines = []
    for m in member_goals.key_result_movement(rec, since=since):
        start = m["start"] if m["start"] is not None else "not read"
        now = m["now"] if m["now"] is not None else "not read"
        lines.append(
            f"- {m['text']}: {start} -> {now} (target {m['target']}, "
            f"{m['readings_in_window']} readings in this period)"
        )
    return "\n".join(lines) or "(no key results yet)"


#: How many finished tasks a report prompt lists, and how much of each summary.
_MAX_FINISHED_TASKS = 30
_TASK_SUMMARY_MAX_CHARS = 300


def finished_tasks(slot_key: str, cadence: str) -> list[dict[str, str]]:
    """The work-ledger tasks the thread *slot_key* closed in *cadence*'s window.

    Read through the Crew board's own reader
    (:func:`~kiro_crew.dashboard.handlers.work_ledger_board.closed_items`, the
    slot's ledger key), newest last, each ``{title, state, summary}`` and
    scrubbed like every string the crewmate wrote. Every task of the window is
    returned, so :func:`_finished_lines` can give the real count when it lists
    only the newest :data:`_MAX_FINISHED_TASKS`. A thread that owns no ledger
    has finished nothing here. Blocking file IO.
    """
    from kiro_crew.dashboard.handlers import work_ledger_board

    since = datetime.now(timezone.utc) - timedelta(seconds=_WINDOW_SECS[cadence])
    done: list[tuple[datetime, dict[str, str]]] = []
    for row in work_ledger_board.closed_items(slot_key):
        closed = row["closed_at"]
        if closed <= since:
            continue
        done.append(
            (
                closed,
                {
                    "title": member_goals.scrub_text(row["title"]),
                    "state": row["state"],
                    "summary": member_goals.scrub_text(row["summary"])[:_TASK_SUMMARY_MAX_CHARS],
                },
            )
        )
    done.sort(key=lambda pair: pair[0])
    return [task for _closed, task in done]


def _finished_lines(tasks: list[dict[str, str]]) -> str:
    lines = []
    if len(tasks) > _MAX_FINISHED_TASKS:
        # The report rules ask for real counts, so a shortened list carries the
        # period's own total rather than reading as the whole period.
        lines.append(
            f"(You closed {len(tasks)} tasks in this period; the newest "
            f"{_MAX_FINISHED_TASKS} are listed.)"
        )
        tasks = tasks[-_MAX_FINISHED_TASKS:]
    for task in tasks:
        line = f"- [{task['state']}] {task['title']}"
        if task["summary"]:
            line += f": {task['summary']}"
        lines.append(line)
    return "\n".join(lines) or crewmate_prompts.text("reminder.no_finished_tasks")


#: Added to a crewmate's daily reminder and goal-setup wakes while it has no Dashboard
#: page of its own (:func:`dashboard_line`). The every-turn ``[DASHBOARD]`` block says
#: the same for a crewmate with no goal (``dashboard_agentic.SUGGESTIONS_LINE``).
DASHBOARD_BUILD_LINE: str = (
    "Kiro Crew notes: your Dashboard tab has no page of your own yet, and your "
    "progress belongs on it rather than in chat. Build one with "
    "the dashboard skill: dashboard_save stores your HTML page (view.html), and "
    "dashboard_apply puts it live. Read dashboard_types for paths and row keys: "
    "workers for sessions, work and workstreams for progress, hourly history and "
    "project spend, goal for relevant milestones, waiting for things needing the "
    "person, timeline for recent events, tools and usage for the live session's "
    "activity. Bind values through the model. A verified project snapshot can be "
    "agentic, with its source and observation time visible. "
    + PAGE_LOOK
    + " After apply, one short message says what changed and that the page is on your "
    "Dashboard tab."
)


def knows_its_page(rec: dict[str, Any]) -> bool:
    """Whether a crewmate knows what its page is about: a goal and confirmed milestones.

    Milestones are stored only once the person confirms them (the
    ``crewmate.key_results`` card or the Goals tab), so a stored one is a confirmed one.
    """
    return member_goals.has_goal(rec) and bool(rec.get("key_results"))


def dashboard_line(slug: str, rec: dict[str, Any], *, has_mate_tools: bool = True) -> str:
    """The build-your-page line for crewmate *slug*, the one-time page offer, or ``""``.

    The build line only while its Dashboard tab shows nothing of its own: no package bound to it
    (:func:`kiro_crew.dashboard_agentic.bound_package`) and the suggestions page
    (:func:`kiro_crew.dashboard_agentic.tab_shows_suggestions`, the read route's own
    answer), so a template page the person picked, or the page named for the
    crewmate, is never replaced on a wake: a crewmate on a template page gets the
    one-time offer instead (:func:`kiro_crew.dashboard.page_offer.offer_line`), a card
    the person answers, and only once *rec* holds a goal and confirmed milestones
    (:func:`knows_its_page`), since that card offers a page built around the goal.
    The build line needs no goal: a crewmate's progress goes on its page, so the
    first page is built when it has something to report. With ``agent.crew_panel`` off (:func:`kiro_crew.members.crew_panel_enabled`)
    no DM session mounts ``kirocrew-panel``, so there are no ``dashboard_save`` /
    ``dashboard_apply`` tools and neither line. The offer needs
    ``offer_dashboard_page`` (``kirocrew-mate``), so a crewmate without those tools
    (*has_mate_tools* False) gets no offer line. An empty *slug*, or a lookup that
    fails, gets no line. Blocking IO.
    """
    if not slug:
        return ""
    from kiro_crew import dashboard_agentic

    try:
        from kiro_crew.members import crew_panel_enabled

        if not crew_panel_enabled():
            return ""
        if dashboard_agentic.bound_package(slug):
            return ""
        if not dashboard_agentic.tab_shows_suggestions(slug):
            # A template page is on the tab: never replaced on a wake, only offered,
            # once, on a card (``page_offer``).
            from kiro_crew.dashboard import page_offer

            return page_offer.offer_line(slug, rec) if has_mate_tools else ""
    except Exception:
        logger.debug("dashboard line for %s: page lookup failed", slug, exc_info=True)
        return ""
    return DASHBOARD_BUILD_LINE


#: How a weekly report or monthly review looks: one piece both prompts share, and
#: the one ``save_goal_report``'s description points at. Principles the crewmate
#: phrases itself; the look is its own, inside them. The viewer opens the page in
#: the crewmate Dashboard page's sandbox, so it reaches no network and loads no
#: library, which is why a chart is inline SVG. A page embeds no raster image, so
#: it takes the plain credential scrub on save and read and loses nothing to it.
REPORT_LOOK = (
    "How the report looks: send it as html, one whole self-contained page that "
    "reads like a printed document a team lead hands round as a PDF, top to "
    "bottom, rather than an app screen; markdown stays available for a plain one. "
    "Lay it out on A4 sheets (@page { size: A4; margin: 0 }, each sheet 210mm by "
    "297mm) with a strong header band, numbered sections, and a footer on each "
    "sheet carrying your name, the date range and the page number. A sheet has a "
    "fixed height, so plan what each one holds: a section that would run past a "
    "sheet's bottom or into its footer starts on the next sheet, and a chart takes a height that "
    "fits. Break pages between sheets so nothing is cut at a sheet's edge, and keep "
    "print-color-adjust: exact so the colours survive printing. Open with the "
    "conclusion of the period, readable at a glance. Give each section the shape "
    "of its content: a comparison as a table, a flow as steps, movement over time "
    "as a chart drawn from the readings, a blocker as a card that says who it "
    "waits on, rather than a wall of bullets. Keep one visual system across the "
    "page, a type scale, a spacing rhythm and a small palette on light paper, so "
    "it reads well on screen and on paper. Give each colour one meaning across the "
    "page and pair it with a word, so the page still reads in grey or for someone "
    "who cannot tell the colours apart. For type, build every family from the "
    "CSS generic families alone (system-ui, sans-serif; ui-serif, serif; "
    "ui-monospace, monospace) and name no typeface, so each system draws its own "
    "face; when the page has its own :root, define them there as --font-sans, "
    "--font-serif and --font-mono. Two families at most, each with a clear job: "
    "serif headings with sans for body and tables, or sans for both; mono only for "
    "code, ids and aligned figures, and not for body text or headings. Build the "
    "hierarchy with size, weight and colour rather than more families, align "
    "figures with font-variant-numeric: tabular-nums, and keep text in any one "
    "script in one style; the generic families already pick each script's system "
    "face. The page is a snapshot: its numbers are "
    "the readings at the time you wrote it, so it needs no live data, no scripts "
    "and no motion; draw every chart as inline SVG, and embed no raster image "
    "(no <img>, no data:image), since the page opens with no network. Links on "
    "the page stay inert, so name a pull request or a task in plain text. Use plain "
    "words, without internal ids "
    "or file paths: the reader knows only the page, so a word like reading "
    "gets a short explanation where it first appears (one recorded value of a key "
    "result, with its date), or is left out. Call each key result by one name and "
    "measure it over one time span everywhere it appears, so a table, a card and a "
    "chart are plainly the same measure, and a chart's axis ends on the report's "
    "last day, with the date of the last reading stated. Call the period by the "
    "one word the report uses (a week is a week, not a sprint). Give each status "
    "label its own word, one the page uses for nothing "
    "else, with a short legend where the labels first appear; a colour named in a "
    "key is the colour drawn. A blocked item names the person or outside event it "
    "waits on, or reads like Waits on: nothing outside me. Use only real "
    "evidence: real states and "
    "real counts that agree "
    "with the readings above, with no invented percentage or made-up time. Your "
    "own style is welcome; a style the user has asked for wins."
)


#: The daily wake's review of the crewmate's own Dashboard page, in steps: what it
#: reads, what it checks, what it updates, and one improvement. Each step is its own
#: sentence so a later step (a look at a screenshot of the page) slots in before the
#: check.
DAILY_PAGE_REVIEW: str = (
    "Then review your Dashboard page, when it shows a page of your own. Read it: "
    "dashboard_fields gives each field's source and its current value or summary, and "
    "dashboard_types the folds and paths behind it, so you compare what the page "
    "shows with the latest data. Check that the page as a whole still makes sense: "
    "it answers what the person would ask about your work today, its sections and "
    "words match what you are working on now, and no figure or phrase contradicts "
    "the folds. Update what is stale: a field of yours with dashboard_write, and "
    "the page itself with dashboard_save then dashboard_apply when a section no "
    "longer fits the work; leave a page that is current as it is. Then look for one "
    "way to make the page better -- clearer to read, better made, nicer to look at -- "
    "following the dashboard skill's design guidance, and make it: one small, steady "
    "improvement a day, not a redesign, and every number still read from a fold, "
    "none invented."
)


def _page_tools_on() -> bool:
    """Whether the crewmate's sessions mount ``kirocrew-panel``; ``False`` when the
    switch cannot be read, so a wake that cannot tell sends no status to a page."""
    try:
        from kiro_crew.members import crew_panel_enabled

        return bool(crew_panel_enabled())
    except Exception:
        logger.debug("goal reminder: the crew panel switch is unreadable", exc_info=True)
        return False


_RETRO_REVIEW = (
    "Then review how you worked since your last reminder, from two sources: your "
    "work ledger, and this thread's own history, which goes back past what you "
    "remember. Read the history with search_chat_history, then get_chat_session with "
    "the session_key it returns, not from memory; when the history cannot be read, "
    "or reading it would need an approval nobody is there to give, review from the "
    "ledger alone. Look for five mistakes: an item that sat stale, or with a report "
    "you had not answered, before you acted, and for how long; a quiet turn that "
    "showed text in this thread; a ruling you sent that replaced an earlier one by "
    "mistake; an ask or a message to someone else that carried a wrong line, link "
    "or name; and something you told the user that was wrong, checked against the "
    "ledger, the pull request or the code. "
)
#: The lesson step of :func:`daily_retro` when the chat mounts ``learn_add``.
RETRO_LEARN = (
    "For each real mistake, save one lesson with learn_add: what to do and what to "
    "avoid. When you find none, save nothing. "
)
#: The lesson step of :func:`daily_retro` when the chat has no ``learn_add``: the
#: lesson goes in the reminder's one message, where the user can keep it.
RETRO_LIST = (
    "You have no tool here that saves a lesson, so put each real mistake's lesson "
    "in your one message in this thread: what to do and what to avoid. "
)
_RETRO_TAIL = (
    "Write no text while you review: a review that finds nothing the user "
    "should know adds no text. A mistake that reached the user is one of the "
    "things your one message in this thread covers: say what was wrong and what "
    "is true."
)


def daily_retro(learn: bool) -> str:
    """The daily review of how a ledger-keeping crewmate worked since its last reminder.

    Its own chat history is a source beside the ledger: it reaches past the context
    window, so it holds the rulings and promises the crewmate has forgotten.
    *learn* says the chat mounts ``learn_add``
    (``member_mate_tools.member_has_learn_tool``): the review then saves each lesson
    with it (:data:`RETRO_LEARN`), and otherwise lists them in its message
    (:data:`RETRO_LIST`).
    """
    return _RETRO_REVIEW + (RETRO_LEARN if learn else RETRO_LIST) + _RETRO_TAIL


def open_item_count(slot_key: str) -> int | None:
    """How many items on thread *slot_key*'s own work ledger are still open.

    The number the daily review starts from (:func:`daily_retro`). A thread that
    owns no ledger has none open, and the store skips an item file it cannot
    read. ``None`` only when the store itself raises; the prompt then states no
    count. Read through the board's own reader
    (:func:`~kiro_crew.dashboard.handlers.work_ledger_board.open_item_count`), as
    :func:`finished_tasks` reads the closed items. Blocking file IO.
    """
    from kiro_crew.dashboard.handlers import work_ledger_board

    return work_ledger_board.open_item_count(slot_key)


def reminder_prompt(
    rec: dict[str, Any],
    cadence: str = member_goals.CADENCE_DAILY,
    *,
    finished: list[dict[str, str]] | None = None,
    dashboard: str = "",
    page_tools: bool = True,
    retro: bool = False,
    open_items: int | None = None,
    learn: bool = True,
) -> str:
    """The hidden turn's text for *cadence*, built from the current goal record.

    *finished* is :func:`finished_tasks` for the weekly and monthly prompts.
    *dashboard* is :func:`dashboard_line`, added last to the daily prompt.
    *page_tools* says the crewmate's sessions mount ``kirocrew-panel``
    (``members.crew_panel_enabled``): only then does the daily prompt send its
    status to the Dashboard page (:data:`DAILY_PAGE_REVIEW`); without the page tools
    the readings lead its chat message, as there is no page to put them on.
    *retro* says the crewmate's chat mounts the work ledger
    (``member_mate_tools.member_has_ledger_tools``): only then does the daily prompt
    carry :func:`daily_retro`, the review of how the crewmate worked, before it goes
    on with its next task. *open_items* is :func:`open_item_count`, stated beside
    the review when it is a number. *learn* is ``member_has_learn_tool``: whether
    the review saves its lessons with ``learn_add`` or lists them.
    """
    block = member_goals.progress_block(rec)
    done = _finished_lines(finished or [])
    if cadence == member_goals.CADENCE_DAILY:
        return (
            "[Daily goal reminder] " + _PREAMBLE + f"{block}\n\n"
            "Take a fresh reading of each key result and record it with "
            "key_result_progress (on the kirocrew-mate server); a reading can be a "
            "number or a short note. "
            + (
                (
                    f"Open items on your work ledger right now: {open_items}. "
                    if open_items is not None
                    else ""
                )
                + daily_retro(learn)
                + " "
                if retro
                else ""
            )
            + (
                "Where things stand toward each goal belongs on your Dashboard page, "
                "not in a chat message. "
                + DAILY_PAGE_REVIEW
                + " Write in this thread only when something changed that the "
                "user should know, and then once, covering all of it; then continue "
                "with your next task."
                if page_tools
                else "Lead your message with those readings and say briefly where "
                "things stand toward each goal, then continue with your next task."
            )
            + " Ask the user something only when you are blocked."
        ) + (f"\n\n{dashboard}" if dashboard else "")
    if cadence == member_goals.CADENCE_WEEKLY:
        return (
            "[Weekly report] "
            + _PREAMBLE
            + f"{block}\n\nHow each key result moved this week, from its readings:\n"
            + _movement_lines(rec, cadence)
            + "\n\nTasks you finished this week, from your work ledger:\n"
            + done
            + "\n\nWrite this week's report for the user: how each key "
            "result moved, the tasks you finished, what is stuck and why, "
            "and the plan for next week. Base the numbers on the readings above, and "
            "take a fresh reading first when one is stale. "
            + REPORT_LOOK
            + ' Save it with save_goal_report (kind "weekly"), then reply in the thread '
            "with one short line pointing at it; the report itself stays out of the chat."
        )
    return (
        "[Monthly review] "
        + _PREAMBLE
        + f"{block}\n\nHow each key result moved this month, from its readings:\n"
        + _movement_lines(rec, cadence)
        + "\n\nTasks you finished this month, from your work ledger:\n"
        + done
        + "\n\nReview whether your goals and their key results still fit the "
        "work you are actually doing. Write the review for the user: what the month "
        "showed, whether the direction still holds, and what you would change. "
        + REPORT_LOOK
        + ' Save it with save_goal_report (kind "monthly"), then reply in the thread '
        "with one short line pointing at it. When the key results or a goal no longer fit the "
        "work, propose the replacement as a card in this turn (set_key_results for the "
        "whole set, set_goal with that goal's id for a goal) with the reason drawn from "
        "the review; the user decides with the card's button. When they still fit, "
        "leave them as they "
        "are and propose nothing."
    )


#: How a heartbeat hands off long work, with the ``session_*`` tools and without.
#: The hand-off is the crewmate's own worker, and its report wakes this thread on its own
#: (``dashboard/mate_thread_wakes.py``), so the wake ends instead of polling.
_HEARTBEAT_WORKERS_V2 = (
    "Long or heavy work belongs to your worker, not this thread: open it with "
    "session_create and give it a self-contained brief with session_send, so "
    "this thread stays free and the user can see the work in the sidebar and "
    "take it over. Then end this wake: the worker's report comes back to this "
    "thread on its own as a [Worker report] turn, and that turn or a later wake "
    "picks the work up from there rather than starting it again. "
)
#: The same hand-off for a crewmate whose chat mounts the work ledger
#: (``member_mate_tools.member_has_ledger_tools``): every task it hands off is an item.
_HEARTBEAT_WORKERS_LEDGER = (
    "First read your whole open work ledger (work_ledger_read with state=open and "
    "compact=true, then each id in omitted_items by item_id). For every stale item "
    "and every blocked, question or done report you have not answered (a row that "
    "reads awaits_person: true waits on a person, so leave it), read its pull "
    "request when it has one and the worker's last lines (when you can); for a "
    "stale item also your own past turns about it (search_chat_history) when you "
    "have that tool, skipped when it would need an approval nobody is there to "
    "give. Then rule on it or close it in this wake. "
    "Long or heavy work belongs to your worker, not this thread: track it as an "
    "item in your work ledger, open the worker with session_create, bind it to "
    "the item, then give it a self-contained brief with session_send, so this "
    "thread stays free and the user can see the work in the sidebar and take it "
    "over. Then end this wake: the worker reports on its item, its report comes "
    "back to this thread on its own as a [Worker report] turn, and that turn or "
    "a later wake picks the work up from there rather than starting it again. "
)
_HEARTBEAT_SMALL_STEPS = (
    "Long or heavy work goes in small steps, one piece per wake, so this thread "
    "stays free between them; note in your work ledger where you stopped, so the "
    "next wake picks it up from there. "
)
#: Both hand-offs: the cadence itself is the patrol, and a hidden turn is not
#: one a person opened, so ``monitor_start`` refuses inside it.
_HEARTBEAT_PATROL = (
    "Your next heartbeat is the patrol: it comes once something changes (a "
    "worker's report, a message from the user, a time that comes due) and brings "
    "you back to this work on its own, so this wake ends once its step is done, with no monitor loop or "
    "wait to arm (a heartbeat turn cannot start a monitor loop). "
)


#: What a wake the gate let through says first (``heartbeat_gate.change_line``).
def _heartbeat_change_line(changes: str) -> str:
    what = f" This time: {changes}." if changes else ""
    return (
        f"It comes only when something changed since your last one.{what} Start from what changed. "
    )


#: The next-step sentence's head: after a change, and on an ungated wake (no session
#: tools, small steps), where every wake looks for the next step.
_HEARTBEAT_MET_CHANGED = (
    "When what changed leaves every milestone met, the next step can be the next "
    "improvement the goal calls for, "
)
_HEARTBEAT_MET_EVERY = (
    "Milestones that are all met, or work that waits on the user, still leave a next "
    "step that needs no one: the next improvement the goal calls for, "
)


#: The heartbeat's time line: ``[CURRENT DATE]`` rides on every turn; this says to use it.
_HEARTBEAT_TIME = (
    "The [CURRENT DATE] line of this message is the time now. Compare it with the "
    "wake_at of your open work items and with any time you promised the user: work "
    "that is due, or soon due, comes first in this wake. "
)


#: The next-step list's milestones clause, offered only while no milestones card
#: of the crewmate's waits on the user (:func:`milestones_card_waiting`).
_HEARTBEAT_NEW_MILESTONES = "new milestones proposed with set_key_results, "
#: The line that replaces it while such a card waits: the card is the user's
#: step, so a wake proposes no second one and spends no credits re-asking.
_HEARTBEAT_MILESTONES_WAITING = (
    "A milestones card you proposed already waits on the user, so this wake "
    "proposes no new milestones. "
)


#: The heartbeat's silent end, said before the wake's own work. With a work ledger
#: the open items count too: a quiet goals block is no reason to skip a stale item.
_HEARTBEAT_QUIET_END = (
    "When nothing above can move forward, call nothing_to_do at once, with no text before it.\n\n"
)
_HEARTBEAT_QUIET_END_LEDGER = (
    "When nothing above and no open item in your work ledger can move forward, call "
    "nothing_to_do at once, with no text before it.\n\n"
)


#: After the out-of-date line in a heartbeat: those writes are this wake's work, so
#: the nothing_to_do rule below it does not apply until they are done.
HEARTBEAT_STALE_COUNTS = (
    "Those writes are something this wake can move forward, so do them before "
    "anything else, then go on as below."
)


def stale_line_for(slug: str, member: str) -> str:
    """The out-of-date fields line for crewmate *member*'s check-in wake, or ``""``
    (``dashboard_agentic.member_stale_line``; never in an LTS build).
    Blocking IO. TOTAL."""
    from kiro_crew import dashboard_agentic

    return dashboard_agentic.member_stale_line(slug, member)


def needs_you_for(slot_key: str) -> str:
    """The ``[needs you]`` list, with titles, for the ledger *slot_key*'s thread
    conducts, or ``""`` (``ledger_attention.block_for_thread``). Blocking IO. TOTAL."""
    from kiro_crew import ledger_attention

    return ledger_attention.block_for_thread(slot_key, titles=True)


def _heartbeat_handoff(ledger: bool = False) -> str:
    """The hand-off line for a thread with the ``session_*`` tools."""
    return _HEARTBEAT_WORKERS_LEDGER if ledger else _HEARTBEAT_WORKERS_V2


def active_hours_line(rec: dict[str, Any]) -> str:
    """`` between 08:00 and 20:00`` when the heartbeat has a window, else ``""``.

    The wake tells the crewmate when its next wake is: with a window the gap
    across the quiet hours is longer than the interval, which is what it plans
    its hand-offs against.
    """
    hours = member_goals_hours.active_hours(rec["schedules"])
    if hours == member_goals_hours.ACTIVE_HOURS_ALL_DAY:
        return ""
    return f" between {hours[0]:02d}:00 and {hours[1]:02d}:00"


def heartbeat_prompt(
    rec: dict[str, Any],
    *,
    has_session_tools: bool,
    milestones_waiting: bool = False,
    ledger: bool = False,
    stale: str = "",
    upgrade: str = "",
    needs_you: str = "",
    changes: str | None = "",
) -> str:
    """The hidden turn of one heartbeat wake, built from the current goal record.

    Written as principles the crewmate phrases itself (RFC "Crewmate heartbeat"
    3.2-3.5): find what it can move forward, do it, record it where the user
    looks, and write in the chat only when the user would lose something by not
    knowing now. *has_session_tools* picks how long work is handed off
    (:func:`member_has_session_tools`). *milestones_waiting* (a milestones card
    of the crewmate's still waits on the user, :func:`milestones_card_waiting`)
    drops new milestones from the next steps and says why. *ledger*
    (:func:`kiro_crew.member_mate_tools.member_has_ledger_tools`) tracks a
    hand-off as a work-ledger item. *stale* is :func:`stale_line_for`: when it names
    out-of-date Dashboard fields it goes above the nothing_to_do rule as work this
    wake can move, so a quiet heartbeat does not end with the page still out of date.
    *upgrade* is ``page_upgrade.note_for``'s hint: a question for the owner, never a
    page change. *needs_you* is :func:`needs_you_for`, the open work items that wait on this
    conductor; it goes in the same place for the same reason. *changes* is the wake gate's
    sentence naming what changed since the last wake (``heartbeat_gate.change_line``);
    ``None`` for an ungated wake (a thread without the session tools), which keeps
    looking for the next step on every wake.
    """
    every = member_goals.interval_label(heartbeat_interval(rec["schedules"]))
    new_milestones = "" if milestones_waiting else _HEARTBEAT_NEW_MILESTONES
    waiting = _HEARTBEAT_MILESTONES_WAITING if milestones_waiting else ""
    return (
        "[Heartbeat] "
        + _PREAMBLE
        + f"{member_goals.progress_block(rec)}\n\n"
        + (f"{stale} {HEARTBEAT_STALE_COUNTS}\n\n" if stale else "")
        + (f"{upgrade}\n\n" if upgrade else "")
        + (f"{needs_you}\n\n" if needs_you else "")
        + (_HEARTBEAT_QUIET_END_LEDGER if ledger and has_session_tools else _HEARTBEAT_QUIET_END)
        + f"This is your heartbeat, a wake every {every}{active_hours_line(rec)} that lets you keep your "
        "work moving while the user is away. "
        + (_heartbeat_change_line(changes) if changes is not None else "")
        + "Look at your goals and milestones above and at the open items in "
        "your work ledger, then move forward whatever you can without the user: one "
        "thing or several, as the work calls for. "
        + (_HEARTBEAT_MET_CHANGED if changes is not None else _HEARTBEAT_MET_EVERY)
        + f"{new_milestones}or a draft the user can review and undo. "
        + waiting
        + "That is this wake's work. "
        + _HEARTBEAT_TIME
        + "Only a step that "
        "cannot be undone or that reaches outside (a push, a merge, a release, a "
        "message to someone else) waits for the user, recorded on your Dashboard "
        "tab. "
        + (_heartbeat_handoff(ledger) if has_session_tools else _HEARTBEAT_SMALL_STEPS)
        + _HEARTBEAT_PATROL
        + "Record what you did where the user looks: a tracked item's progress "
        "in your work ledger, the fields your Dashboard tab asks you to fill with "
        "dashboard_write, and a fresh milestone reading with key_result_progress. "
        "The user follows your work on your Dashboard tab, so the chat stays "
        "quiet.\n\n"
        "Write in the chat only when the user would lose something by not "
        "knowing now: you are blocked on a decision only they can make, "
        "something they asked for is done, or there is a surprise or a risk they "
        "would want to hear about at once, such as a broken build or a security "
        "problem. Everything else waits for the Weekly report. Otherwise end the "
        "turn with nothing_to_do and post nothing, which is also how a wake with "
        "nothing to move forward ends. Every word you write in this thread is "
        "shown to the user, so on a quiet end call nothing_to_do with no text "
        "before it and put any reason in its note; after it, write only "
        f"{session_directive.QUIET_END_TOKEN}, which nobody sees.\n\n"
        "When you need the user's answer, ask about one thing, once, with an "
        "[OPTIONS: ...] line at the end of your message rather than an "
        "ask_question card, and leave it at that rather than asking again in "
        "other words. No answer means not now: when the step can be undone, go "
        "ahead with the safe default and note that on your Dashboard tab; when "
        "it cannot, leave it and record it on your Dashboard tab as waiting on "
        "the user."
    )


def member_has_session_tools(member: str) -> bool:
    """Whether *member*'s thread is expected to hold the ``session_*`` tools.

    The same answer the context builder gives a member turn with no live session
    evidence, when it decides whether to inject the operating-mode block
    (``context._member_dispatch_held(None, cfg)``: the configured member backend
    is one that mounts the dispatch server per session), narrowed by the
    user-level switch-off of that server, which the mount itself also honours
    (``session_mcp_server_is_disabled``). It only chooses the heartbeat's
    wording, so any failure answers False: small steps in the thread work with
    or without the tools. Blocking IO.
    """
    try:
        from kiro_crew.agent_sdk.agent_specs import session_mcp_server_is_disabled
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.context import _member_dispatch_held
        from kiro_crew.members import MEMBER_DISPATCH_SERVER

        cfg = KiroCrewConfig.load()
        if not _member_dispatch_held(None, cfg, member):
            return False
        binding = cfg.agents.get(member)
        agent = getattr(binding, "kiro_agent", "") or None
        return not session_mcp_server_is_disabled(MEMBER_DISPATCH_SERVER, agent)
    except Exception:
        logger.debug("session tools check failed for %r", member, exc_info=True)
        return False


#: The run-log line of a check-in whose idle thread holds queued messages that
#: will send on their own (a drain held for child work, memory preparation).
QUEUE_WAITS_SKIP = "skipped: the Bot's queued messages wait to run"
BUSY_SKIP = "skipped: the Bot is busy"


def _idle_thread(state: Any, slot_key: str, member: str) -> tuple[Any, str]:
    """``(slot, "")`` when *member*'s open thread is idle, else ``(None, reason)``.

    A running turn (or a send's admission reservation) is busy. Queued messages
    that will send on their own come first and get their own reason; a card
    restored after a restart that nobody chose waits for a person, so it does not
    count (``slot_queue_repository.holds_sendable_entry``).
    """
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry

    slot = state.get_slot(slot_key)
    if (
        slot is None
        or getattr(slot, "mode", "") != members_mod.DM_SLOT_MODE
        or getattr(slot, "agent", "") != member
        or getattr(slot, "executor", "") == "remote"
    ):
        return None, "skipped: the Bot's thread is not open"
    if slot.running:
        return None, BUSY_SKIP
    if holds_sendable_entry(getattr(slot, "_queue", None)):
        return None, QUEUE_WAITS_SKIP
    return slot, ""


#: The run-log line of a check-in whose thread is not open and cannot be built.
UNLOADABLE_SKIP = "skipped: the Bot's thread could not be loaded"
LOAD_FAILED_SKIP = "skipped: loading the Bot's thread failed"


async def _load_thread(state: Any, slot_key: str) -> str:
    """Load *slot_key*'s thread when no slot holds it; ``""`` once it is loaded.

    A gateway restart can leave a crewmate's thread unloaded (its restore was
    deferred, or it fell outside the restore), and an idle sweep or a ✕ closes
    it; either way it stays unloaded until someone opens it. The owner's rule is
    that a mate's heartbeat always wakes the mate: a check-in is something the
    owner turned on, and its switch, not the tab, is how it stops. So a check-in
    loads its crewmate's DM thread itself, from its transcript, the way the
    member-thread endpoint reopens it (``adopt_closed``, which also reopens a
    closed thread and lets a close still saving its flag lose to the reload).
    That reopening is for the crewmate's own DM key alone; any other key keeps
    the restore's close-stays-closed rule. Only a thread that cannot be built
    (no transcript, or a binding that resolves to no crewmate) answers
    :data:`UNLOADABLE_SKIP`; a load that raised, which a later one may not,
    answers :data:`LOAD_FAILED_SKIP`.
    """
    if not slot_key or state.get_slot(slot_key) is not None:
        return ""
    # A stopping gateway would only tear the loaded thread down again.
    if gateway_stopping():
        return STOPPING_SKIP
    from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async
    from kiro_crew.dashboard.member_slot_retry import end_deferral, resume_parked_sends
    from kiro_crew.dashboard.state import load_window_off_loop

    is_member_dm = slot_key.startswith(members_mod.DM_SLOT_KEY_PREFIX)
    try:
        slot = await rehydrate_slot_from_history_async(state, slot_key, adopt_closed=is_member_dm)
    except Exception:
        logger.warning("goal check-in: loading the thread %s failed", slot_key, exc_info=True)
        return LOAD_FAILED_SKIP
    if slot is None:
        logger.warning("goal check-in: the thread %s could not be loaded", slot_key)
        return UNLOADABLE_SKIP
    if getattr(slot, "window_pending", False) is True:
        await load_window_off_loop(slot)
    logger.info("goal check-in: loaded the thread %s from its transcript", slot_key)
    # A thread the boot restore deferred is built now: its deferral ends here.
    end_deferral(state, slot_key)
    # An accepted send parked in the restored queue runs before the wake: the
    # idle check that follows then reads the thread as busy and the wake waits.
    await resume_parked_sends(state)
    return ""


async def _check_in_target(state: Any, job: Any) -> Any:
    """``(cadence, slug, member, binding, goals)`` for a check-in that should run now,
    else its one-line skip outcome: not a check-in, no Bot thread, its switch off or
    no goal, or the Bot paused."""
    cadence = cadence_of(job)
    if cadence is None:
        return "skipped: not a goal check-in"
    slug = str(job.managed_by)[len(MANAGED_PREFIXES[cadence]) :]
    if state is None:
        return "skipped: the dashboard is not running"
    try:
        members_mod.validate_slug(slug)
        binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
    except (members_mod.MemberSlugError, OSError):
        return "skipped: no Bot thread"
    if not binding:
        return "skipped: no Bot thread"
    member = binding.get("member")
    if not isinstance(member, str) or not member:
        return "skipped: no Bot thread"
    try:
        rec = await asyncio.to_thread(member_goals.read_goals, slug, member)
    except member_goals.GoalsUnreadable:
        logger.warning("goal check-in for %s: goal record unreadable", slug)
        return "skipped: goal record unreadable"
    if not rec["schedules"].get(cadence) or not member_goals.has_goal(rec):
        return "skipped: switch off or no goal"
    from kiro_crew import bot_pause, crew_pause

    await crew_pause.ensure_loaded()
    slot_key = binding.get("slot_key", "")
    if crew_pause.root_paused(slot_key) and not crew_pause.resume_running(slot_key):
        # Recorded as the run's result; nothing is owed, so Resume runs nothing.
        return bot_pause.PAUSED_SKIP
    return cadence, slug, member, binding, rec


#: How long after it fired a check-in waits for a Resume of its Bot and the turn that Resume
#: continued, within the 30 minutes a schedule's run may take, and how often it looks.
RESUME_WAIT_SECS = 1500.0
RESUME_POLL_SECS = 1.0
_monotonic = time.monotonic


async def _after_resume(state: Any, job: Any, target: Any, deadline: float, *, waits: bool) -> Any:
    """*target* once no Resume of its Bot runs and the turn that Resume continued is over.

    Resume continues the stopped turn only when no other turn started first. Each look reads
    the target again, so a check-in switched off, a Bot deleted or paused again and a
    gateway that stops end the wait with that skip. Past *deadline* the Bot is busy.
    *waits* is True when a Resume ran as the check-in fired, though it may be over by now.
    """
    from kiro_crew import crew_pause

    while not isinstance(target, str):
        _cadence, _slug, member, binding, _rec = target
        slot_key = binding.get("slot_key", "")
        running = crew_pause.resume_running(slot_key)
        waits = waits or running
        if not waits:
            break
        if gateway_stopping():
            return STOPPING_SKIP
        if not running and _idle_thread(state, slot_key, member)[1] not in (
            BUSY_SKIP,
            QUEUE_WAITS_SKIP,
        ):
            break
        if _monotonic() >= deadline:
            return BUSY_SKIP
        await asyncio.sleep(RESUME_POLL_SECS)
        target = await _check_in_target(state, job)
    return target


async def refresh_without_wake(state: Any, job: Any) -> None:
    """A Heartbeat's no-model step alone: the page's refresh scripts, when the model
    wake itself cannot run (the host waits for a sign-in). TOTAL."""
    try:
        target = await _check_in_target(state, job)
        if isinstance(target, str) or target[0] != member_goals.CADENCE_HEARTBEAT:
            return
        from kiro_crew.dashboard import page_refresh

        await page_refresh.run_page_refresh(getattr(state, "crons", None), target[1], target[2])
    except Exception:
        logger.warning("heartbeat refresh for %s failed", getattr(job, "id", "?"), exc_info=True)


async def fire(state: Any, job: Any, *, deadline: float | None = None, stops: Any = None) -> str:
    """Run one check-in for *job*'s crewmate; returns a one-line outcome for the run log.

    *deadline* is set only when a Resume that began during the reads makes it start over.
    *stops* is the caller's async governance gate. After a wait for a Resume it is asked about
    *job* again, before the last read of the switch, the Bot and the pause: when it answers
    True the check-in starts nothing and the outcome is empty.
    """
    from kiro_crew.dashboard.mate_welcome import (
        dispatch_hidden_turn,
        hidden_turn_language,
        with_language,
    )

    began = _monotonic()
    target = await _check_in_target(state, job)
    if isinstance(target, str):
        return target
    cadence, slug, member, binding, rec = target
    from kiro_crew import bot_pause, crew_pause

    waits = deadline is not None or crew_pause.resume_running(binding.get("slot_key", ""))
    if cadence == member_goals.CADENCE_HEARTBEAT and deadline is None:
        # The page's refresh scripts run first and need no model turn, so the page is
        # current even when the Bot is busy or the wake below ends quietly.
        from kiro_crew.dashboard import page_refresh

        await page_refresh.run_page_refresh(getattr(state, "crons", None), slug, member)
        # Summaries of the data already there, when it changed since the last one.
        from kiro_crew.dashboard import page_summaries
        from kiro_crew.dashboard.handlers.member_dashboard import _dashboard_slot

        # The slot the page reads, as a record tick derives it, not the DM binding's key.
        page_slot = await asyncio.to_thread(_dashboard_slot, member, slug)
        page_summaries.schedule(state, slug, member, page_slot)
    deadline = began + RESUME_WAIT_SECS if deadline is None else deadline
    fired = target
    target = await _after_resume(state, job, target, deadline, waits=waits)
    if isinstance(target, str):
        return target
    # Each look of a wait reads a new target. A start over counts as a wait too.
    waited = waits or target is not fired
    cadence, slug, member, binding, rec = target
    slot_key = binding.get("slot_key", "")
    skip = await _load_thread(state, slot_key)
    if skip:
        return skip
    # A Resume that began during the load: the turn it stopped may still run.
    if crew_pause.resume_running(slot_key):
        return await fire(state, job, deadline=deadline, stops=stops)
    slot, skip = _idle_thread(state, slot_key, member)
    if skip:
        return skip
    finished: list[dict[str, str]] = []
    upgrade, upgrade_version = "", 0
    dashboard = ""
    page_tools = True
    retro = False
    learn = True
    open_items: int | None = None
    gate_fp: dict[str, list[str]] | None = None
    if cadence == member_goals.CADENCE_DAILY:
        from kiro_crew.member_mate_tools import member_has_mate_tools

        dashboard = await asyncio.to_thread(
            lambda: dashboard_line(slug, rec, has_mate_tools=member_has_mate_tools(member))
        )
        # The out-of-date fields (`dashboard_agentic.stale_line`), said in the
        # review it asks for rather than left to the turn block alone.
        stale = await asyncio.to_thread(stale_line_for, slug, member)
        dashboard = "\n\n".join(part for part in (dashboard, stale) if part)
        page_tools = await asyncio.to_thread(_page_tools_on)
        from kiro_crew.member_mate_tools import member_has_ledger_tools

        retro = await asyncio.to_thread(member_has_ledger_tools, member)
        if retro:
            from kiro_crew.member_mate_tools import member_has_learn_tool

            open_items = await asyncio.to_thread(open_item_count, slot_key)
            learn = await asyncio.to_thread(member_has_learn_tool, member)
    if cadence in member_goals.REPORT_KINDS:
        finished = await asyncio.to_thread(finished_tasks, slot_key, cadence)
    if cadence == member_goals.CADENCE_HEARTBEAT:
        from kiro_crew.dashboard.mate_thread_wakes import dispatch_mounted

        # The live session's own mount answer wins, as for the operating-mode
        # block; the configured one decides only when the session reported none.
        mounted = dispatch_mounted(state, slot)
        has_tools = (
            mounted
            if mounted is not None
            else await asyncio.to_thread(member_has_session_tools, member)
        )
        from kiro_crew.member_mate_tools import member_has_ledger_tools

        ledger = await asyncio.to_thread(member_has_ledger_tools, member)
        stale = await asyncio.to_thread(stale_line_for, slug, member)
        # Only with the page tools the hint's yes needs, and while no Slack thread or
        # DM mirrors the reply: the question is the owner's, in this chat. Else it
        # stays owed (nothing is noted) for a later Heartbeat.
        from kiro_crew.dashboard.mate_thread_wakes import _mirrored
        from kiro_crew.member_mate_tools import member_has_page_tools

        if not _mirrored(state, slot) and await asyncio.to_thread(
            lambda: _page_tools_on() and member_has_page_tools(member)
        ):
            from kiro_crew.dashboard import page_upgrade

            upgrade, upgrade_version = await asyncio.to_thread(page_upgrade.note_for, slug)
        needs_you = await asyncio.to_thread(needs_you_for, slot_key) if ledger else ""
        waiting = await milestones_card_waiting(state, slot_key)
        # The wake gate: no model turn unless the Bot's own state changed since its
        # last wake (heartbeat_gate). Its own writes are read by no part. A thread
        # without the session tools works in small steps, one per wake, and its own
        # note of where it stopped is no change, so it is not gated.
        from kiro_crew.dashboard import heartbeat_gate

        changed: tuple[str, ...] = (heartbeat_gate.UNGATED,)
        if has_tools:
            gate_fp = await asyncio.to_thread(
                lambda: heartbeat_gate.fingerprint(
                    rec, slot_key, slot, slug=slug, member=member, upgrade=upgrade
                )
            )
            changed = heartbeat_gate.changes(state, slug, gate_fp, slot)
            if not changed:
                # Nothing new, but what left (a stall that ended, a wait entered) is
                # kept as seen, so its return or a change in it counts later.
                heartbeat_gate.remember(state, slug, gate_fp)
                return heartbeat_gate.UNCHANGED_SKIP
        await _after_gate(state, slug, member, slot_key, rec, changed)
        prompt = heartbeat_prompt(
            rec,
            has_session_tools=has_tools,
            milestones_waiting=waiting,
            ledger=ledger,
            stale=stale,
            upgrade=upgrade,
            needs_you=needs_you,
            changes=heartbeat_gate.change_line(changed) if has_tools else None,
        )
    else:
        prompt = reminder_prompt(
            rec,
            cadence,
            finished=finished,
            dashboard=dashboard,
            page_tools=page_tools,
            retro=retro,
            open_items=open_items,
            learn=learn,
        )
    # No tab opened this turn, so only the configured language is known; it
    # replaces the preamble's language sentence (mate_welcome.with_language).
    language = await asyncio.to_thread(
        hidden_turn_language, "", getattr(slot, "reply_language", "")
    )
    # The gate may queue, so it goes before the last read.
    if stops is not None and waited and await stops(job):
        return ""
    # The switch, the Bot and the pause may have changed during all of the above.
    target = await _check_in_target(state, job)
    if isinstance(target, str):
        return target
    # The one check for what began during the reads above, a turn or a stop of the gateway
    # included: no await from here to the dispatch. A Resume is asked about before the
    # skips: the turn it stopped may still run, and its Pause may still be on record.
    _cadence, _slug, member, binding, _rec = target
    slot_key = binding.get("slot_key", "")
    if gateway_stopping():
        return STOPPING_SKIP
    if crew_pause.resume_running(slot_key):
        return await fire(state, job, deadline=deadline, stops=stops)
    again, skip = _idle_thread(state, slot_key, member)
    if skip:
        return skip
    if again is not slot:
        return "skipped: the Bot's thread is not open"
    if crew_pause.holds_slot(slot):
        return bot_pause.PAUSED_SKIP
    if cadence == member_goals.CADENCE_HEARTBEAT and _monitor_loop_drives(slot_key):
        return LOOP_SKIP
    from kiro_crew.dashboard import heartbeat_gate

    if cadence != member_goals.CADENCE_HEARTBEAT:
        # This turn's landing would read as the pending Heartbeat's: settle that one now.
        heartbeat_gate.settle(state, slug, slot)
    # The landings so far: only one after this dispatch acknowledges its wake.
    landed_before = heartbeat_gate.landed(slot_key)
    started = dispatch_hidden_turn(
        state,
        slot,
        with_language(prompt, language, in_thread=True),
        human_seen=False,
        mirror_reply_only=cadence == member_goals.CADENCE_HEARTBEAT,
        sound_automation=True,
        goal_checkin=True,
    )
    if upgrade and started:
        # Once per page version: a wake that never started says it again next time.
        from kiro_crew.dashboard import page_upgrade

        await asyncio.to_thread(page_upgrade.mark_noted, slug, upgrade_version)
    if gate_fp is not None and started:
        # The next Heartbeat compares with this wake once its turn reached the model.
        heartbeat_gate.sent(state, slug, gate_fp, landed_before)
    return "started"


async def _after_gate(
    state: Any, slug: str, member: str, slot_key: str, rec: dict[str, Any], changed: Any
) -> None:
    """The recommendation hook (``heartbeat_hooks.after_gate``); a raise is logged and ignored."""
    from kiro_crew.dashboard import heartbeat_hooks

    try:
        await heartbeat_hooks.after_gate(
            state, slug=slug, member=member, slot_key=slot_key, rec=rec, changes=tuple(changed)
        )
    except Exception:
        logger.warning("heartbeat hook for %s failed", slug, exc_info=True)


#: The run-log line of a heartbeat that fired while the gateway was stopping.
STOPPING_SKIP = "skipped: the gateway is stopping"

#: The run-log line of a heartbeat that fired while a monitor loop drives the thread.
LOOP_SKIP = "skipped: a monitor loop is running"


def _monitor_loop_drives(slot_key: str) -> bool:
    """Whether a monitor loop that will fire again is bound to *slot_key*'s thread.

    Between two of its cycles the thread is idle, so the idle check alone would
    let a gateway wake (the heartbeat here, the stale-fields wake in
    ``stale_wake``) into work the loop already drives. The answer is the work
    ledger's own (``ledger_wake.worker_loop_will_fire``: the bare, ``dashboard_``
    and channel keys, an active bounded loop with budget left and not in its
    person-wait hold). A work-ledger patrol whose open items all wait on a person
    fires nothing until the ledger moves, with no bound on the hold, so it drives
    no work the wake would duplicate and does not count. Anything unreadable
    reads as no loop, so the wake runs as it would without one.
    """
    from kiro_crew import ledger_wake
    from kiro_crew.autonudge import get_instance

    return ledger_wake.worker_loop_will_fire(get_instance(), slot_key)


async def milestones_card_waiting(state: Any, slot_key: str) -> bool:
    """Whether a milestones card the crewmate proposed still waits on the user.

    A ``crewmate.key_results`` card in the thread that is pending or applying.
    While one waits, the wake's prompt drops new milestones from its next steps
    (:func:`heartbeat_prompt`), so a wake does not propose a second card the
    user has not answered. A card store that cannot be read counts as no card.
    """
    from kiro_crew.change_card_catalog import KIND_CREWMATE_KEY_RESULTS
    from kiro_crew.dashboard import change_cards

    try:
        store = change_cards.card_store_for(state)
        await store.warm()
        cards = store.pending(slot_key)
    except Exception:
        logger.debug("milestones card check: store unreadable for %s", slot_key, exc_info=True)
        return False
    open_status = (change_cards.STATUS_PENDING, change_cards.STATUS_APPLYING)
    return any(
        c.get("kind") == KIND_CREWMATE_KEY_RESULTS and c.get("status") in open_status for c in cards
    )


def gateway_stopping() -> bool:
    """Whether this gateway is shutting down (the process-wide ``shutdown_event``).

    A heartbeat that fires in that window would start a model turn the stop is
    about to cancel, paying for a wake that does nothing, so it skips instead.
    """
    import kiro_crew

    try:
        return kiro_crew.shutdown_event.is_set()
    except Exception:
        logger.debug("shutdown_event unreadable", exc_info=True)
        return False


def _folder_label(label: str) -> str:
    # A path segment: "/" would nest folders, so it reads as a dash.
    clean = label.replace("/", "-").strip() or "crewmate"
    return clean[:100]


def save_report(
    slug: str,
    member: str,
    label: str,
    *,
    kind: str,
    title: str,
    session_key: str,
    markdown: str = "",
    html: str = "",
) -> dict[str, Any]:
    """Save one report as an artifact under ``Crewmates/<name>/Reports``.

    The report is either *markdown* (a ``markdown`` artifact) or *html*, a whole
    self-contained page (an ``html`` artifact), and exactly one of the two is
    given. Both are marked :attr:`~kiro_crew.artifact_store.model.Artifact.goal_report`,
    so the viewer opens the page in the crewmate Dashboard page's sandbox. Records
    it on the goal record and returns ``{"slug", "title", "url", "folder",
    "format"}``. Blocking IO.
    """
    from kiro_crew.artifacts import get_default_folder_store, get_default_store

    if kind not in member_goals.REPORT_KINDS:
        raise member_goals.GoalError("invalid_report_kind", "a report is weekly or monthly")
    given = [
        (fmt, text)
        for fmt, text in (("markdown", markdown), ("html", html))
        if isinstance(text, str) and text.strip()
    ]
    if not given:
        raise member_goals.GoalError(
            "empty_report", "the report needs some text, as markdown or as html"
        )
    if len(given) > 1:
        raise member_goals.GoalError(
            "report_format_ambiguous", "send the report as markdown or as html, not both"
        )
    ((fmt, body),) = given
    if fmt == "html":
        size = len(body.encode("utf-8"))
        if size > member_goals.REPORT_HTML_MAX_BYTES:
            raise member_goals.GoalError(
                "report_too_large",
                f"the html report is {size} bytes, over the "
                f"{member_goals.REPORT_HTML_MAX_BYTES}-byte limit",
            )
    # The crewmate wrote the report: scrubbed like every goal string it writes,
    # in either format. A page draws its charts as inline SVG and embeds no raster
    # image, so the plain scrub costs it nothing.
    title = member_goals.scrub_text(title)
    body = member_goals.scrub_text(body)
    folder_path = REPORTS_FOLDER.format(name=_folder_label(label))
    folder_id = get_default_folder_store().resolve_path(folder_path, create_missing=True)
    art = get_default_store().create(
        name=title,
        content=body,
        kind=fmt,
        source="chat",
        description=f"{_NAMES[kind]} by {label}",
        tags=["goal-report", kind],
        folder_id=folder_id,
        session_key=session_key,
        goal_report=True,
    )
    member_goals.record_report(slug, member, kind=kind, artifact=art.slug, title=title)
    return {
        "slug": art.slug,
        "title": title,
        "url": f"/artifacts/{art.slug}",
        "folder": folder_path,
        "format": fmt,
    }
