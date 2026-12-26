"""The work board as Slack sees it: blocks, fallback text, the needs-you reply.

Pure functions of a :class:`~.model.BoardSnapshot`. Every string that reaches
Slack was already reduced to the published set by :mod:`.source` (titles and
summaries redacted and de-pinged); the branch names and PR URLs added here are
forge- or git-derived and pass the same redaction before they are used.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from kiro_crew.platform.context import redact_via_context
from kiro_crew.slack.code_channels import wrapup as _wrapup
from kiro_crew.slack.code_channels.board import model

#: Builds a dashboard deep link for a worker slot key ("" when none can be built).
LinkFor = Callable[[str], str]

#: The wrap-up's own words for a PR's state and its CI, so every surface agrees.
PR_WORDS = _wrapup._PR_WORDS
CI_WORDS = _wrapup._CI_WORDS

FALLBACK_PREFIX = "Work board"

#: A Conductor thread's board links its channel's canvas under these words.
CANVAS_LINK_TEXT = "All Conductor work in this channel"
#: The built-in Code tab's static ``tab_id`` (it has no persisted view id).
CODE_TAB_ID = "code"
#: A Slack id we put into a ``channel`` element, a channel id or a view id: 1 to
#: 64 ASCII letters and digits, checked character by character (nothing
#: trailing, not even a newline). The wrap-up's own check, shared.
_is_slack_id = _wrapup._is_slack_id


@dataclass(frozen=True)
class Tabs:
    """The channel's own tabs a message may deep-link to.

    Each is linked with a ``rich_text`` ``channel`` element whose ``tab_id`` is the
    view id ``setView`` answered with (`agents.conversations.setView`_), and the
    built-in Code tab with the static :data:`CODE_TAB_ID`. Only ids this gateway
    recorded for its own views are ever put here.

    .. _agents.conversations.setView: https://docs.slack.dev/reference/methods/agents.conversations.setView
    """

    channel_id: str = ""
    #: The Plan canvas tab's view id ("" while the channel has none).
    plan: str = ""
    #: The Workers tab's view id ("" while it has none).
    workers: str = ""
    #: Whether the Code tab shows the channel's diff (so a link to it lands on something).
    code: bool = False
    #: ``(PR number, view id)`` of each native pull-request tab.
    prs: tuple[tuple[int, str], ...] = ()
    #: The permalink of the canvas that holds the channel's Conductor work (a
    #: Conductor thread's board links it; ``""`` while the channel has none).
    canvas: str = ""

    def pr(self, number: int) -> str:
        for n, view_id in self.prs:
            if n == number:
                return view_id
        return ""

    @property
    def any(self) -> bool:
        return bool(self.channel_id) and bool(
            self.plan or self.workers or self.code or self.prs or self.canvas
        )


def tab_element(channel_id: str, tab_id: str) -> dict | None:
    """A ``channel`` rich-text element that opens *tab_id* in *channel_id*, or None."""
    if not (_is_slack_id(channel_id or "") and _is_slack_id(tab_id or "")):
        return None
    return {"type": "channel", "channel_id": channel_id, "tab_id": tab_id}


def tab_links(tabs: Tabs | None, *, workers: bool = True, code: bool = True) -> list[dict]:
    """``Plan · Workers · Code`` as channel-tab elements (empty when no tab can be linked)."""
    if tabs is None or not tabs.channel_id:
        return []
    links = []
    if tabs.plan:
        links.append(tab_element(tabs.channel_id, tabs.plan))
    if workers and tabs.workers:
        links.append(tab_element(tabs.channel_id, tabs.workers))
    if code and tabs.code:
        links.append(tab_element(tabs.channel_id, CODE_TAB_ID))
    out: list[dict] = []
    for link in links:
        if link is None:
            continue
        if out:
            out.append({"type": "text", "text": " · "})
        out.append(link)
    return out


def _escape(text: str) -> str:
    """Slack mrkdwn control characters, escaped as Slack documents."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _linkable(url: str) -> bool:
    """An http(s) URL the redaction leaves whole, with nothing that breaks a link."""
    return (
        url.startswith(("https://", "http://"))
        and redact_via_context(url) == url
        and not any(c in url for c in "<>| \n")
    )


