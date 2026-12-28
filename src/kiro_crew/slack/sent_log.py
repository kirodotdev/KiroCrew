"""A local record of every Slack post the app itself makes.

Slack hands back a message ts for each post, and without it a post cannot be found
again, attributed or deleted: history reads drop bot messages, and a script cron's
``ctx.notify()`` gets the ts and keeps it nowhere. So :class:`RealSlackClient`, and
the relay door a Bot's channel server posts through (``channel_host.slack_relay``),
call :func:`record_off_loop` once for each post Slack accepted, and this module appends one
JSON line per post to ``<data home>/slack-posts/posts-YYYYMMDD.jsonl``.

A row carries when, what kind of post, where (channel, ts, thread_ts) and who sent
it, never the message text. The sender is the one the caller named with
:func:`posted_by` (a ``send_message`` caller's session key, a script cron's
``cron:<job id>``), else the cron run the post happened in, else ``slack-turn``
for a reply inside a Slack turn, else empty.

The files are written by :func:`platform_log_append.append_line`, which creates the
folder 0700 and each file 0600, and each day-file stops at :data:`MAX_FILE_BYTES`.
Files older than :data:`RETENTION_DAYS` are deleted by the next append. Writing a
row never fails the post: an unwritable home logs a warning and the post stands.
``kirocrew slack-posts`` lists the rows (:func:`read_rows`).
"""

from __future__ import annotations

import asyncio
import atexit
import errno
import json
import logging
import os
import re
import stat
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)

_STEM = "posts-"
_DAY_FILE_RE = re.compile(rf"^{re.escape(_STEM)}(\d{{8}})\.jsonl$")

#: Day-files older than this are deleted. A month covers a cleanup that starts
#: after the owner notices a noisy cron, which is usually days later.
RETENTION_DAYS = 30

#: Ceiling on one day-file. A row is under 300 bytes, so this is over ten thousand
#: posts in a day; a runaway caller costs a bounded file and one warning.
MAX_FILE_BYTES = 4 * 1024 * 1024

#: Most rows ``kirocrew slack-posts`` holds and lists; a real install posts far fewer
#: in the retention window, and a larger one is cut to its newest rows.
MAX_LISTED_ROWS = 100_000

#: Most writes held at once, running or queued. Past it a post's row is dropped with
#: a warning, and the backlog's drain logs how many were: a stalled data home then
#: costs at most this many parked rows on one thread of this module's own, never
#: the shared executor DNS and the rest use.
MAX_PENDING_WRITES = 256

#: Longest channel, ts, thread or file id kept on a row; Slack's are under 30.
_MAX_FIELD_CHARS = 64

#: Longest sender kept on a row, written and read: the longest dashboard session
#: key, a slot key (``dashboard.slot_buffers.MAX_SLOT_KEY_CHARS``) behind its
#: ``dashboard:`` prefix, so two sessions never share a sender. Spelled out, not
#: imported: that module loads the dashboard's state. Cron and Bot keys are shorter.
_MAX_SENDER_CHARS = len("dashboard:") + 255 - len(".jsonl")

#: Furthest a Slack ts may sit from the local clock and still date its row. A ts
#: is Slack's clock at the post, so it dates the post better than the moment the
#: answer arrived; past this the local clock dates the row instead. Within it, a
#: local clock behind Slack's can file a post made near UTC midnight under a day the
#: local clock has not reached, so ``kirocrew slack-posts`` lists it only once the
#: local date catches up.
_MAX_TS_SKEW = timedelta(hours=1)

_SENDER: ContextVar[str] = ContextVar("slack_post_sender", default="")

_lock = threading.Lock()
_full_reported: set[str] = set()
#: Writes queued or running. Counted down by the writer thread itself, so a loop
#: that closes before its post's row is written cannot leave a count behind.
_pending = 0  # process-cache-ok: live in-flight count, every test drains it to zero
_pending_lock = threading.Condition()
#: Rows dropped at the cap since the backlog last drained; logged once it does.
_dropped = 0  # process-cache-ok: reset to zero each time the backlog drains
#: The pending rows' writes, oldest first; :func:`_write_next` takes from the front.
_queue: deque[Callable[[], None]] = deque()  # process-cache-ok: emptied as every test drains

