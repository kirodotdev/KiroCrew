"""Reporting, progress persistence, and output formatting for the task runner."""

from __future__ import annotations

import errno
import hashlib
import inspect
import logging
import os
import re
import stat
import time
from collections import Counter
from pathlib import Path
from typing import Awaitable, Callable, Protocol, Union, cast

from kiro_crew import git_coord, platform_compat
from kiro_crew.hooks import is_unc_shape, screen_windows_linked_ancestors
from kiro_crew.safety_override import safety_override
from kiro_crew.security import redact_exfiltration_urls
from kiro_crew.task_models import (
    PROGRESS_FILE,
    SESSION_PREFIX,
    Project,
    Task,
    TaskStatus,
    VerificationStatus,
)
from kiro_crew.task_planner import group_parallel_tasks

logger = logging.getLogger(__name__)

# One word per task status, shared by the progress file and the completion notice.
TASK_STATUS_ICONS: dict[TaskStatus, str] = {
    TaskStatus.PASSED: "Passed",
    TaskStatus.FAILED: "Failed",
    TaskStatus.IN_PROGRESS: "Running",
    TaskStatus.REVIEWING: "Reviewing",
    TaskStatus.PENDING: "Pending",
    TaskStatus.SKIPPED: "Skipped",
    TaskStatus.CANCELLED: "Cancelled",
}

# The lead of a passed line in TASK_PROGRESS.md. Files written before the status
# words led with U+2705 instead, and a checkpoint on disk is read back on resume,
# so both spellings count.
_PASSED_LEAD = "(?:\u2705|Passed)"  # emoji-ok: old saved lead


# ── Notifications ──


class SessionAwareNotify(Protocol):
    """A notification sink that also accepts the run's originating conversation.

    ``session_key`` is keyword-only **with a default** so a sink can adopt it
    without changing its positional shape. It names the conversation the run was
    started FROM, which is what lets a sink route a stall-worthy notice back to
    the surface the operator is watching instead of one hard-wired destination.
    Empty means "no originating conversation" (a dashboard or CLI start), never
    "route it anywhere".
    """

    def __call__(
        self, title: str, body: str, task_id: str = "", *, session_key: str = ""
    ) -> Awaitable[None]: ...


LegacyNotify = Callable[[str, str, str], Awaitable[None]]

# A union, not one widened signature, because no single signature is satisfied by
# both shapes: a Protocol declaring ``session_key`` rejects every sink that
# predates it (the CLI's printer, a dozen test doubles), while
# ``Callable[[str, str, str], ...]`` rejects the caller for passing the keyword.
# Spelling the transition in the type keeps mypy checking the arity of both,
# where a ``Callable[..., Awaitable[None]]`` escape hatch would check neither.
NotifyCallback = Union[SessionAwareNotify, LegacyNotify]


def _accepts_session_key(callback: NotifyCallback) -> bool:
    """Whether *callback* takes the ``session_key`` keyword.

    Probed rather than assumed, and probed rather than discovered by letting the
    ``TypeError`` fly: :func:`notify` swallows sink failures at debug level, so
    an unconditional keyword handed to a legacy three-argument sink would not
    surface anywhere — that sink's notifications would simply stop arriving. A
    ``TypeError`` retry is no better, since it cannot tell an arity mismatch
    from one raised inside the sink's own body. An unintrospectable callable
    (a C builtin) reads as legacy, which is the lossless direction.
    """
    try:
        inspect.signature(callback).bind("", "", "", session_key="")
    except (TypeError, ValueError):
        return False
    return True


async def notify(
    title: str,
    body: str,
    run: Project | None = None,
    callback: NotifyCallback | None = None,
    *,
    session_key: str = "",
) -> None:
    """Send notification via callback if registered."""
    if run:
        label, _ = redact_exfiltration_urls(run.name or Path(run.spec_path).stem)
        title = f"[{label}] {title}"
    title = redact_exfiltration_urls(title)[0]
    body = redact_exfiltration_urls(body)[0]
    if callback:
        task_id = run.task_id if run else ""
        try:
            # Widen the call only when there is a conversation to carry, so a
            # notification with no origin reaches every sink through the exact
            # call shape it accepts without ``session_key``.
            if session_key and _accepts_session_key(callback):
                await cast(SessionAwareNotify, callback)(
                    title, body, task_id, session_key=session_key
                )
            else:
                await cast(LegacyNotify, callback)(title, body, task_id)
        except Exception:
            logger.debug("Notification failed", exc_info=True)


# ── Progress Persistence ──