def _link(url: str, text: str) -> str:
    if not _linkable(url):
        return _escape(text)
    return f"<{url}|{_escape(text)}>"


def pr_text(row: model.WorkerRow) -> str:
    """``"PR #12 open · tests passing"`` as plain text (CI only for a live PR), or ``""``.

    The one wording of a worker's PR, used by the wrap-up and the Code tab's
    worker headers.
    """
    if not row.pr_number:
        return ""
    head = f"PR #{row.pr_number} {PR_WORDS.get(row.pr_state, '')}".strip()
    ci = CI_WORDS.get(row.pr_ci, "")
    return f"{head} · {ci}" if ci and row.pr_state in {"open", "draft"} else head


def pr_words(row: model.WorkerRow) -> str:
    """:func:`pr_text` as mrkdwn, the ``PR #n`` part linked when the forge confirmed it."""
    text = pr_text(row)
    if not text:
        return ""
    label = f"PR #{row.pr_number}"
    return _link(_pr_url(row), label) + _escape(text[len(label) :])


def _pr_url(row: model.WorkerRow) -> str:
    """The row's PR URL when it may be linked: forge-confirmed, https, left whole."""
    url = row.pr_url
    return url if url.startswith("https://") and _linkable(url) else ""


def row_text(
    row: model.WorkerRow,
    link_for: LinkFor,
    *,
    now: datetime | None = None,
    brief: bool = False,
) -> str:
    """One worker's mrkdwn (the fallback look): title, then the same details and output.

    *brief* (a Conductor thread): ONE line, the title linking the worker's chat,
    its state word, then its PR and CI. Nothing the worker said or did.
    """
    when = now or datetime.now(timezone.utc)
    if brief:
        link = link_for(row.session_key) if row.session_key else ""
        head = f"*{_link(link, row.title)}*"
        parts = [
            "".join(_mrkdwn(e) for e in _brief_details(row)),
            "".join(_mrkdwn(e) for e in _output(row)),
        ]
        return (head + " · " + " · ".join(p for p in parts if p))[:2900]
    lines = [f"*{_escape(row.title)}*"]
    detail = "".join(_mrkdwn(e) for e in _details(row, when))
    if detail:
        lines.append(detail)
    meta: list[str] = []
    if row.branch:
        meta.append(f"`{_code_safe(redact_via_context(row.branch))}`")
    output = "".join(_mrkdwn(e) for e in _output(row))
    if output:
        meta.append(output)
    link = link_for(row.session_key) if row.session_key else ""
    if link:
        meta.append(_link(link, "Open in dashboard"))
    if meta:
        lines.append(" · ".join(meta))
    return "\n".join(lines)[:2900]


def _code_safe(text: str) -> str:
    """Text for inside a mrkdwn code span: one line, no backtick, mrkdwn escaped."""
    return _escape(" ".join(text.split()).replace("`", "'"))


def _mrkdwn(element: dict) -> str:
    """A rich-text element of :func:`_details` / :func:`_output` as mrkdwn."""
    text = str(element.get("text") or "")
    if element.get("type") == "user":
        user = str(element.get("user_id") or "")
        return f"<@{user}>" if user.isalnum() else ""
    if element.get("type") == "link":
        return _link(str(element.get("url") or ""), text)
    style = element.get("style") or {}
    if style.get("code"):
        return f"`{_code_safe(text)}`"
    if style.get("bold"):
        return f"*{_escape(text)}*"
    return _escape(text)


def _summary_section(snapshot: model.BoardSnapshot) -> dict:
    """The bold summary line, for the looks that have no plan title to carry it."""
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"*{_escape(snapshot.aggregate)}*"},
    }