#: Longest a restart or an exit waits for queued rows. A healthy row takes
#: milliseconds; the second-signal force exit's deadline counts this bound.
SHUTDOWN_DRAIN_SECONDS = 2.0
_DRAIN_POLL_SECONDS = 0.02
_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker thread only
#: Its own lock: :data:`_lock` can be held by a stalled write, and the loop takes this one.
_pool_lock = threading.Lock()
_swept_on: date | None = None


def _now() -> datetime:
    """The current UTC time: one seam, so a test can hold the day fixed."""
    return datetime.now(timezone.utc)


def log_dir() -> Path:
    """``<data home>/slack-posts`` -- not created by this call."""
    return config_dir() / "slack-posts"


def log_path(when: date | None = None) -> Path:
    """The day-file for *when* (default: today, UTC)."""
    day = when or _now().date()
    return log_dir() / f"{_STEM}{day:%Y%m%d}.jsonl"


@contextmanager
def posted_by(sender: str) -> Iterator[None]:
    """Name *sender* on every post made inside the block (and the tasks it starts).

    A cron run's key (``cron:<job id>:<run>``) is recorded as its job, ``cron:<job id>``.
    """
    named = str(sender or "")
    if named.startswith("cron:"):
        named = "cron:" + named.removeprefix("cron:").split(":")[0]
    token = _SENDER.set(named[:_MAX_SENDER_CHARS])
    try:
        yield
    finally:
        _SENDER.reset(token)


def current_sender() -> str:
    """Who the post being made now is attributed to, or ``""`` when nobody is known."""
    named = _SENDER.get()
    if named:
        return named
    # Imported here: both modules sit on the gateway's start-up path already, and
    # this keeps the log free of a cron-service import at module scope.
    from kiro_crew.cron_service.claims import RUN_CLAIM
    from kiro_crew.slack.agent_sessions.fence import current_scope

    run = RUN_CLAIM.get()
    if run is not None and run[0]:
        return f"cron:{run[0]}"
    if current_scope() is not None:
        return "slack-turn"
    return ""


