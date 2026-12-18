"""A channel's Conductor work in progress, kept in one Slack canvas.

A Conductor thread's board is a message inside its thread: replies fold it away,
and a channel with several Conductor threads has one board per thread. This keeps
the same brief rows in ONE canvas per channel, which Slack shows as a tab of the
channel, so the work in progress is found without opening a thread.

* **The canvas is the app's own.** The first thread with work in progress makes
  it (`canvases.create`_ with the channel id, which tabs it there) and its id is
  kept on the channel's surface record. Every later write replaces the whole
  document of THAT id (`canvases.edit`_). The channel's own canvas, and any canvas
  a person made, is never read, edited or deleted. Once made, the channel's
  access is lowered to read (`canvases.access.set`_), so nobody types into a page
  that is replaced whole; the page says so too.
* **One section per Conductor thread**, while it has work in progress: a link
  back to the thread, the board's summary line and one table row per task (name,
  state, PR and CI, the worker's dashboard chat). Rendered from
  :func:`~.render.brief_snapshot`, so it holds nothing a worker said or ran. A
  thread whose tasks are all settled, or that ended, leaves the canvas.
* **A task's name is the only text an agent wrote.** It is written as a code
  span, where Slack parses no markdown: no image, unfurl, mention or link in a
  name reaches the canvas. Every link is an inline link (never ``![](...)``, which
  Slack fetches): the thread's permalink, the worker's dashboard chat, the PR.
* **Writes are cheap.** Only when the document changed (it carries no time
  stamp), at most once per :data:`MIN_WRITE_GAP_SECS` per channel; a write held
  back is sent by the pass the board re-arms (:func:`take_retry`).
* **Without the scope nothing changes.** It runs only while the install's
  recorded bot scopes hold :data:`SCOPE`. A refusal Slack gives anyway (a plan
  without canvases, an org policy) turns the canvas off for that channel until
  the gateway restarts, with one log line; the thread boards go on as before.

Several threads of one channel write under one lock per channel, each replacing
only its own section. The sections the canvas shows are kept in memory; the
conductors that had one are kept on the record, so after a restart each is asked
for again through its own board refresh.

.. _canvases.create: https://docs.slack.dev/reference/methods/canvases.create
.. _canvases.edit: https://docs.slack.dev/reference/methods/canvases.edit
.. _canvases.access.set: https://docs.slack.dev/reference/methods/canvases.access.set
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from kiro_crew import slack_manifest
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.slack import features
from kiro_crew.slack.channel_policy import SlackChannelRefused
from kiro_crew.slack.code_channels import surface, surface_store
from kiro_crew.slack.code_channels.board import model, publisher, render
from kiro_crew.slack.code_channels.surface_store import room_key
from kiro_crew.slack.retry import _retry_after_secs, is_retryable_slack_error

logger = logging.getLogger(__name__)

#: The bot scope every call here needs.
SCOPE = slack_manifest.CONDUCTOR_CANVAS_SCOPE
#: The canvas's title: the name of its channel tab.
TITLE = "Conductor work board"
NOTICE = (
    "_Kiro Crew keeps this page current: the work in progress of each Conductor "
    "thread in this channel. Edits made here are replaced._"
)
EMPTY = "No Conductor thread in this channel has work in progress."
#: Shortest gap between two writes of one channel's canvas (``canvases.edit`` is
#: Tier 3, as ``chat.update`` is: the board's own gap).
MIN_WRITE_GAP_SECS = publisher.MIN_EDIT_GAP_SECS
#: How long a write Slack could not take now waits: doubled per failure in a row
#: up to the cap, and never less than Slack's ``Retry-After``.
RETRY_SECS = 60.0
_RETRY_CAP_SECS = 3600.0
#: How often a thread's permalink that could not be read is asked for again.
_LINK_RETRY_SECS = 60.0
#: Slack answers meaning the canvas is gone (a person deleted it): made again.
_GONE = frozenset({"canvas_not_found", "canvas_deleted"})
#: Slack's own "try again" answers, besides ``slack.retry``'s rule.
_TRANSIENT = publisher._BOARD_TRANSIENT | {"canvas_editing_locked"}
_MAX_TRACKED = 4096

#: ``channel -> conductor session key -> (thread anchor ts, section markdown)``:
#: the sections the channel's canvas shows, as Slack last took them.
_sections: dict[str, dict[str, tuple[str, str]]] = {}
#: ``channel -> (canvas id, permalink, digest of the document last written)``, as
#: this process last wrote it: read before the record, so a pointer the store
#: could not save never makes a second canvas.
_made: dict[str, tuple[str, str, str]] = {}
_locks: dict[str, LoopBoundLock] = {}
#: ``channel -> clock`` of its last write, the clock before which none is sent,
#: and the writes Slack could not take since the last one it took.
_last_write: dict[str, float] = {}
_not_before: dict[str, float] = {}
_failures: dict[str, int] = {}
#: ``board room -> seconds`` a held-back write should be tried again after.
_retry_at: dict[str, float] = {}
#: ``channel -> Slack's answer`` that turned its canvas off in this process.
_off: dict[str, str] = {}
#: Channels whose recorded conductors were asked for their sections again.
_asked: set[str] = set()
#: ``(channel, anchor) -> (permalink, clock it was read)``.
_thread_links: dict[tuple[str, str], tuple[str, float]] = {}
#: ``channel -> clock`` its canvas's permalink was last asked for.
_link_tried: dict[str, float] = {}
#: ``channel -> clock`` of its last failed pointer save, pending a retry.
_record_pending: dict[str, float] = {}
#: The removals of ended threads a timer started (kept so they are not collected).
_dropping: set[asyncio.Task[None]] = set()
_told = {"scope": False}


def _on(channel: str) -> bool:
    """Whether *channel*'s canvas may be written: the scope is granted and Slack
    has not refused it here."""
    if channel in _off:
        return False
    if SCOPE in (features.granted_scopes() or ()):
        return True
    if not _told["scope"]:
        _told["scope"] = True
        logger.info("conductor work canvas: off, the Slack app holds no %s scope", SCOPE)
    return False


def _known(channel: str) -> tuple[str, str, str]:
    """The channel's canvas ``(id, permalink, digest)``: as written here, else as
    recorded (from the store's memory; empty before it loads)."""
    made = _made.get(channel)
    if made is not None:
        return made
    record = surface_store.store().loaded_get(channel)
    if record is None:
        return "", "", ""
    return record.work_canvas_id, record.work_canvas_link, record.work_canvas_digest


def tabs(binding: Any) -> render.Tabs | None:
    """The thread board's link to its channel's canvas (None while there is none)."""
    channel = str(binding.channel_id)
    link = _known(channel)[1] if _on(channel) else ""
    return render.Tabs(channel_id=channel, canvas=link) if link else None


def take_retry(room: str) -> float:
    """The delay a held-back write of *room*'s section should wait, once (``0``: none)."""
    return _retry_at.pop(room, 0.0)


async def sync(
    binding: Any,
    snapshot: model.BoardSnapshot | None,
    *,
    link_for: render.LinkFor | None = None,
    admits: Callable[[], bool] | None = None,
) -> None:
    """Bring the channel's canvas up to this thread's *snapshot*. Never raises.

    ``None`` takes the thread's section out (:func:`drop`).
    """
    try:
        await _sync(binding, snapshot, link_for or (lambda key: ""), admits)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("conductor work canvas of %s: not written", binding.channel_id, exc_info=True)


async def drop(binding: Any) -> None:
    """A thread that ended (or whose Conductor was turned off) leaves the canvas."""
    from kiro_crew.slack.code_channels import board as board_pkg

    # A queued refresh of an old anchor must not remove a Conductor that moved.
    if any(
        live.channel_id == binding.channel_id
        and live.session_key == binding.session_key
        and not live.ended_at
        for live in board_pkg._loaded_threads()
    ):
        return
    await sync(binding, None)


async def _sync(
    binding: Any,
    snapshot: model.BoardSnapshot | None,
    link_for: render.LinkFor,
    admits: Callable[[], bool] | None,
) -> None:
    channel, key = str(binding.channel_id), str(binding.session_key or "")
    slack = surface.slack()
    if not key or slack is None or not _on(channel):
        return
    section = ""
    if snapshot is not None and snapshot.overall not in (
        model.OVERALL_DONE,
        model.OVERALL_EMPTY,
    ):
        link = await _thread_link(slack, channel, str(binding.anchor_ts))
        section = _section(binding, render.brief_snapshot(snapshot), link_for, link)
    if not section and key not in _sections.get(channel, {}) and not _known(channel)[0]:
        return  # nothing of this thread to show or take out, and no canvas to keep current
    async with _lock(channel):
        await _write(slack, binding, section, admits, clearing=snapshot is None)


def _lock(channel: str) -> LoopBoundLock:
    lock = _locks.get(channel)
    if lock is None:
        lock = _locks[channel] = LoopBoundLock()
    return lock


async def _write(
    slack: Any,
    binding: Any,
    section: str,
    admits: Callable[[], bool] | None,
    *,
    clearing: bool,
) -> None:
    """Write the channel's document with this thread's *section* in it (``""``:
    taken out), when that changes it. Under the channel's lock.

    ``_sections`` holds what the canvas shows: this thread's section joins it
    only once Slack took the write, so rows its own send gate refused are never
    carried into the canvas by another thread's write.
    """
    from kiro_crew.slack.code_channels import board as board_pkg

    channel, room, key = str(binding.channel_id), room_key(binding), str(binding.session_key)
    record = await surface_store.get_async(channel)
    shown = _sections.get(channel, {})
    if channel not in _asked:
        _asked.add(channel)
        # After a restart the other threads' sections are not in memory: each
        # conductor recorded with one is asked for it through its own board refresh.
        for other in record.work_canvas_sessions if record is not None else ():
            if other not in shown and other != key:
                board_pkg.note_ledger_write(other)
    staged = {k: v for k, v in shown.items() if k != key}
    if section:
        staged[key] = (str(binding.anchor_ts), section)
    canvas_id, link, written = _known(channel)
    if canvas_id and channel in _record_pending:
        await _record(channel, canvas_id, link, written)
    if not canvas_id and not staged:
        return
    document = _document(staged)
    digest = hashlib.sha256(document.encode()).hexdigest()
    if canvas_id and written == digest:
        _show(channel, staged)
        await _relink(slack, channel)
        return
    now = publisher._clock()
    hold = _not_before.get(channel, now) - now
    if not clearing and channel in _last_write:
        hold = max(hold, MIN_WRITE_GAP_SECS - (now - _last_write[channel]))
    if hold > 0:
        _again(binding, room, hold, clearing)
        return
    if not await surface.outbound_permitted():
        return
    if not clearing and await surface.is_archived(binding):
        return

    def writable() -> bool:
        # The board's own send gate (scope, Stop), asked right before each write.
        # Taking an ended thread's rows out shows less, so only the policy is asked.
        return clearing or publisher._writable(
            channel, admits, thread_ts=str(binding.anchor_ts), room=room
        )

    fresh = False
    try:
        if canvas_id:
            if not writable():
                return
            try:
                await slack.replace_canvas(channel, canvas_id, document)
            except Exception as exc:
                if publisher._code(exc) not in _GONE:
                    raise
                # A person deleted it: forgotten, and made again by a thread
                # that has work in progress to show.
                canvas_id = link = ""
                _made[channel] = ("", "", "")
        if not canvas_id:
            if clearing or not staged:
                # No canvas to write and none made for a removal: the thread
                # that left is forgotten, so a later canvas never shows it.
                _show(channel, staged)
                return
            if not writable():
                return
            # shortcut: a create whose answer is lost leaves a canvas nothing
            # records; adopt it by title if that shows up in practice.
            canvas_id = str(await slack.create_canvas(channel, TITLE, document) or "")
            if not canvas_id:
                raise RuntimeError("no canvas id")
            fresh = True
    except Exception as exc:
        wait = _failed(channel, exc)
        if wait:
            _again(binding, room, wait, clearing)
        return
    # Slack took the write: kept in memory before any further call, then saved
    # on disk. A failed save is retried on later passes.
    _show(channel, staged)
    _last_write[channel] = now
    _not_before.pop(channel, None)
    _failures.pop(channel, None)
    await _record(channel, canvas_id, link, digest)
    if fresh:
        surface.audit(
            "slack", "slack.conductor_thread.canvas", "allowed", f"channel={channel} id={canvas_id}"
        )
        try:
            await slack.set_canvas_read_only(channel, canvas_id)
        except Exception as exc:
            logger.info(
                "conductor work canvas of %s: people can still edit it (%s)",
                channel,
                publisher._code(exc) or exc,
            )
    await _relink(slack, channel)


def _show(channel: str, sections: dict[str, tuple[str, str]]) -> None:
    """What *channel*'s canvas shows now. Never evicted: a section dropped here
    would leave the canvas on the next write while its thread still works."""
    if sections:
        _sections[channel] = sections
    else:
        _sections.pop(channel, None)


async def _record(channel: str, canvas_id: str, link: str, digest: str) -> None:
    """Keep the canvas's pointer: in memory first, then on the channel's record."""
    _made[channel] = (canvas_id, link, digest)
    now = publisher._clock()
    tried = _record_pending.get(channel)
    if tried is not None and now - tried < _LINK_RETRY_SECS:
        return
    try:
        await surface_store.update_async(
            channel,
            work_canvas_id=canvas_id,
            work_canvas_link=link,
            work_canvas_digest=digest,
            work_canvas_sessions=sorted(_sections.get(channel, {})),
        )
    except Exception:
        _record_pending[channel] = now
        logger.warning("conductor work canvas of %s: pointer not stored", channel, exc_info=True)
    else:
        _record_pending.pop(channel, None)


async def _relink(slack: Any, channel: str) -> None:
    """Read the canvas's permalink while it is not known, at most once per
    :data:`_LINK_RETRY_SECS`: asked again on the board's later passes, whether
    or not the document changed."""
    canvas_id, link, digest = _known(channel)
    now = publisher._clock()
    tried = _link_tried.get(channel)
    if link or not canvas_id or (tried is not None and now - tried < _LINK_RETRY_SECS):
        return
    _link_tried[channel] = now
    link = await _canvas_link(slack, canvas_id)
    if link:
        await _record(channel, canvas_id, link, digest)


def _again(binding: Any, room: str, wait: float, clearing: bool) -> None:
    """Try a write that was held back again after *wait*.

    A live thread's rides its board's own re-arm (:func:`take_retry`). A thread
    that ended has no board refresh left, so its removal gets a timer of its own.
    """
    if not clearing:
        _retry_at[room] = wait
        return
    loop = asyncio.get_running_loop()

    def _fire() -> None:
        task = loop.create_task(drop(binding))
        _dropping.add(task)
        task.add_done_callback(_dropping.discard)

    # A clean context, as the board's own re-arm timer has: no Stop fence of
    # the caller rides along.
    loop.call_later(wait, _fire, context=contextvars.Context())


def _failed(channel: str, exc: BaseException) -> float:
    """A write Slack did not take: the seconds to wait before it is tried again,
    or ``0`` when no retry can cure it and the channel's canvas is off until the
    gateway restarts.

    The channel policy's own refusal waits too: the policy may admit the channel
    again, and the board message is refused by the same check meanwhile.
    """
    code = publisher._code(exc) or type(exc).__name__
    if is_retryable_slack_error(exc) or code in _TRANSIENT or isinstance(exc, SlackChannelRefused):
        count = _failures[channel] = _failures.get(channel, 0) + 1
        backoff = min(RETRY_SECS * 2 ** min(count - 1, 6), _RETRY_CAP_SECS)
        wait = max(backoff, _retry_after_secs(exc) or 0.0)
        _not_before[channel] = publisher._clock() + wait
        logger.info("conductor work canvas of %s: not written (%s); retrying", channel, code)
        return wait
    _off[channel] = code
    logger.warning(
        "conductor work canvas of %s: Slack refused it (%s); off until the gateway "
        "restarts, the thread boards go on without it",
        channel,
        code,
    )
    return 0.0


async def _canvas_link(slack: Any, canvas_id: str) -> str:
    try:
        link = str(await slack.canvas_permalink(canvas_id) or "")
    except Exception as exc:
        logger.info("conductor work canvas: permalink not read: %s", publisher._code(exc) or exc)
        return ""
    return link if _plain_url(link) else ""


async def _thread_link(slack: Any, channel: str, anchor: str) -> str:
    """The thread's permalink (``chat.getPermalink``), read once; a failed read is
    asked again after :data:`_LINK_RETRY_SECS`."""
    now = publisher._clock()
    cached = _thread_links.get((channel, anchor))
    if cached is not None and (cached[0] or now - cached[1] < _LINK_RETRY_SECS):
        return cached[0]
    try:
        link = str(await slack.get_permalink(channel, anchor) or "")
    except Exception:
        link = ""
    if len(_thread_links) > _MAX_TRACKED:
        _thread_links.clear()
    _thread_links[(channel, anchor)] = (link if _plain_url(link) else "", now)
    return _thread_links[(channel, anchor)][0]


def _plain_url(url: str) -> bool:
    """A URL safe inside ``[text](url)``: linkable as the board's are, no bracket."""
    return render._linkable(url) and not any(c in url for c in "()[]")


def _md_link(url: str, text: str) -> str:
    return f"[{text}]({url})" if _plain_url(url) else text


def _name(text: str) -> str:
    """Text an agent wrote, as a code span: one line, where Slack parses no
    markdown, with nothing that ends the span or the table cell."""
    plain = " ".join(str(text).split()).replace("`", "'").replace("|", "¦")
    return f"`{plain}`" if plain else "`-`"


def _fixed(elements: list[dict]) -> str:
    """The board's own rich-text elements (fixed words, counts, a PR link) as markdown."""
    out = []
    for element in elements:
        text = str(element.get("text") or "")
        if element.get("type") == "link":
            text = _md_link(str(element.get("url") or ""), text)
        elif (element.get("style") or {}).get("bold"):
            text = f"**{text}**"
        out.append(text)
    return "".join(out)


def _started(anchor: str) -> str:
    try:
        when = datetime.fromtimestamp(float(anchor), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return f", started {when:%b} {when.day}, {when:%H:%M} UTC"


def _section(
    binding: Any, snapshot: model.BoardSnapshot, link_for: render.LinkFor, thread_link: str
) -> str:
    """One thread's part of the canvas: fixed words, counts and links, and each
    task's name as a code span."""
    if getattr(binding, "channel_wide", False) is True:
        head = "**Channel Conductor**"
    else:
        head = f"**Conductor thread{_started(str(binding.anchor_ts))}**"
    if thread_link:
        head += " · " + _md_link(thread_link, "Open the thread")
    lines = [
        head,
        "",
        snapshot.aggregate,
        "",
        "| Task | State | PR | Worker |",
        "|---|---|---|---|",
    ]
    rows = snapshot.plan_rows
    for row in rows:
        chat = link_for(row.session_key) if row.session_key else ""
        cells = (
            _name(row.title),
            _fixed(render._brief_details(row)),
            _fixed(render._output(row)),
            _md_link(chat, "Open in dashboard") if _plain_url(chat) else "",
        )
        lines.append("| " + " | ".join(cells) + " |")
    more = snapshot.total - len(rows)
    if more:
        lines += ["", f"+{more} more, listed in the dashboard"]
    return "\n".join(lines)


def _document(held: dict[str, tuple[str, str]]) -> str:
    """The whole canvas: the notice, then each thread's section, newest thread first."""
    sections = [text for _anchor, text in sorted(held.values(), reverse=True)]
    return "\n\n---\n\n".join([NOTICE + ("" if sections else f"\n\n{EMPTY}"), *sections]) + "\n"


def reset_for_tests() -> None:
    for table in (
        _sections,
        _made,
        _locks,
        _last_write,
        _not_before,
        _failures,
        _retry_at,
        _off,
        _thread_links,
        _link_tried,
        _record_pending,
    ):
        table.clear()
    _asked.clear()
    for task in _dropping:
        try:
            task.cancel()
        except RuntimeError:  # its loop is closed: nothing left to cancel
            pass
    _dropping.clear()
    _told["scope"] = False