def board_blocks(
    snapshot: model.BoardSnapshot,
    link_for: LinkFor,
    *,
    conductor_link: str = "",
    updated: str = "",
    look: str = "plan",
    block_seed: str = "",
    now: datetime | None = None,
    tabs: Tabs | None = None,
    brief: bool = False,
) -> list[dict]:
    """The pinned board message: Slack's own ``plan`` block, or the mrkdwn rows.

    *look* ``plan`` (the board) or ``rows`` (the fallback a client that refuses
    the plan block gets). *block_seed* makes every ``block_id`` new for each
    edit, as Slack requires of a plan; ``""`` leaves ids out (the digest's render).
    *tabs* deep-links the channel's own tabs: a ``Workers · Code`` line under the
    header and each task's ``PR #n`` to its pull-request tab. The mrkdwn rows
    carry no tab links (mrkdwn has no way to name a tab). A canvas of the
    channel's Conductor work (``tabs.canvas``) is linked from the header in
    either look.

    *brief* is a Conductor thread's board: the same message, one status row per
    worker (title, state, PR and CI), with no step, summary or branch, and the
    row's link to the worker's dashboard chat as the way to read more. It is
    posted INTO a thread other people read, so it shows only that.

    Either look lists the rows most urgent first (what needs the owner, what is
    stuck, what runs, what waits, what is finished) and puts each row's state
    word where it shows without opening the row (:func:`state_word`).
    """
    when = now or datetime.now(timezone.utc)
    stamp = f"Work board · updated {updated}" if updated else "Work board"
    context = stamp
    if conductor_link:
        context += " · " + _link(conductor_link, "Open the lead session in the dashboard")
    if tabs is not None and _linkable(tabs.canvas):
        context += " · " + _link(tabs.canvas, CANVAS_LINK_TEXT)
    blocks: list[dict] = [{"type": "context", "elements": [{"type": "mrkdwn", "text": context}]}]
    links = tab_links(tabs) if look == "plan" else []
    if links:
        blocks.append(_rich([{"type": "text", "text": "Tabs: "}, *links]))
    if look == "plan" and snapshot.rows:
        # The plan's own title is the summary line: it is not repeated above it.
        blocks.append(plan_block(snapshot, link_for, now=when, tabs=tabs, brief=brief))
    elif not snapshot.rows:
        blocks.append(_summary_section(snapshot))
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "No work dispatched yet. Each helper agent appears here once it starts.",
                },
            }
        )
    else:
        blocks.append(_summary_section(snapshot))
        for row in snapshot.shown:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": row_text(row, link_for, now=when, brief=brief),
                    },
                }
            )
        if snapshot.omitted:
            folded = f"+{snapshot.omitted} more items, listed in the dashboard"
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": folded}]})
    if brief and snapshot.rows:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": BRIEF_FOOTER}]})
    if block_seed:
        for index, block in enumerate(blocks):
            block["block_id"] = f"board-{block_seed}-{index}"
    return blocks


MAX_TASKS = model.MAX_TASKS
#: The words that set a row that needs the owner apart: its plan title leads with
#: them, and the plain rows say the same.
WAITING_LEAD = "Needs you"
_TASK_STATUS = {
    # Only a worker that is running shows Slack's spinner.
    model.WORKING: "in_progress",
    # Not running: Slack's empty circle. A waiting row shares it with idle rows
    # and stands apart by its title, which leads with WAITING_LEAD, and its link.
    model.WAITING_ON_YOU: "pending",
    model.BLOCKED: "error",
    model.IDLE: "pending",
    model.DONE: "complete",
    model.LOST: "error",
}
_ISSUE_PREFIX = re.compile(r"^(#\d+:\s*)")


