"""The Runtime Fabric's half of the launch tail (``acp.launch``): the background
CPU weight of an engine no person waits on, the arriving backend the scope and the
xdist cap judge, and the child spawn record a copy started outside the engine reads.

Fabric-only: imported only from the switch-on branches of ``acp.launch`` and
``acp.runtime_spawn_launch``. With the runtime fabric off main's launch tail runs.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from kiro_crew import cpu_lane
from kiro_crew.acp import child_spawn_record
from kiro_crew.limits_off import arriving
from kiro_crew.start_priority import StartPriority


def no_person_waits(host: Any) -> bool:
    """Whether the engine *host* launches serves no person: a runtime built for
    background work, or a start that is not a person's (``PRIORITY``, ``PERSON_PLACEMENT``)."""
    if getattr(host, "_background_qos", False) is True:
        return True
    return (
        cpu_lane.PRIORITY.get() is not StartPriority.FOREGROUND
        and not cpu_lane.PERSON_PLACEMENT.get()
    )


def _background_scope(scope: Callable[[list[str]], list[str]]) -> Callable[[list[str]], list[str]]:
    from kiro_crew.sandbox import background_scope_argv

    return lambda argv: background_scope_argv(scope(argv))


async def scope_argv(
    host: Any, backend: str, scope: Callable[[list[str]], list[str]], argv: list[str]
) -> tuple[list[str], bool]:
    """*argv* in its cgroup scope, and whether no person waits on the engine. An engine
    no person waits on takes the lower CPU weight: the same class its placement used
    (``runtime_ownership._person_start``). The scope's memory ceiling judges this
    engine's own *backend*."""
    background = no_person_waits(host)
    if background:
        scope = _background_scope(scope)
    with arriving(backend):
        return await host._to_thread_guarding_sandbox(scope, argv), background


async def inject_xdist_auto_cap(
    host: Any, backend: str, inject: Callable[[Any], None], env: Any
) -> None:
    """The xdist cap, judged for this engine's own *backend*."""
    with arriving(backend):
        await host._to_thread_guarding_sandbox(inject, env)


def record_child_spawn(
    host: Any,
    *,
    wrap_kwargs: dict[str, Any],
    background: bool,
    session_host_profile: str,
    env: dict[str, str],
    argv: list[str],
    agent_env: Mapping[str, str],
) -> None:
    """What a child of this engine inherits, for a copy started outside it
    (``child_spawn_record``). Copies, so a later edit of the spawn's own maps cannot
    reach the record."""
    from kiro_crew.acp.launch import RLIMIT_PROFILE_SESSION_HOST, process_directory
    from kiro_crew.sandbox_slice import scope_slice_of

    setattr(
        host,
        child_spawn_record.HOST_ATTR,
        child_spawn_record.ChildSpawnRecord(
            wrap_kwargs=dict(wrap_kwargs),
            background_scope=background,
            scoped=session_host_profile == RLIMIT_PROFILE_SESSION_HOST,
            rlimit_profile=session_host_profile,
            env=dict(env),
            cwd=process_directory(host)[0],
            wrapped_by_crew=bool(host._sandbox_wrapped_by_crew),
            scope_slice=scope_slice_of(argv),
            agent_env=dict(agent_env),
        ),
    )
