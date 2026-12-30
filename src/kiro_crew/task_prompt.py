"""What a Task Runner step is told: its prompt, and the text its skills match.

``task_executor`` imports both, and its callers take them from there.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import git_coord
from kiro_crew.task_models import Project, Task, TaskStatus
from kiro_crew.task_planner import group_parallel_tasks


def task_trigger_text(task: Task) -> str:
    """The text a step's skill triggers match: its own title and description."""
    if task.description and task.description != task.title:
        return f"{task.title}\n\n{task.description}"
    return task.title


def checkout_note(run: Project) -> str:
    """What a path in the user's checkout means, for a step and for its reviewer.

    The plan is written before the run's worktree exists, so its paths name the checkout.
    The text is not rewritten: a file can have to hold the checkout's path, and only the
    reader can tell that from a path to work on. "" for a run without a worktree.
    """
    if not (run.branch_name and run.repo_root):
        return ""
    return (
        f"`{run.repo_root}` is the user's own checkout, and `{run.work_dir}` is this run's\n"
        "copy of it. The task was written before the copy existed. Where it names a path in\n"
        "the checkout, read, change and run the same path in the copy. Never change anything\n"
        "in the checkout, and never run a command or a test there: it lacks this run's work.\n"
        "Use a file there only when it is missing in the copy because git does not track it.\n"
        "Text that goes INTO a file is different. A service, a config or a script that has to\n"
        f"name the project's real folder says `{run.repo_root}`: the copy is deleted when the\n"
        "run ends.\n"
    )


async def build_task_prompt(run: Project, task: Task, attempt: int, work_dir: Path) -> str:
    """Build the prompt for executing a task."""
    parts: list[str] = []

    role = (
        "You are an autonomous execution agent in a multi-task pipeline.\n"
        "Execute the current task precisely. Do not describe what you will do — just do it.\n"
    )
    if run.branch_name:
        role += (
            f"Your changes are tracked on git branch `{run.branch_name}`.\n"
            "A fresh session of this run's agent will review your work against the actual diff.\n"
            "Check what already exists before creating files — prior tasks may have created them.\n"
        )
    if attempt > 1:
        role += f"This is retry attempt {attempt}. Fix the previous error, don't start over.\n"
    parts.append(role)

    if run.branch_name:
        try:
            git_ctx = await git_coord.get_state_summary(run)
            if git_ctx:
                parts.append(git_ctx + "\n")
        except Exception:
            # The prompt is built without git context when it cannot be read.
            pass

    memory_text = run.memory.summary()
    if memory_text:
        parts.append(memory_text + "\n")

    # Full execution plan with grouping
    completed_indices = {t.index for t in run.tasks if t.status == TaskStatus.PASSED}
    # A step a revised plan replaced (Task.superseded) never runs again, so it is
    # not listed as work to do.
    live_tasks = [t for t in run.tasks if not t.superseded]
    groups = group_parallel_tasks(live_tasks, completed_indices)
    parts.append("## Full Execution Plan (follow strictly)\n")
    parts.append(
        "Execute ONLY what the current task describes. Do not skip ahead or combine tasks.\n"
    )
    for gi, group in enumerate(groups, 1):
        # A git run runs the steps of a group one at a time (``_execute_tasks``).
        parallel = len(group) > 1 and not run.branch_name
        label = f"### Group {gi}" + (" (parallel)" if parallel else "")
        parts.append(label)
        for t in group:
            if t.status == TaskStatus.PASSED:
                icon = "[done]"
            elif t.index == task.index:
                icon = "[now]"
            else:
                icon = "[todo]"
            dep_str = (
                f" (depends on: {', '.join(str(d) for d in t.depends_on)})" if t.depends_on else ""
            )
            line = f"{icon} {t.index}. {t.title}{dep_str}"
            if t.index == task.index:
                line += " ← YOU ARE HERE"
            parts.append(line)
            if t.description and t.description != t.title:
                parts.append(f"   {t.description[:200]}")
        parts.append("")

    if run.original_input:
        parts.append("## Original Context\n")
        parts.append(run.original_input[:2000])
        parts.append("")
    elif run.spec_content:
        parts.append("## Original Spec\n")
        parts.append(run.spec_content[:2000])
        parts.append("")

    parts.append(f"## Current Task ({task.index}/{len(run.tasks)})\n")
    parts.append(f"**{task.title}**\n\n{task.description}\n")

    if attempt > 1 and task.error:
        parts.append(
            f"\n## Previous Attempt Failed (attempt {attempt - 1})\n"
            f"Error: {task.error}\n\nFix the error and try again.\n"
        )

    # Rendered regardless of attempt count: a process death keeps the attempt
    # number, so this cannot ride on the attempt > 1 guard above. Never cleared
    # here; see Task.resume_hint for the one rule.
    if task.resume_hint:
        parts.append(f"\n## Resume (do not restart)\n{task.resume_hint}\n")

    wd = run.work_dir or str(work_dir)
    if run.branch_name:
        parts.append(
            "\n## Instructions\n"
            f"**CRITICAL: All files MUST be created in `{wd}`.**\n"
            "Do NOT create files in ~/Downloads, ~/Desktop, or any other directory.\n"
            f"Use absolute paths starting with `{wd}/` for every file operation.\n"
            "Changes outside this directory will NOT be committed to git.\n"
            f"Stay on the git branch `{run.branch_name}` in this directory: do not check out "
            "another branch or commit there, or the run fails.\n"
            f"{checkout_note(run)}"
            "Execute this task. Make the required code changes or run commands.\n"
            "Be precise and complete.\n"
        )
    else:
        parts.append(
            "\n## Instructions\n"
            f"Working directory: `{wd}`\n"
            "Create all files in this directory.\n"
            "Execute this task. Make the required code changes or run commands.\n"
            "Be precise and complete.\n"
        )

    return "\n".join(parts)
