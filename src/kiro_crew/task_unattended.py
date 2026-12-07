"""What a Task Runner step's unattended run refuses, and what a refusal does to the step.

A run with no approval handler attached (``kirocrew run TASK.md``, a cron or MCP
start) answers a tool call that no grant, hook auto-approve or run trust covers by
refusing it on the ``headless`` rung of the step's permission ladder
(``task_executor._step_permission_policy``). The model is told, and its turn then
ends normally, so the turn's own end says nothing about whether the step's work ran.
A step with any such refusal, in any of its attempts, fails, and so does its run.
"""

from __future__ import annotations

from kiro_crew.task_models import Project, Task, TaskStatus

#: The permission rung that refuses a call no grant, hook or handler authorized.
HEADLESS_RUNG = "headless"

#: What the model is told when an unattended task run refuses a tool call it has
#: no positive authorization for. Says what the surface permits (the
#: surface-policy notice tells the model to read exactly that) and nothing
#: about the call itself, which was never judged.
HEADLESS_DENY_REASON = (
    "this task run is unattended: no approval handler is attached and no hook "
    "auto-approve trusts this tool, so only tools listed in hooks.auto_approve_tools "
    "can run here"
)


def fail_on_unattended_refusals(run: Project, task: Task, refused: int) -> bool:
    """Fail *task* and its run when it had *refused* calls; whether it did.

    Not retried and not re-planned around (the run is ``failed``, and
    ``_try_replan`` plans nothing for a failed run): the run's authorization is
    fixed, so another turn would be refused the same way.
    """
    if refused <= 0:
        return False
    calls = "1 tool call was" if refused == 1 else f"{refused} tool calls were"
    task.error = f"{calls} refused because {HEADLESS_DENY_REASON}"
    task.status = TaskStatus.FAILED
    if run.status == "running":
        run.status = "failed"
        run.error = f"Task {task.index} failed: {task.error}"
    return True