def build_row(
    kind: str,
    channel: str,
    ts: str,
    *,
    thread_ts: str | None = None,
    file_id: str = "",
    sender: str | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    """One row, timed *at* (default now). *sender* defaults to :func:`current_sender`.

    Holds no message text.
    """
    row: dict[str, Any] = {
        "time": (at or _now()).isoformat(timespec="seconds"),
        "kind": kind[:_MAX_FIELD_CHARS],
        "channel": channel[:_MAX_FIELD_CHARS],
        "ts": ts[:_MAX_FIELD_CHARS],
        "thread_ts": (thread_ts or "")[:_MAX_FIELD_CHARS],
        "sender": (current_sender() if sender is None else sender)[:_MAX_SENDER_CHARS],
    }
    if file_id:
        row["file"] = file_id[:_MAX_FIELD_CHARS]
    return row


def append(row: dict[str, Any]) -> bool:
    """Append *row* as one JSON line. Never raises. Returns whether it was written."""
    # Imported here, not at module scope: the pinned-file append stack is only
    # needed once a post is recorded or listed, and a module that imports this
    # one to name a sender should not load it.
    from kiro_crew.platform_log_append import LogFull, append_line

    path = log_path(_day_of_row(row))
    try:
        line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        append_line(path, line.encode("utf-8"), max_bytes=MAX_FILE_BYTES)
    except LogFull:
        key = str(path)
        with _lock:
            first = key not in _full_reported
            _full_reported.add(key)
        if first:
            logger.warning(
                "slack posts: a post was not recorded because its row would take %s past"
                " the %d-byte daily limit",
                path.name,
                MAX_FILE_BYTES,
            )
        return False
    except Exception as exc:
        logger.warning("slack posts: could not record a post: %s", exc)
        return False
    sweep_expired()
    return True


def _day_of_row(row: dict[str, Any]) -> date | None:
    """The UTC day of the row's own ``time``, so a row and its day-file never straddle midnight."""
    try:
        return datetime.fromisoformat(str(row.get("time"))).astimezone(timezone.utc).date()
    except ValueError:
        return None


def record(
    kind: str,
    channel: str,
    ts: str,
    *,
    thread_ts: str | None = None,
    file_id: str = "",
    sender: str | None = None,
    at: datetime | None = None,
) -> bool:
    """Record one post Slack accepted at *at*. Never raises; a post with no ts or file is skipped."""
    if not channel or not (ts or file_id):
        return False
    row = build_row(kind, channel, ts, thread_ts=thread_ts, file_id=file_id, sender=sender, at=at)
    return append(row)


def record_off_loop(
    kind: str,
    channel: str,
    ts: str,
    *,
    thread_ts: str | None = None,
    file_id: str = "",
    sender: str | None = None,
) -> None:
    """Queue :func:`record` on this module's own thread and return without waiting.

    Called on the event loop right after Slack accepted a post. It never suspends, so
    a cancel (Stop, shutdown) cannot land between the accepted post and its caller
    getting the ts, and a stalled data home never holds the post. The row, sender
    included, is built here and is all a queued write keeps: nothing of the caller's
    context (a cron run's job and task) outlives the post, and every kept field is
    already cut to its cap. With :data:`MAX_PENDING_WRITES` already held, the row is
    dropped instead.
    """
    global _dropped, _pending
    # Timed here, not when the writer gets to it: a queue that waits past UTC
    # midnight must not move the row to the next day. A message or stream is timed
    # by its own ts, so a post made just before midnight whose answer arrives after
    # it stays in its own day; an upload has no ts and keeps the time it arrived.
    # Built before a slot is taken, so a field that cannot be rendered holds none.
    try:
        accepted = _ts_time(ts) or _now()
        row = build_row(
            kind, channel, ts, thread_ts=thread_ts, file_id=file_id, sender=sender, at=accepted
        )
    except Exception:
        logger.warning("slack posts: could not build a %s post's row", kind, exc_info=True)
        return
    with _pending_lock:
        held = _pending
        if held < MAX_PENDING_WRITES:
            _pending += 1
        else:
            _dropped += 1
    if held >= MAX_PENDING_WRITES:
        logger.warning("slack posts: %d writes are pending; a %s post is not recorded", held, kind)
        return

    def write() -> None:
        try:
            record(
                row["kind"],
                row["channel"],
                row["ts"],
                thread_ts=row["thread_ts"],
                file_id=row.get("file", ""),
                sender=row["sender"],
                at=accepted,
            )
        finally:
            _release()

    # Queued in acceptance order; each job the writer runs takes the oldest row, so a
    # job submitted early (the first post's build is still starting the thread)
    # cannot write a later post's row first.
    with _pending_lock:
        _queue.append(write)
    try:
        pool = _pool
        if pool is not None:
            pool.submit(_write_next)
        else:
            # Building the pool starts its thread, so the first post builds it off
            # the loop. On the teardown pool, never the default executor: a full
            # default pool would hold the build until the stall watchdog exits the
            # gateway, as executors.channel_settings_pool_off_loop avoids too.
            # Submitted to the pool itself, not through the loop: nothing awaits
            # the build, and an asyncio future would keep the posting context (a
            # cron run's job and task) alive for as long as the build is queued.
            from kiro_crew.executors import subprocess_executor

            subprocess_executor().submit(_build_and_submit)
    except Exception:
        # A pool shut down at exit, or one that refuses the build: the post Slack
        # accepted still returns to its caller, without its row.
        _drop_one()
        logger.warning("slack posts: could not start a %s post's write", kind, exc_info=True)


def _ts_seconds(ts: str) -> float | None:
    """A Slack ts as seconds since the epoch, or ``None`` when it is not one."""
    try:
        seconds = float(ts)
    except ValueError:
        return None
    return seconds if seconds == seconds else None  # NaN is not a time


def _ts_time(ts: str) -> datetime | None:
    """The UTC time a Slack *ts* names, when it is within :data:`_MAX_TS_SKEW` of now."""
    seconds = _ts_seconds(ts)
    if seconds is None:
        return None
    try:
        when = datetime.fromtimestamp(seconds, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return when if abs(when - _now()) <= _MAX_TS_SKEW else None


def _write_next() -> None:
    """Write the oldest queued row (on the writer thread)."""
    with _pending_lock:
        write = _queue.popleft() if _queue else None
    if write is not None:
        write()


def _drop_one() -> None:
    """Drop one queued row whose job will never run."""
    with _pending_lock:
        dropped = _queue.pop() if _queue else None
    if dropped is not None:
        _release()


def _release() -> None:
    global _dropped, _pending
    with _pending_lock:
        _pending -= 1
        dropped = _dropped if _pending <= 0 else 0
        if dropped:
            _dropped = 0
        _pending_lock.notify_all()
    if dropped:
        logger.warning(
            "slack posts: %d posts were not recorded while the writer was behind", dropped
        )


def drain_for_shutdown(timeout: float = SHUTDOWN_DRAIN_SECONDS) -> bool:
    """Wait for the queued rows to be written. Returns True when none remain.

    A restart's exec and a hard exit skip ``atexit``, and the writer is left out of
    the exit join, so a row still queued then would be lost: the restart and exit
    paths call this first (``pre_exec_stops.drain_queued_writes``). Bounded, so a
    stalled data home delays the exit and never holds it.
    """
    with _pending_lock:
        done = _pending_lock.wait_for(lambda: _pending <= 0, timeout)
        left = _pending
    if not done:
        logger.warning("slack posts: %d row(s) were not written before exit", left)
    return done


async def drain_for_shutdown_async(timeout: float = SHUTDOWN_DRAIN_SECONDS) -> bool:
    """:func:`drain_for_shutdown` awaited on the loop, holding no executor thread.

    Waits on the loop itself, so a saturated teardown pool cannot queue the wait
    behind it: nothing pending answers at once, and the whole wait is bounded by
    *timeout*, with the same warning when rows remain.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        with _pending_lock:
            left = _pending
        if left <= 0:
            return True
        if loop.time() >= deadline:
            logger.warning("slack posts: %d row(s) were not written before exit", left)
            return False
        await asyncio.sleep(_DRAIN_POLL_SECONDS)


def _build_and_submit() -> None:
    """Build the writer pool off the loop, then queue one row's write on it. Never raises."""
    try:
        _write_pool().submit(_write_next)
    except Exception:
        # A thread the host refuses to start: the row is dropped, the post stands.
        _drop_one()
        logger.warning("slack posts: could not start the writer thread", exc_info=True)


def _write_pool() -> ThreadPoolExecutor:
    """The one thread rows are written on, started by the first post. Named ``mc-slackposts``.

    An :class:`EnqueueOnlyThreadPoolExecutor`, so a submit from the loop takes no lock
    a thread start holds. Left out of the exit join, so a write stuck on a stalled data
    home cannot hold up the gateway's shutdown: the restart and exit paths drain the
    queued rows first, for at most :data:`SHUTDOWN_DRAIN_SECONDS`
    (:func:`drain_for_shutdown`).
    """
    from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="mc-slackposts", join_at_exit=False
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


@contextmanager
def _pinned_folder() -> Iterator[tuple[int | None, Path]]:
    """The record's folder held pinned: ``(dir fd, path)`` on POSIX, ``(None, path)`` on Windows.

    On POSIX every name is opened relative to the descriptor. Windows pins with held
    handles instead and names files by path, so the path handed out is the one the
    pin resolved and holds, re-checked once the handles are open: a junction above
    the data home that is retargeted before the pin is refused, and one retargeted
    while it is held cannot move a scan, read or unlink into another tree.
    """
    from kiro_crew import platform_compat
    from kiro_crew.platform_log_append import pinned_log_dir

    directory = log_dir()
    if platform_compat.IS_POSIX:
        with pinned_log_dir(directory) as dir_fd:
            yield dir_fd, directory
        return
    resolved = directory.parent.resolve(strict=True) / directory.name
    with pinned_log_dir(resolved) as dir_fd:
        if resolved.resolve(strict=True) != resolved:
            raise OSError(errno.ELOOP, "slack posts folder was redirected")
        yield dir_fd, resolved


def sweep_expired(today: date | None = None) -> int:
    """Delete day-files older than :data:`RETENTION_DAYS`, once per UTC day per process.

    Only regular files whose name this module writes are touched, listed and
    unlinked through the pinned folder the append uses. Never raises.
    """
    global _swept_on
    day = today or _now().date()
    with _lock:
        if _swept_on == day:
            return 0
        _swept_on = day
    cutoff = day - timedelta(days=RETENTION_DAYS)
    removed = 0
    try:
        with _pinned_folder() as (dir_fd, directory):
            listing = os.scandir(dir_fd if dir_fd is not None else str(directory))
            with listing:
                for entry in listing:
                    stamped = _day_of(entry.name)
                    if stamped is None or stamped >= cutoff:
                        continue
                    # One file that cannot go (on Windows, one held open without
                    # delete sharing) is skipped, and the rest are still swept.
                    try:
                        if not stat.S_ISREG(entry.stat(follow_symlinks=False).st_mode):
                            continue
                        if dir_fd is not None:
                            os.unlink(entry.name, dir_fd=dir_fd)
                        else:  # pragma: no cover - Windows
                            os.unlink(entry.path)
                    except OSError as exc:
                        logger.debug(
                            "slack posts: could not delete %s (%s)",
                            entry.name,
                            type(exc).__name__,
                        )
                        continue
                    removed += 1
    except Exception as exc:
        logger.debug("slack posts: sweep skipped (%s)", type(exc).__name__)
    return removed


def _day_of(name: str) -> date | None:
    match = _DAY_FILE_RE.fullmatch(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def _read_day_file(name: str, dir_fd: int | None, directory: Path) -> tuple[str, bool]:
    """One day-file's text and whether it was cut at the size cap.

    ``("", False)`` when it is absent, a link, or not a single-link regular file.
    Opened non-blocking, so a FIFO planted under the name cannot hang the reader,
    and read up to :data:`MAX_FILE_BYTES`, the most the writer ever puts in one.
    """
    from kiro_crew.bounded_read import bounded_read

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if dir_fd is not None:
            fd = os.open(name, flags, dir_fd=dir_fd)
        else:  # pragma: no cover - Windows: the pin is a held handle, not a dir fd
            from kiro_crew import platform_compat

            # The open itself refuses a reparse point at the name, so a link swapped
            # in after any check is never followed (ELOOP, as on POSIX).
            fd = platform_compat.open_file_no_reparse(directory / name, nonblocking=True)
    except (FileNotFoundError, IsADirectoryError):  # Windows refuses to open a folder
        return "", False
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # a link under the day-file's name
            return "", False
        raise
    # Checked on the bare descriptor: fdopen refuses a folder with an error, and a
    # folder under a day-file's name is skipped like any other non-file.
    try:
        info = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        return "", False
    with os.fdopen(fd, "rb") as handle:
        data = bounded_read(handle, MAX_FILE_BYTES + 1)
    cut = len(data) > MAX_FILE_BYTES
    return data[:MAX_FILE_BYTES].decode("utf-8", errors="replace"), cut


#: The fields a row may carry, with the longest value kept for each.
_ROW_FIELDS = {
    "time": _MAX_FIELD_CHARS,
    "kind": _MAX_FIELD_CHARS,
    "channel": _MAX_FIELD_CHARS,
    "ts": _MAX_FIELD_CHARS,
    "thread_ts": _MAX_FIELD_CHARS,
    "sender": _MAX_SENDER_CHARS,
    "file": _MAX_FIELD_CHARS,
}


def _clean_row(raw: Any) -> dict[str, str] | None:
    """*raw* as a row of short strings in the known fields, or ``None`` for no post.

    The file is anyone's who can write the data home, so nothing it holds is
    passed on as it was read: unknown keys are dropped, every value becomes a
    string at most as long as the writer allows, and a row that names neither a
    message ts nor a file is not a post.
    """
    if not isinstance(raw, dict):
        return None
    row = {
        key: value[:cap]
        for key, cap in _ROW_FIELDS.items()
        if isinstance(value := raw.get(key), str)
    }
    return row if row.get("ts") or row.get("file") else None


def clamp_days(days: int) -> int:
    """*days* within 1..RETENTION_DAYS + 1.

    Older day-files are swept, so a longer window reads nothing more.
    """
    return min(max(1, days), RETENTION_DAYS + 1)


def read_rows(
    days: int = 7, *, today: date | None = None, channel: str = "", sender: str = ""
) -> list[dict[str, str]]:
    """The newest :data:`MAX_LISTED_ROWS` matching rows of the last *days* UTC days.

    Oldest first. *channel* keeps one channel id and *sender* senders starting with
    it, applied before the cap, so other senders' posts never push a match out.
    Unparseable lines are skipped. A day-file past :data:`MAX_FILE_BYTES` is read up
    to the cap, and a window holding more rows than are kept says so; both on stderr.
    """
    day = today or _now().date()
    # Bytes per file are capped, but a file of minimal rows still parses into
    # millions of dicts, so the rows held are capped too: the newest are kept.
    rows: deque[dict[str, str]] = deque(maxlen=MAX_LISTED_ROWS)
    seen = 0
    days = clamp_days(days)
    names = [log_path(day - timedelta(days=o)).name for o in range(days - 1, -1, -1)]
    try:
        # Read through the pinned folder, as the sweep deletes through it: a link
        # planted under the folder's or a day-file's name is never followed.
        with _pinned_folder() as (dir_fd, directory):
            for name in names:
                text, cut = _read_day_file(name, dir_fd, directory)
                if cut:
                    _note(f"{name} is over {MAX_FILE_BYTES} bytes; read up to that")
                # "\n" only: the writer ends each row with it, and str.splitlines
                # would also split a row at a U+2028 inside one of its strings.
                for line in text.split("\n"):
                    try:
                        row = _clean_row(json.loads(line))
                    except (ValueError, RecursionError):
                        continue
                    if row is None or (channel and row.get("channel") != channel):
                        continue
                    if sender and not row.get("sender", "").startswith(sender):
                        continue
                    rows.append(row)
                    seen += 1
    except FileNotFoundError:
        return []
    if seen > MAX_LISTED_ROWS:
        _note(f"{seen} matching posts in the window; showing the newest {MAX_LISTED_ROWS}")
    # Rows land in the order their answers arrived, which two posts made at once
    # can swap; listed by time and then ts, they read in the order Slack took them.
    return sorted(rows, key=_listing_order)


def _listing_order(row: dict[str, str]) -> tuple[str, float]:
    """A row's place in the listing: its time, then its ts; an upload, which has
    no ts, after the posts of the same second."""
    seconds = _ts_seconds(row.get("ts", ""))
    return row.get("time", ""), float("inf") if seconds is None else seconds


def _note(text: str) -> None:
    print(f"kirocrew slack-posts: {text}", file=sys.stderr)


def run_command(*, days: int, channel: str = "", sender: str = "", as_json: bool = False) -> None:
    """``kirocrew slack-posts``: print the recorded posts, filtered, oldest first."""
    # Every message names the window actually read, not a longer one asked for.
    days = clamp_days(days)
    try:
        rows = read_rows(days, channel=channel, sender=sender)
    except OSError as exc:
        # A linked or unreadable folder or day-file is reported, not skipped.
        print(f"kirocrew slack-posts: cannot read {log_dir()}: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    if as_json:
        print(json.dumps(rows, ensure_ascii=True, indent=2))
        return
    if not rows:
        window = f"in the last {days} day{'s' if days != 1 else ''}"
        if channel or sender:
            print(f"No matching Slack posts {window}.")
        else:
            print(f"No Slack posts recorded {window}.")
        return
    from kiro_crew.terminal_safe import safe_terminal_line

    def cell(value: Any) -> str:
        # Anything that can write the data home can write a row, so a control
        # character, a newline or a tab is shown as text, never acted on.
        return safe_terminal_line(str(value or "-")).replace("\t", "\\x09")

    # A file upload has no message ts, so its column shows the file id instead.
    columns = ("time", "channel", "ts or file", "thread_ts", "kind", "sender")
    table = [columns] + [
        (
            cell(row.get("time")),
            cell(row.get("channel")),
            cell(row.get("ts") or row.get("file")),
            cell(row.get("thread_ts")),
            cell(row.get("kind")),
            cell(row.get("sender")),
        )
        for row in rows
    ]
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    for line in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip())