def _common_prefix(rows: list[model.WorkerRow]) -> str:
    """The ``#123: `` prefix every row's title shares (``""`` when they do not all)."""
    first = _ISSUE_PREFIX.match(rows[0].title) if rows else None
    if first is None or len(rows) < 2:
        return ""
    prefix = first.group(1)
    return prefix if all(r.title.startswith(prefix) for r in rows) else ""


def _elapsed(stamp: str, now: datetime) -> str:
    try:
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        secs = int((now - then).total_seconds())
    except (TypeError, ValueError):
        return ""
    if secs < 0:
        return ""
    if secs < 60:
        return "<1m"
    minutes = secs // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h {minutes % 60}m"


_STEP_VERBS = ("Running ", "Editing ", "Reading ")


def _step_elements(step: str) -> list[dict]:
    """``Running `pytest -q``` as rich text: the verb plain, the call in code style."""
    for verb in _STEP_VERBS:
        if step.startswith(verb) and len(step) > len(verb):
            return [
                {"type": "text", "text": verb},
                {"type": "text", "text": step[len(verb) :], "style": {"code": True}},
            ]
    return [{"type": "text", "text": step}] if step else []


def _asked_call(row: model.WorkerRow) -> str:
    """The call a pending approval asks for, without its verb (``git push …``), or ``""``."""
    asked = row.step
    for verb in _STEP_VERBS:
        asked = asked.removeprefix(verb)
    return asked


