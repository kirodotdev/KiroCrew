"""Whether an ECS task can carry an SSM session, for the Fargate lane.

:func:`task_exec_readiness` is the Fargate sibling of
:func:`kiro_crew.cloud.ssm.instance_is_managed`: one ``ecs describe-tasks`` read
that says which prerequisite of an SSM port-forward into the task is missing.
Callers read it through :mod:`kiro_crew.cloud.ssm`.
"""

from __future__ import annotations

from dataclasses import dataclass

from kiro_crew.cloud import aws


@dataclass
class TaskExecReadiness:
    """Whether an ECS task can accept an SSM session, and why not when it cannot."""

    ready: bool
    reason: str = ""


#: Cap on how much AWS stderr is quoted into a readiness reason. The tail is
#: operator-facing diagnostics rather than anything parsed, and an unbounded one
#: pastes a page of CLI output into a single error line.
_MAX_AWS_ERROR_CHARS = 200


def task_exec_readiness(
    cluster: str, task_id: str, profile: str = "", region: str = ""
) -> TaskExecReadiness:
    """Whether *task_id* in *cluster* is ready for an SSM port-forward.

    The Fargate sibling of :func:`instance_is_managed`, and it exists for the same
    reason: without it the tunnel simply fails to open and the message says
    nothing about which prerequisite is missing. AWS exposes exactly the two
    observables that distinguish the causes, so this reads both.

    ``enableExecuteCommand`` false is TERMINAL for that task's life. ECS cannot
    turn the channel on for a running task, so the remedy is teardown and relaunch,
    and the message says exactly that instead of inviting a retry that would repeat
    forever. The distinction lives in the MESSAGE because that is the only place
    anything acts on it: this module's Fargate consumer surfaces a reason string,
    and a structured ``recoverable`` flag was removed rather than kept unread,
    because a field whose presence implies a caller branches on it asserts a
    guarantee no code delivers.

    The execute-command managed agent not ``RUNNING`` invites a retry instead,
    because it is usually still starting -- but it is also what a
    PrivateLink-only VPC looks like, where the subnets can reach the container
    registry (so the task pulls its image and reaches RUNNING) and cannot reach
    ``ssmmessages`` (so the agent never comes up). The message names that
    possibility, because it is otherwise invisible: nothing else in a healthy
    task's state points at it.
    """
    rc, out, err = aws.run_aws(
        [
            "ecs",
            "describe-tasks",
            "--cluster",
            cluster,
            "--tasks",
            task_id,
            "--query",
            "tasks[0].[enableExecuteCommand,containers[0].managedAgents[?name=="
            "`ExecuteCommandAgent`].lastStatus|[0]]",
            "--output",
            "text",
        ],
        profile,
        region,
    )
    if rc != 0:
        # !r-quoted and capped, unlike instance_is_managed, which discards stderr
        # entirely. AWS names the full caller ARN on an AccessDenied, and the repr
        # turns an ESC or a newline in the tail into a literal rather than
        # something a terminal acts on.
        return TaskExecReadiness(
            ready=False,
            reason=(
                f"could not describe task {task_id} in cluster {cluster}: "
                f"{err.strip()[:_MAX_AWS_ERROR_CHARS]!r}"
            ),
        )
    fields = out.split()
    if len(fields) < 2:
        return TaskExecReadiness(
            ready=False,
            reason=(
                f"task {task_id} was not found in cluster {cluster}, or it has stopped. "
                f"Check `kirocrew cloud status`."
            ),
        )
    exec_enabled, agent_status = fields[0], fields[1]
    if exec_enabled.lower() != "true":
        return TaskExecReadiness(
            ready=False,
            reason=(
                f"task {task_id} was launched without the execute-command channel, so no "
                f"SSM session can reach it. ECS cannot enable it on a running task: tear "
                f"this crew down and launch it again."
            ),
        )
    if agent_status != "RUNNING":
        return TaskExecReadiness(
            ready=False,
            reason=(
                f"the execute-command agent in task {task_id} is {agent_status or 'absent'}, "
                f"not RUNNING. It may still be starting -- retry shortly. If it stays this "
                f"way, the task's subnets probably cannot reach the `ssmmessages` endpoint: "
                f"a VPC with registry endpoints but no `ssmmessages` endpoint (and no NAT "
                f"route) pulls the image and runs the task, but never brings this agent up."
            ),
        )
    return TaskExecReadiness(ready=True)
