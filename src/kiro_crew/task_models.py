"""Data models and constants for the task runner."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.execution_context import ExecutionContext

# ── Constants ──

MAX_RETRIES = 3
MAX_RECOVERIES = 2  # process crash recovery budget per task
MAX_REPLAN = 2  # plan revision attempts after task exhausts retries
MAX_TOTAL_TASKS = 50  # hard cap on total tasks (including replans)
SESSION_PREFIX = "taskrunner"
TEST_TIMEOUT = 90 * 60
PROGRESS_FILE = "TASK_PROGRESS.md"
STALL_TIMEOUT = 60 * 60  # no task progress → notify
STALL_CANCEL_TIMEOUT = 2 * 60 * 60  # watchdog resets stuck session
#: Task.resume_hint's text: a step whose prompt may already have run resumes
#: from current state instead of restating its work.
RESUME_HINT = (
    "The previous attempt's instruction may already have started executing "
    "before the process died. Do NOT restart from scratch: first inspect the "
    "current repository and session state to see what already happened, then "
    "complete only the part of this task that is not yet done."
)
DEFAULT_TOKEN_BUDGET = 0  # 0 = unlimited


class TaskStatus(enum.Enum):
    """Lifecycle status for a task."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    REVIEWING = "reviewing"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class VerificationStatus(enum.StrEnum):
    """A step's test verdict, apart from execution. Only PASSED is verified."""

    PASSED = "passed"  # the configured test command ran and exited 0
    FAILED = "failed"
    SKIPPED = "skipped"  # tests turned off, or the command could not start
    NOT_CONFIGURED = "not_configured"  # taskrunner.test_command is empty


@dataclass
class Task:
    """A single task decomposed from the spec."""

    index: int
    title: str
    description: str
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    error: str = ""
    result: str = ""
    verification: str = ""  # a VerificationStatus value; "" until a verdict exists
    # A "resume, do not restart" instruction rendered on every attempt
    # regardless of attempt count. Set when a process death may have left the
    # step's prompt run (an ambiguous-delivery death, or one after output or a
    # tool call) and when a mid-stream compaction after output may restate the
    # step on a fresh session, and for the re-run of a step a review rejected
    # (it says whether the step's changes were taken back). Cleared ONLY when the
    # step passes: it survives a question to the person, a failed test, give-ups,
    # restarts and a replan, because a step whose work may have run must never be
    # replayed verbatim, and keeping the hint costs one inspection.
    resume_hint: str = ""
    # Set when a revised plan replaced this step (the step that failed, and the
    # original steps that never started). A resume never sets it back to pending,
    # so it does not run beside the revised plan.
    superseded: bool = False
    requires_approval: bool = False
    force_approval: bool = False  # blocks even in YOLO mode
    # A file, relative to the step's work directory, where the step reports its
    # own outcome; a "failed" status there fails the step (task_status_file).
    status_file: str = ""
    depends_on: list[int] = field(default_factory=list)
    priority: str = "medium"
    story_points: int = 0
    task_type: str = "original"  # 'original' | 'fix'
    created_at: float = 0.0
    started_at: float = 0.0
    finished_at: float = 0.0
    # The ``task_id`` of the run this task belongs to, set by the executor
    # before it asks ``on_approval(task)``: up to three runs execute at once
    # and their task indexes overlap, so a gate names its run from here.
    run_task_id: str = ""
    # Set when the step's commit failed while the worktree held changes, and
    # cleared by the run's next commit (git_coord.commit_step). A passed step
    # that carries it keeps the run's worktree (git_coord.keeps_worktree).
    uncommitted_work: bool = False
    # The commit this step's latest attempt made (git_coord.commit_step), "" when it
    # made none. In memory only: the review and revert that read it follow the commit.
    commit_sha: str = ""
    # The run branch's HEAD when this step began (git_coord.mark_step_start), "" when
    # unknown. In memory only: what the step changed is measured from it.
    start_sha: str = ""
    # The files at that point, uncommitted ones included (git_coord.snapshot). In memory only.
    start_tree: str = ""
    # Set when the step's commit failed while the worktree held changes, and cleared by
    # the run's next commit that succeeds or finds nothing to commit. Unlike
    # ``uncommitted_work``, a nested repository the branch holds only as a pointer
    # never sets it: that repository's files reach no commit of the run.
    commit_failed: bool = False
    # That commit also took files of an earlier step that no commit had taken yet (a passed
    # step's ``commit_failed``, or ``Project.keep_worktree``), so git_coord.revert_step
    # leaves it. In memory only.
    commit_carries_passed_work: bool = False

    if not TYPE_CHECKING:

        def __setattr__(self, name: str, value: Any) -> None:
            # The one rule for every reset path: a step set back to pending, or
            # started for an attempt, has no verdict until its tests finish.
            super().__setattr__(name, value)
            if name == "status" and value in (TaskStatus.PENDING, TaskStatus.IN_PROGRESS):
                super().__setattr__("verification", "")