def _rich(elements: list[dict]) -> dict:
    return {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": elements}]}


#: Under a Conductor thread's board: where the details are.
BRIEF_FOOTER = "Worker details stay in the dashboard: open a worker to read them."
_STATE_WORDS = {
    model.WORKING: "Working",
    model.IDLE: "Idle",
    model.WAITING_ON_YOU: WAITING_LEAD,
    model.BLOCKED: "Stuck",
    model.DONE: "Done",
    model.LOST: "Lost",
}
#: What a row that needs the owner needs, in fixed words (a Conductor thread's
#: board shows nothing the worker or the conductor wrote): by ``waiting_on``.
_BRIEF_NEEDS = {"approval": "approve its tool call"}
_BRIEF_NEEDS_ANSWER = "answer its question"


def state_word(row: model.WorkerRow) -> str:
    """A row's state in fixed words, the lead of its plan title: nothing the worker
    said, ran or reported. An idle row whose own pull request says what it waits
    on names it (:func:`~.model.idle_wait`): ``Idle, waiting on CI``."""
    if row.stopped:
        return "Stopped"
    if row.state == model.CLOSED:
        return (row.closed_as or "closed").capitalize()
    word = _STATE_WORDS.get(row.state, "Working")
    wait = model.idle_wait(row)
    return f"{word}, waiting on {wait}" if wait else word


def _brief_details(row: model.WorkerRow) -> list[dict]:
    """A row's state as fixed words (a Conductor thread's plain rows): nothing the
    worker said, ran or reported, however safe :mod:`.source` made it. A row that
    needs the owner says what for (:func:`_brief_needs`)."""
    element: dict = {"type": "text", "text": state_word(row)}
    if row.state == model.WAITING_ON_YOU:
        element["style"] = {"bold": True}
    return [element, *({**e, "text": f": {e['text']}"} for e in _brief_needs(row))]


def _brief_needs(row: model.WorkerRow) -> list[dict]:
    """What a row that needs the owner needs from them, in fixed words; else nothing."""
    if row.state != model.WAITING_ON_YOU:
        return []
    return [{"type": "text", "text": _BRIEF_NEEDS.get(row.waiting_on, _BRIEF_NEEDS_ANSWER)}]


def brief_snapshot(snapshot: model.BoardSnapshot) -> model.BoardSnapshot:
    """*snapshot* with what a worker said or ran taken off every row.

    A Conductor thread's board is read by whoever reads the thread, so the
    summary, current step, branch and approval wording never reach its renderer:
    a renderer bug cannot publish what the row does not hold. The title, state,
    PR and CI stay, with the keys the needs-you page and the stop overlay use.
    """
    return replace(
        snapshot,
        goal="",
        rows=tuple(
            replace(r, summary="", step="", branch="", approval_tool="", turn_started_at="")
            for r in snapshot.rows
        ),
    )


def _details(row: model.WorkerRow, now: datetime, elapsed: bool = True) -> list[dict]:
    """The row's status words; *elapsed* off leaves the minute counts out (a digest)."""
    if row.stopped:
        # A Stop from the Workers tab, until the worker's next turn starts.
        out: list[dict] = [
            {"type": "text", "text": "Stopped by "},
            {"type": "user", "user_id": row.stopped_by},
        ]
        if row.stopped_at:
            out.append({"type": "text", "text": f" · {row.stopped_at}"})
        return out
    if row.state == model.WAITING_ON_YOU:
        out = [{"type": "text", "text": f"{WAITING_LEAD}:", "style": {"bold": True}}]
        if row.waiting_on == "approval":
            asked = _asked_call(row)
            out.append({"type": "text", "text": " approve "})
            if asked:
                out.append({"type": "text", "text": asked, "style": {"code": True}})
            else:
                out.append({"type": "text", "text": row.approval_tool or "a tool"})
        elif row.waiting_on == "ask":
            # The conductor's question, relayed in its own reply: the worker's last
            # report is about something else, so it is not shown as the reason.
            out.append({"type": "text", "text": f" {_BRIEF_NEEDS_ANSWER}"})
        elif row.summary:
            out.append({"type": "text", "text": " " + row.summary})
        return out
    if row.state == model.WORKING:
        out = _step_elements(row.step or model.STEP_THINKING)
        took = _elapsed(row.turn_started_at, now) if elapsed else ""
        if took:
            out.append({"type": "text", "text": f" · {took}"})
        return out
    if row.state == model.IDLE:
        idle_for = _elapsed(row.report_stamp, now) if elapsed else ""
        text = f"{state_word(row)} · {idle_for}" if idle_for else state_word(row)
        note = row.step or row.summary
        return [{"type": "text", "text": f"{text} · {note}" if note else text}]
    label = model.row_label(row)
    text = f"{label[:1].upper()}{label[1:]}"
    if row.summary:
        text += f" · {row.summary}"
    return [{"type": "text", "text": text}]


def _ci_counts(row: model.WorkerRow) -> str:
    """``CI 4/6 passing · 2 running`` for a live PR, else its CI word, or ``""``."""
    if row.pr_state not in {"open", "draft"}:
        return ""
    if row.pr_checks is None:
        return CI_WORDS.get(row.pr_ci, "")
    passed, total, running = row.pr_checks
    if not total:
        return ""
    text = f"CI {passed}/{total} passing"
    if row.pr_ci == "failed":
        text += f" · {total - passed - running} failing"
    return f"{text} · {running} running" if running else text


def _output(row: model.WorkerRow, tabs: Tabs | None = None) -> list[dict]:
    """The row's PR and CI as rich text (``PR #12`` linked, ``merged``, CI counts).

    The PR opens its own tab when the channel has one (the tab is named ``PR #12``),
    else the forge.
    """
    if not row.pr_number:
        return []
    label = f"PR #{row.pr_number}"
    url = _pr_url(row)
    tab = tab_element(tabs.channel_id, tabs.pr(row.pr_number)) if tabs is not None else None
    if tab is not None:
        out: list[dict] = [tab]
    elif url:
        out = [{"type": "link", "url": url, "text": label}]
    else:
        out = [{"type": "text", "text": label}]
    state = PR_WORDS.get(row.pr_state, "") if row.pr_state != "open" else ""
    if state:
        out.append({"type": "text", "text": f" {state}"})
    ci = _ci_counts(row)
    if ci:
        out.append({"type": "text", "text": f" · {ci}"})
    return out


def plan_block(
    snapshot: model.BoardSnapshot,
    link_for: LinkFor,
    *,
    now: datetime,
    tabs: Tabs | None = None,
    brief: bool = False,
) -> dict:
    """One ``plan`` with one task per worker (Slack's own status marks, no emoji).

    Slack shows a task's mark and title, and its details only once the task is
    opened, so every title leads with the row's state word (:func:`state_word`).

    *brief*: each task's details are what a row that needs the owner needs, in
    fixed words, and a link to the worker's dashboard chat (see :func:`board_blocks`).
    """
    shown = list(snapshot.plan_rows)
    more = snapshot.total - len(shown)  # settled items not kept as rows count too
    prefix = _common_prefix(shown)
    tasks: list[dict] = []
    for row in shown:
        if row.state == model.CLOSED:
            status = "error" if row.closed_as == "rejected" else "complete"
        else:
            status = _TASK_STATUS.get(row.state, "in_progress")
        title = (row.title[len(prefix) :] if prefix else row.title) or row.title
        title = f"{state_word(row)}: {title}"
        details = _brief_needs(row) if brief else _details(row, now)
        if brief:
            link = link_for(row.session_key) if row.session_key else ""
            if _linkable(link):
                if details:
                    details = [*details, {"type": "text", "text": " · "}]
                details = [*details, {"type": "link", "url": link, "text": "Open in dashboard"}]
        elif row.state == model.WAITING_ON_YOU:
            # The title carries the words that set the row apart (it shares the
            # empty circle with idle rows), so the details don't repeat them.
            if details and details[0].get("text") == f"{WAITING_LEAD}:":
                details = details[1:]
                if details and details[0].get("type") == "text":
                    details = [
                        {**details[0], "text": str(details[0]["text"]).lstrip()},
                        *details[1:],
                    ]
        task: dict = {
            "task_id": row.item_id,
            "title": title,
            "status": status,
        }
        if row.state == model.WAITING_ON_YOU and not brief:
            # The one row that needs the owner says where to act on it.
            link = link_for(row.session_key) if row.session_key else ""
            if _linkable(link):
                details = [
                    *details,
                    {"type": "text", "text": " · "},
                    {"type": "link", "url": link, "text": "Open in dashboard"},
                ]
        if details:
            task["details"] = _rich(details)
        output = _output(row, tabs)
        if output:
            task["output"] = _rich(output)
        if _pr_url(row):
            task["sources"] = [{"type": "url", "url": row.pr_url, "text": f"PR #{row.pr_number}"}]
        tasks.append(task)
    if more:
        tasks.append(
            {
                "task_id": "more",
                "title": f"+{more} more, listed in the dashboard",
                # A fold, not running work: no spinner.
                "status": "pending",
            }
        )
    return {"type": "plan", "title": snapshot.aggregate, "tasks": tasks}


def fallback_text(snapshot: model.BoardSnapshot) -> str:
    """Notification / screen-reader text for the board (no markup)."""
    return f"{FALLBACK_PREFIX}: {snapshot.aggregate}"


def outcome_line(row: model.WorkerRow) -> str:
    """One wrap-up line: ``• Fix login: PR #12 merged`` / ``rejected, PR #9 closed``."""
    pr = pr_words(row)
    if row.state == model.CLOSED:
        outcome = _escape(row.closed_as or "closed")
        if pr:
            outcome += f", {pr}"
    elif pr:
        outcome = pr
    else:
        outcome = f"{_escape(model.row_label(row))}, no PR"
    return f"• {_escape(row.title)}: {outcome}"


def needs_you_text(
    row: model.WorkerRow, owner_id: str, link_for: LinkFor, *, brief: bool = False
) -> str:
    """The threaded reply that pages the owner for a worker that waits on them.

    *brief* (a Conductor thread): the worker's title and the link only, with no
    report line and no approval wording.
    """
    who = f"<@{owner_id}> " if owner_id and owner_id.isalnum() else ""
    if brief:
        text = f"{who}*{_escape(row.title)}* is waiting on you"
    elif row.waiting_on == "approval":
        text = f"{who}*{_escape(row.title)}* has a tool approval waiting on you"
        # The tool's kind only: the call itself is shown on the board alone, never
        # in a page that notifies.
        if row.approval_tool:
            text += f": approve {_escape(row.approval_tool)}"
    else:
        text = f"{who}*{_escape(row.title)}* is waiting on you"
        if row.summary:
            text += f": {_escape(row.summary)}"
    link = link_for(row.session_key) if row.session_key else ""
    if link:
        text += f" — {_link(link, 'Open in dashboard')}"
    return text


# ── The Workers tab (a block_kit view, published by ..tabs) ──────────────

#: The Workers tab's buttons. Stop's ``value`` is the row's ledger item id, an
#: opaque handle :mod:`..worker_stop` resolves against this channel's OWN board;
#: Open in dashboard is a url button (Slack still posts a no-op click for it).
WORKER_STOP_ACTION = "kc_cc_worker_stop"
WORKER_OPEN_ACTION = "kc_cc_worker_open"
#: Open workers the tab lists in full (three blocks each, under Slack's 50 with
#: the header, the overflow line and the done line).
WORKERS_TAB_ROWS = 14
#: Room the settled workers' one-line list may take (a context text holds 3,000).
_DONE_CHARS = 2400
#: Slack's limits on a confirm dialog's title and a button's text.
_CONFIRM_TITLE = 100
_BUTTON_TEXT = 75


def _status_elements(row: model.WorkerRow, now: datetime, elapsed: bool = True) -> list[dict]:
    """``Working · Running `pytest -q` · 4m`` / ``Needs you: approve `git push```."""
    if row.stopped:
        return _details(row, now, elapsed)
    if row.state == model.WORKING:
        return [{"type": "text", "text": "Working · "}, *_details(row, now, elapsed)]
    if row.state in {model.WAITING_ON_YOU, model.IDLE}:
        return _details(row, now, elapsed)
    word = {model.BLOCKED: "Stuck", model.LOST: "Lost"}.get(row.state)
    if word is None:
        return _details(row, now, elapsed)
    text = f"{word} · {row.summary}" if row.summary else word
    return [{"type": "text", "text": text}]


def _dashboard_url(url: str) -> str:
    """A url button target: :func:`_linkable`, within Slack's 3,000-character url limit."""
    return url if _linkable(url) and len(url) <= 3000 else ""


def _plain(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _worker_actions(row: model.WorkerRow, link_for: LinkFor) -> dict | None:
    elements: list[dict] = []
    url = _dashboard_url(link_for(row.session_key)) if row.session_key else ""
    if url:
        elements.append(
            {
                "type": "button",
                "action_id": WORKER_OPEN_ACTION,
                "text": {"type": "plain_text", "text": "Open in dashboard"},
                "url": url,
            }
        )
    if row.state == model.WORKING and row.session_key and not row.stopped:
        # Outlined (no style): Stop is a rare, deliberate act, never the primary one.
        elements.append(
            {
                "type": "button",
                "action_id": WORKER_STOP_ACTION,
                "text": {"type": "plain_text", "text": "Stop"},
                "value": row.item_id,
                "confirm": {
                    "title": {
                        "type": "plain_text",
                        "text": _plain(f"Stop {row.title}?", _CONFIRM_TITLE),
                    },
                    "text": {
                        "type": "plain_text",
                        "text": (
                            "This stops this helper agent and the agents it started. The "
                            "conductor and the other workers keep going."
                        ),
                    },
                    "confirm": {"type": "plain_text", "text": "Stop"},
                    "deny": {"type": "plain_text", "text": "Cancel"},
                },
            }
        )
    if not elements:
        return None
    for element in elements:
        element["text"]["text"] = _plain(element["text"]["text"], _BUTTON_TEXT)
    return {"type": "actions", "block_id": f"worker-{row.item_id}", "elements": elements}


def _settled_line(row: model.WorkerRow, tabs: Tabs | None) -> list[dict]:
    """``Done: <title> · PR #N · CI x/y`` as rich text, the PR opening its tab.

    A PR without a tab of its own (one that merged has none) links the forge. A
    closed item reads ``Rejected: <title>`` (or ``Abandoned``).
    """
    if row.state == model.DONE:
        head = "Done: "
    else:
        head = f"{(row.closed_as or 'closed').capitalize()}: "
    out: list[dict] = [{"type": "text", "text": head}, {"type": "text", "text": row.title}]
    if row.pr_number:
        out.append({"type": "text", "text": " · "})
        out.append(_output(row, tabs)[0])
        if row.pr_checks is not None and row.pr_checks[1]:
            passed, total, _running = row.pr_checks
            out.append({"type": "text", "text": f" · CI {passed}/{total}"})
    return out


def _line_length(elements: list[dict]) -> int:
    return sum(len(str(e.get("text") or "")) or 12 for e in elements)


def workers_view_blocks(
    snapshot: model.BoardSnapshot,
    link_for: LinkFor,
    *,
    tabs: Tabs | None = None,
    updated: str = "",
    now: datetime | None = None,
    elapsed: bool = True,
) -> list[dict]:
    """The interactive Workers tab: the board's own rows, with Stop and Open in dashboard.

    The same snapshot (and so the same redacted, de-pinged, host-scrubbed text)
    as the pinned board, laid out per worker: the title in bold; a status line
    (state, the call in flight, elapsed); the PR -- linked to its own tab when
    the channel has one -- with its CI count; then the buttons. Stop shows only
    while the worker is working. Settled workers fold into one line each at the
    bottom. *updated* (``HH:MM UTC``) and, with *elapsed* off, the minute counts
    are left out of the digest's render, so time passing alone changes nothing.
    """
    when = now or datetime.now(timezone.utc)
    header = f"Updated {updated}" if updated else "Workers"
    blocks: list[dict] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{_escape(snapshot.aggregate)}*"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": header}]},
    ]
    open_rows = model.by_urgency(r for r in snapshot.rows if not r.settled)
    settled = [r for r in snapshot.rows if r.settled]
    for row in open_rows[:WORKERS_TAB_ROWS]:
        lines: list[dict] = [{"type": "text", "text": row.title, "style": {"bold": True}}]
        status = _status_elements(row, when, elapsed)
        if status:
            lines += [{"type": "text", "text": "\n"}, *status]
        output = _output(row, tabs)
        if output:
            lines += [{"type": "text", "text": "\n"}, *output]
        blocks.append({"type": "divider"})
        block = _rich(lines)
        block["block_id"] = f"worker-{row.item_id}-text"
        blocks.append(block)
        actions = _worker_actions(row, link_for)
        if actions is not None:
            blocks.append(actions)
    more = len(open_rows) - WORKERS_TAB_ROWS
    if more > 0:
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"+{more} more, listed in the dashboard"}],
            }
        )
    if settled:
        done_lines: list[dict] = []
        used = 0
        kept = 0
        for row in reversed(settled):  # the most recent first
            line = _settled_line(row, tabs)
            size = _line_length(line) + 1
            if used + size > _DONE_CHARS:
                break
            if done_lines:
                done_lines.append({"type": "text", "text": "\n"})
            done_lines += line
            used += size
            kept += 1
        rest = len(settled) - kept
        if rest:
            done_lines.append({"type": "text", "text": f"\n+{rest} more"})
        blocks.append({"type": "divider"})
        done_block = _rich(done_lines)
        done_block["block_id"] = "workers-settled"
        blocks.append(done_block)
    return blocks