def _spec_mark(spec_content: str) -> str:
    """The short mark of a spec's text that the progress file carries."""
    return hashlib.sha256(spec_content.strip().encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _quoted(text: str) -> str:
    """*text*, which can be a command's output, so that no line of it reads as one of the
    progress file's own: every line after the first is indented."""
    return "\n    ".join(text.splitlines())


def save_progress(run: Project) -> None:
    """Write TASK_PROGRESS.md next to the spec file, when the run has one."""
    if run.execution_context and run.execution_context.memory_mode != "persistent":
        return
    if not run.spec_path:
        # Ad-hoc plans have no spec directory.  Treating Path("").parent as a
        # destination leaks TASK_PROGRESS.md into the gateway's current working
        # directory (and into the repository during tests).
        return
    spec_dir = Path(run.spec_path).parent
    progress_path = spec_dir / PROGRESS_FILE
    try:
        elapsed = (run.finished_at or time.time()) - run.started_at
        lines: list[str] = [
            "# Task Progress\n",
            f"**Spec:** `{Path(run.spec_path).name}`\n",
            f"**Text:** `{_spec_mark(run.spec_content)}`\n",
            f"**Status:** {run.status}\n",
            f"**Elapsed:** {int(elapsed)}s\n",
            f"**Tokens:** {run.tokens_used}\n",
            f"**Replans:** {run.replan_count}\n",
            "",
            "## Tasks\n",
        ]
        if run.owns_task_dir and run.work_dir and not run.worktree_path:
            # The runner's own folder, by name, and the spec it ran for: a moved spec
            # finds the folder again from here, and a copy, whose original is still
            # there, does not take it.
            lines.insert(2, f"**Folder:** `{Path(run.work_dir).name}`\n")
            ran_for = os.path.abspath(run.spec_path)  # no file system call: this runs on the loop
            try:
                ran_for.encode("utf-8")
                one_line = ran_for.splitlines() == [ran_for]
            except UnicodeEncodeError:  # a folder name that is not UTF-8: no text names it
                one_line = False
            if one_line:
                lines.insert(3, f"**Ran for:** `{ran_for}`\n")
            else:  # a name that is not UTF-8, or that holds a line break, is written escaped
                escaped = ran_for.encode("unicode_escape").decode("ascii")
                lines.insert(3, f"**Ran for:** `{escaped}` {_NOT_A_PATH}\n")
        for task in run.tasks:
            icon = TASK_STATUS_ICONS[task.status]
            line = f"- {icon} **Task {task.index}:** {task.title}"
            if task.attempts > 1:
                line += f" (attempts: {task.attempts})"
            if task.error:
                line += f"\n  - Error: {_quoted(task.error[:200])}"
            lines.append(line)

        if run.error:
            lines.append(f"\n## Error\n    {_quoted(run.error)}\n")

        _rewrite_in_place(progress_path, "\n".join(lines))
    except Exception:
        logger.debug("Failed to save progress", exc_info=True)


def _rewrite_in_place(path: Path, text: str) -> None:
    """Rewrite *path* in place, claiming the room it grows into first.

    In place, the file keeps its owner, group, mode and ACL, which a replacement
    renamed over it would take from the directory instead. The extra room is
    claimed with blank lines a reader skips, so on a local filesystem that
    overwrites in place a full disk fails before any byte of the previous
    checkpoint changes.

    Only a regular file is written. The spec folder is one an agent session may
    write, so the name can hold a link, whose target this would overwrite, or a
    FIFO. The open refuses a link at the name, on Windows too, and it is
    read-write, so a FIFO opens without waiting for a reader and the check on
    the descriptor refuses it. A link, a FIFO or a directory at the name is
    logged as a warning and left as it is.
    """
    # The newline translation ``Path.write_text`` applies, so the bytes match it.
    data = text.replace("\n", os.linesep).encode("utf-8")
    refused = "Progress not saved: %r is not a regular file"
    try:
        fd = platform_compat.open_create_no_reparse(path, 0o666)
    except OSError as exc:
        # ELOOP is the open's refusal of a link. A directory fails with the
        # platform's own error, so it is told apart by looking at the name.
        if exc.errno != errno.ELOOP and not path.is_dir():
            raise
        logger.warning(refused, str(path))
        return
    try:
        # Checked on the descriptor itself: Windows can open a directory at the
        # name, and ``open`` raises on one before any check inside it could run.
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            logger.warning(refused, str(path))
            return
        with open(fd, "wb", closefd=False) as fh:
            fh.write(b"\n" * (len(data) - fh.seek(0, os.SEEK_END)))
            fh.flush()
            fh.seek(0)
            fh.write(data)
            fh.truncate()
    finally:
        os.close(fd)


# ── Checkpoint Resume ──


def load_checkpoint_steps(
    spec_path: Path, spec_content: str | None = None
) -> set[tuple[str, str]] | None:
    """Read TASK_PROGRESS.md and return each completed task as ``(number, title)``.

    The number is the digits the line carries, as written, and the title is
    lowercase. A resume matches a step on both, because two steps of one plan can
    share a title and only one of them may have passed.

    Returns None if no checkpoint exists or it cannot be parsed. The progress file
    is shared by every spec in one directory, and :func:`save_progress` records which
    spec wrote it on its ``**Spec:**`` line, so a file written for a DIFFERENT spec is
    no checkpoint for this one and also returns None. So is one whose ``**Ran for:**``
    line names another spec file that is still on disk: it came with a copied project,
    and its passed steps ran in the original's folder. A file with no ``**Spec:**``
    line is read as before.

    A checkpoint carries on work that is not finished, so a file whose run is
    ``completed`` returns None too. So does one written for another text of the spec
    than *spec_content*, when that is given; a file that names no text is taken as
    written for this one.
    """
    progress = spec_path.parent / PROGRESS_FILE
    if not progress.exists():
        return None
    try:
        content = progress.read_text(encoding="utf-8")
    except OSError:
        return None

    if _ran_for_another_spec(content, spec_path) or (
        _ran_for(content) is None and re.search(r"^\*\*Folder:\*\* ", _header(content), re.M)
    ):  # a Folder line with no readable Ran for: its folder is not found, so its steps go too
        return None
    completed: set[tuple[str, str]] = set()
    in_header = True  # the run's own lines; below them a failed step's output can stand
    for line in content.splitlines():
        in_header = in_header and line.strip() != "## Tasks"
        spec_match = re.match(r"^\*\*Spec:\*\* `(.+)`\s*$", line)
        if spec_match and in_header:
            if spec_match.group(1) != spec_path.name:
                return None
            continue
        if in_header and re.fullmatch(r"\*\*Status:\*\* completed\s*", line):
            return None
        text_match = re.fullmatch(r"\*\*Text:\*\* `(.+)`\s*", line)
        if text_match and in_header:
            if spec_content is not None and text_match.group(1) != _spec_mark(spec_content):
                return None
            continue
        match = re.match(
            rf"^- {_PASSED_LEAD} \*\*Task (\d+):\*\* (.+?)(?:\s*\(attempts:.*\))?$", line
        )
        if not match:
            # Backward compat: also match old "Step N:" format
            match = re.match(
                rf"^- {_PASSED_LEAD} \*\*Step (\d+):\*\* (.+?)(?:\s*\(attempts:.*\))?$",
                line,
            )
        if match:
            completed.add((match.group(1), match.group(2).lower().strip()))
    return completed if completed else None


# Only on Windows can a stat through a link open a connection to a share.
_LINKS_MAY_REACH_A_SHARE = os.name == "nt"

# Marks a ``**Ran for:**`` path written in escaped form, which names no file.
_NOT_A_PATH = "(escaped, not one line of UTF-8)"


def _header(content: str) -> str:
    """A checkpoint's header: the text above its first ``##`` line."""
    return content.split("\n## ", 1)[0]


def _ran_for(content: str) -> str | None:
    """The ``**Ran for:**`` path in a checkpoint's header, above its first ``##`` line.

    An escaped path, marked with :data:`_NOT_A_PATH`, gives ``""``: the spec it names
    cannot be found by that text, so it reads as gone, as a moved spec's does.
    """
    for line in content.splitlines():
        if line.startswith("## "):
            break
        match = re.fullmatch(rf"\*\*Ran for:\*\* `(.+)`( {re.escape(_NOT_A_PATH)})?\s*", line)
        if match:
            return "" if match.group(2) else match.group(1)
    return None


def _ran_for_another_spec(content: str, spec_path: Path) -> bool:
    """True if the header names a spec file still on disk that is not *spec_path*.

    False with no probe for *spec_path* itself as run, wherever it is. Otherwise True for a
    path that is not a local absolute one (a share in any spelling ``is_unc_shape`` knows,
    with ``/`` read as Windows reads it, or a relative path): it is never probed, since a
    stat of a share is a network logon on Windows, so nothing shows it is this spec, and
    the run starts fresh. On Windows a linked ancestor is read through the shared screen
    and the path probed at its vetted local target; a link the screen refuses, or a linked
    leaf, gives True as well.
    """
    ran_for = _ran_for(content)
    if not ran_for:
        return False
    if os.path.normcase(ran_for) == os.path.normcase(os.path.abspath(spec_path)):
        return False
    if not os.path.isabs(ran_for) or is_unc_shape(ran_for.replace("/", "\\")):
        return True
    probe = ran_for
    if _LINKS_MAY_REACH_A_SHARE:
        screened = screen_windows_linked_ancestors(ran_for)
        if screened is None or platform_compat.is_link_or_junction(screened):
            return True
        probe = str(screened)
    if not os.path.lexists(probe):
        return False
    try:
        return not os.path.samefile(probe, spec_path)
    except OSError:
        return True


def load_checkpoint_folder(spec_path: Path) -> str | None:
    """The name of the runner's folder *spec_path*'s checkpoint ran in, or None.

    :func:`save_progress` writes it on a ``**Folder:**`` line for a run in a folder the
    runner made, in the header above ``## Tasks``, with the spec's absolute path on a
    ``**Ran for:**`` line. A file written for a different spec (its ``**Spec:**`` line),
    a name that is not one plain path part, or a header with no ``**Ran for:**`` path,
    or one naming another spec file still on disk, gives None: that spec owns the
    folder, so this checkpoint was copied, not moved. A path that is gone (a move) or
    is *spec_path* itself (a moved spec run again) keeps the folder.
    """
    try:
        content = (spec_path.parent / PROGRESS_FILE).read_text(encoding="utf-8")
    except OSError:
        return None
    folder = None
    for line in content.splitlines():
        if line.startswith("## "):  # the header ends; error text below is not read
            break
        spec_match = re.fullmatch(r"\*\*Spec:\*\* `(.+)`\s*", line)
        if spec_match and spec_match.group(1) != spec_path.name:
            return None
        folder_match = re.fullmatch(r"\*\*Folder:\*\* `(.+)`\s*", line)
        if folder_match:
            folder = folder_match.group(1)
    if folder is None or folder in (".", "..") or Path(folder).name != folder or "\\" in folder:
        return None
    if _ran_for(content) is None or _ran_for_another_spec(content, spec_path):
        return None
    return folder


def checkpoint_names_spec(spec_path: Path) -> bool:
    """True if the progress file beside *spec_path* was written by a run of this spec that
    did not work in a folder the runner made.

    Its header's ``**Spec:**`` line names the spec, whatever the run's status or text, so a
    finished run, whose file :func:`load_checkpoint_steps` does not resume, still counts.
    A file with no ``**Spec:**`` line counts when it holds a passed step, as that reader
    has it. A file with a ``**Folder:**`` line does not: :func:`save_progress` writes one
    only for a run in the runner's own folder. Nor does a file copied with another project
    (its ``**Ran for:**`` line names another spec file still on disk).
    """
    progress = spec_path.parent / PROGRESS_FILE
    if not progress.exists():
        return False
    try:
        content = progress.read_text(encoding="utf-8")
    except OSError:
        return False
    header = _header(content)
    if re.search(r"^\*\*Folder:\*\* ", header, re.M) or _ran_for_another_spec(content, spec_path):
        return False
    for line in header.splitlines():
        spec_match = re.fullmatch(r"\*\*Spec:\*\* `(.+)`\s*", line)
        if spec_match:
            return spec_match.group(1) == spec_path.name
    return load_checkpoint_steps(spec_path) is not None


def load_checkpoint(spec_path: Path) -> set[str] | None:
    """The completed task titles (lowercase) of :func:`load_checkpoint_steps`, or None."""
    steps = load_checkpoint_steps(spec_path)
    return {title for _, title in steps} if steps else None


def build_resume_context(completed: list[Task]) -> str:
    """Build LLM context summarizing previously completed work."""
    lines = ["## Previously Completed (from checkpoint)"]
    for task in completed:
        lines.append(f"- Done: {task.title}")
    lines.append("")
    lines.append(
        "These tasks were completed in a previous run. "
        "Their changes are already on disk. Continue from the next task."
    )
    return "\n".join(lines)


# ── Status Summary ──


def build_status(
    runs: dict[str, Project],
    tasks: dict,
    agent: str = "",
) -> dict:
    """Return current run status as a dict."""
    runs_data = []
    for run in runs.values():
        runs_data.append(
            {
                "task_id": run.task_id,
                "name": redact_exfiltration_urls(run.name)[0],
                "running": run.task_id in tasks and not tasks[run.task_id].done(),
                "status": run.status,
                "spec": run.spec_path,
                "spec_name": Path(run.spec_path).stem if run.spec_path else run.task_id,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "tasks": len(run.tasks),
                "current_task": run.current_task,
                "completed": sum(1 for t in run.tasks if t.status == TaskStatus.PASSED),
                "failed": sum(1 for t in run.tasks if t.status == TaskStatus.FAILED),
                "skipped": sum(1 for t in run.tasks if t.status == TaskStatus.SKIPPED),
                "error": run.error,
                "tokens_used": run.tokens_used,
                "replan_count": run.replan_count,
                "auto_approve": getattr(run, "auto_approve", False),
                "auto_approve_remaining_secs": (
                    safety_override().scope_remaining_secs(
                        f"{SESSION_PREFIX}:{run.task_id}:autoapprove"
                    )
                    if getattr(run, "auto_approve", False)
                    else 0
                ),
                "original_input": run.original_input[:2000],
                "source": run.source,
                "agent": run.agent,
                "task_details": [
                    {
                        "index": t.index,
                        "title": t.title,
                        "description": t.description if t.description != t.title else "",
                        "status": t.status.value,
                        "verification": t.verification,
                        "error": t.error or "",
                        "result": (t.result or "")[:2000],
                        "attempts": t.attempts,
                        "depends_on": t.depends_on,
                        "requires_approval": t.requires_approval,
                        "force_approval": t.force_approval,
                        "created_at": t.created_at or None,
                        "started_at": t.started_at or None,
                        "finished_at": t.finished_at or None,
                    }
                    for t in run.tasks
                ],
                "work_dir": run.work_dir,
                "branch_name": run.branch_name,
                "spec_content": run.spec_content[:4000] if run.spec_content else "",
                "lessons_learned": run.lessons_learned,
                "commits": len(run.commit_hashes),
                "groups": (
                    [
                        [t.index for t in group]
                        for group in group_parallel_tasks(
                            run.tasks,
                            {
                                t.index
                                for t in run.tasks
                                if t.status in (TaskStatus.PASSED, TaskStatus.SKIPPED)
                            },
                        )
                    ]
                    if run.tasks
                    else []
                ),
            }
        )
    return {
        "running": any(not t.done() for t in tasks.values()),
        "agent": agent,
        "runs": runs_data,
    }


# ── Completion Summary Formatting ──


def format_completion_summary(run: Project) -> str:
    """Format the completion notification body."""
    passed = sum(1 for t in run.tasks if t.status == TaskStatus.PASSED)
    failed = sum(1 for t in run.tasks if t.status == TaskStatus.FAILED)
    elapsed = int(time.time() - run.started_at)
    mins, secs = divmod(elapsed, 60)
    hours, mins = divmod(mins, 60)
    time_str = f"{hours}h {mins}m" if hours else f"{mins}m {secs}s"

    lines = [
        f"**{passed}/{len(run.tasks)}** tasks passed" + (f" · {failed} failed" if failed else ""),
        f"Elapsed: {time_str}",
    ]
    # Execution passing is not verification: only an exit-0 test run counts.
    verdicts = Counter((t.verification or "not run").replace("_", " ") for t in run.tasks)
    verified = verdicts.pop(VerificationStatus.PASSED, 0)
    others = "".join(f" · {n} {v}" for v, n in sorted(verdicts.items()))
    lines.append(f"{verified}/{len(run.tasks)} verified{others}")
    if run.tokens_used:
        lines.append(f"~{run.tokens_used // 1000}K tokens")
    if run.replan_count:
        lines.append(f"{run.replan_count} replan(s)")
    # A git run works in its own worktree, which the run removes as it ends
    # (git_coord.finalize, after this notice); its work stays on the branch in the
    # repository the worktree came from, so that is the folder to name. A worktree
    # that holds what the branch lacks (a passed step's failed commit, or a nested
    # repository the branch holds only as a pointer or not at all) is kept instead
    # (git_coord.keeps_worktree, which finalize asks too).
    own_worktree = bool(run.worktree_path and run.branch_name and run.repo_root)
    if git_coord.keeps_worktree(run):
        lines.append(f"Folder: `{run.worktree_path}`")
        lines.append(
            "Worktree kept: it holds a step's uncommitted work or a nested git repository,"
            " which the branch does not"
        )
        lines.append(f"Branch: `{run.branch_name}` (checked out in that folder)")
    else:
        lines.append(f"Folder: `{run.repo_root if own_worktree else run.work_dir}`")
        if run.branch_name:
            lines.append(f"Branch: `{run.branch_name}`")
    task_list = "\n".join(
        f"  {TASK_STATUS_ICONS.get(t.status, 'Failed')} {t.title}" for t in run.tasks
    )
    if task_list:
        lines.append(f"\n**Tasks:**\n{task_list}")
    return "\n".join(lines)