@dataclass
class WorkingMemory:
    """Structured state that survives context compaction."""

    files_changed: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    def summary(self) -> str:
        """Render as LLM-readable text."""
        parts: list[str] = ["## Working Memory"]
        if self.files_changed:
            parts.append("### Files Changed")
            for f in self.files_changed[-20:]:
                parts.append(f"- {f}")
        if self.decisions:
            parts.append("### Key Decisions")
            for d in self.decisions[-10:]:
                parts.append(f"- {d}")
        if self.blockers:
            parts.append("### Blockers")
            for b in self.blockers[-5:]:
                parts.append(f"- {b}")
        return "\n".join(parts) if len(parts) > 1 else ""

    def update_from_result(self, result: str) -> None:
        """Extract file paths and decisions from task result text."""
        for line in result.splitlines():
            stripped = line.strip()
            if any(
                stripped.startswith(p)
                for p in ("Created ", "Modified ", "Updated ", "Deleted ", "Wrote ")
            ):
                self.files_changed.append(stripped[:200])


@dataclass
class Project:
    """Tracks the full task execution."""

    spec_path: str
    spec_content: str
    tasks: list[Task] = field(default_factory=list)
    execution_context: ExecutionContext | None = None
    started_at: float = 0.0
    finished_at: float = 0.0
    status: str = "pending"  # pending, planned, running, completed, failed, cancelled
    original_input: str = ""  # raw user text that produced this plan
    source: str = ""  # "text", "spec", "file", or "chat"
    current_task: int = 0
    error: str = ""
    tokens_used: int = 0
    replan_count: int = 0
    memory: WorkingMemory = field(default_factory=WorkingMemory)
    task_id: str = ""
    name: str = ""  # human-readable name (optional, display label)
    # The agent every session of this run opens with ("" = the default agent).
    # Kept per run and persisted: one runner serves every run of the gateway.
    agent: str = ""
    # Whether each step gets the memory group (preferences, facts, history,
    # episodes, memory index). On unless the starter withheld it; lessons and
    # project context reach every step either way. ``memory_default`` marks a run
    # the model's task_run started without naming include_memory: its steps follow
    # agent.subagent_memory. Both persisted with the run.
    include_memory: bool = True
    memory_default: bool = False
    # The folder of the chat that started this run, captured once at the start and
    # persisted: the run's folder-scoped hooks follow it, whatever later happens to
    # that chat. None when the start had no folder (a cron job, a projectless chat).
    origin_project: str | None = None
    work_dir: str = ""
    last_task_time: float = 0.0
    branch_name: str = ""
    base_branch: str = ""
    commit_hashes: list[str] = field(default_factory=list)
    worktree_path: str = ""
    repo_root: str = ""  # original repo root (for worktree cleanup)
    # The folder a run started in when ``git_coord.init_workspace`` moved it into a
    # worktree (``work_dir`` then names the worktree), saved so a later start of its
    # spec finds that folder again. "" otherwise, and on a run saved without it.
    start_dir: str = ""
    # The worktree was found off the run's branch, or git could not tell, and the user was
    # told that the work is in it: git_coord.finalize keeps it. Cleared by the next commit
    # there (git_coord.commit_step) and by a new worktree. Persisted: a retry ends with
    # finalize, also after a restart.
    keep_worktree: bool = False
    # The Windows path-length check stopped the run before it wrote TASK_PROGRESS.md, which
    # still holds an earlier run's record: nothing that ends this run writes it. Persisted.
    progress_kept: bool = False
    git_enabled: bool = (
        True  # False when the workspace is not a git repo (run in place, no git ops)
    )
    # True when the runner made ``work_dir`` itself (no workspace was set): a repository
    # found there is one a step made, not the user's (``git_coord.init_workspace``).
    owns_task_dir: bool = False
    lessons_learned: list[str] = field(default_factory=list)
    mode: str = "quick"  # "quick" (text only) | "spec" (has spec file/content)
    source_spec: str = ""  # original input text or spec content
    skip_planning: bool = False  # true = plan + execute immediately
    auto_approve: bool = (
        False  # per-run trust intent (UI flag); the live, expiring, audited grant is held in SafetyOverride (scope taskrunner:{task_id}:autoapprove)
    )
    # Started from a turn whose sender the channel denies the owner's grants: the
    # run's tool calls and the spawns its steps make get none of them
    # (``messaging.owner_grants``). Persisted with the run.
    owner_grants_withheld: bool = False
    workflow_run_id: str = ""  # shared workflow-history run driven by TaskRunner
    workflow_id: str = ""  # saved definition provenance, when invoked by name
    workflow_slug: str = ""
    workflow_revision: int = 0
    derived_from_workflow_id: str = ""  # saved ancestor after the plan is adapted
    derived_from_revision: int = 0


# ``NotifyCallback`` moved to ``task_reporter``, which owns the notification
# contract and now carries a union of the session-aware and legacy shapes. Two
# aliases of that name with different shapes is how a caller ends up annotated
# against the one the reporter does not accept.
