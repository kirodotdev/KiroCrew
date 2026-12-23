"""The Runtime Fabric's half of the launch tail (``acp.launch``): the background
CPU weight of an engine no person waits on, the arriving backend the scope and the
xdist cap judge, and the child spawn record a copy started outside the engine reads.

Fabric-only: imported only from the switch-on branches of ``acp.launch`` and
``acp.runtime_spawn_launch``. With the runtime fabric off main's launch tail runs.
"""

from __future__ import annotations

import functools
from typing import Any, Callable, Mapping

from kiro_crew import cpu_lane
from kiro_crew.acp import child_spawn_record
from kiro_crew.limits_off import arriving
from kiro_crew.session_scratch_fabric import SCRATCH_ENV, open_folder
from kiro_crew.start_priority import StartPriority


def no_person_waits(host: Any) -> bool:
    """Whether the engine *host* launches serves no person: a runtime built for
    background work, or a start that is not a person's (``PRIORITY``, ``PERSON_PLACEMENT``:
    a person's own chat sets the second whatever turn starts it)."""
    if getattr(host, "_background_qos", False) is True:
        return True
    return (
        cpu_lane.PRIORITY.get() is not StartPriority.FOREGROUND
        and not cpu_lane.PERSON_PLACEMENT.get()
    )


#: How much likelier the kernel's OOM killer takes an engine no person waits on, and what it
#: starts, than a person's: ``oom_score_adj`` points, thousandths of the memory being
#: shared out. At 300 it goes before a person's engine up to 30% of that memory larger, and
#: a command that has eaten more than that still goes before it.
BACKGROUND_OOM_POINTS = 300

#: Raises this process's own ``oom_score_adj``, then becomes the command. Relative, since a
#: user service's children start above 0; silent where it cannot.
_OOM_FIRST = (
    "{ read -r n < /proc/self/oom_score_adj && n=$((n + $1)) && [ $n -le 1000 ] || n=1000;"
    ' echo $n > /proc/self/oom_score_adj; } 2>/dev/null; shift; exec "$@"'
)


def ends_first(argv: list[str]) -> list[str]:
    """*argv* (a ``cgroup_scope_argv`` result) with its command first in line for the OOM
    killer, by :data:`BACKGROUND_OOM_POINTS`. As it is with no scope: such an engine starts
    at the top score already, a person's too (``RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST``)."""
    if "--" not in argv or "--scope" not in argv[: argv.index("--")]:
        return argv
    at = argv.index("--") + 1
    prefix = ["/bin/sh", "-c", _OOM_FIRST, "sh", str(BACKGROUND_OOM_POINTS)]
    return [*argv[:at], *prefix, *argv[at:]]


def _background_scope(scope: Callable[[list[str]], list[str]]) -> Callable[[list[str]], list[str]]:
    from kiro_crew.sandbox import background_scope_argv

    return lambda argv: ends_first(background_scope_argv(scope(argv)))


async def scope_argv(
    host: Any, backend: str, scope: Callable[[list[str]], list[str]], argv: list[str]
) -> tuple[list[str], bool]:
    """*argv* in its cgroup scope, and whether no person waits on the engine. An engine
    no person waits on takes the lower CPU weight and goes first when memory runs out
    (:func:`ends_first`): the same class its placement used
    (``runtime_ownership._person_start``). The scope's memory ceiling judges this
    engine's own *backend*, and its session's join refusal when it has one
    (``chat_share_fabric.carry_refusal``): an engine of one session keeps main's."""
    background = no_person_waits(host)
    if background:
        scope = _background_scope(scope)
    with arriving(backend, getattr(host, "_join_refusal", "")):
        return await host._to_thread_guarding_sandbox(scope, argv), background


async def session_scratch(host: Any, backend: str, env: Any) -> None:
    """Name the starting chat's own scratch folder, where it has one (``session_scratch_fabric``).

    A per-chat process reads it from here, and so does a command the Kiro engine's
    background-process tool starts, which takes no per-session value."""
    if getattr(host, "_remote_workspace", None) is not None:
        return
    key = getattr(host, "_founder_session_key", "") or getattr(host, "_session_key", "")
    window = host._shared_scratch or host._scratch_dir
    recorded = host._shared_scratch is not None
    folder = await host._to_thread_guarding_sandbox(
        functools.partial(open_folder, key or "", window, backend, recorded=recorded)
    )
    if folder is not None:
        env[SCRATCH_ENV] = str(folder)


async def inject_xdist_auto_cap(
    host: Any, backend: str, inject: Callable[[Any], None], env: Any
) -> None:
    """The xdist cap, judged for this engine's own *backend* and join refusal."""
    with arriving(backend, getattr(host, "_join_refusal", "")):
        await host._to_thread_guarding_sandbox(inject, env)


async def wrap_child(
    request: Any,
    tools: Any,
    host: Any,
    argv: list[str],
    *,
    forward_ssh_auth_sock: bool,
    forward_applied: list[bool],
    scratch_window: Any,
    session_readonly: Any,
    cwd_options: Mapping[str, Any],
    is_kiro_cli: bool,
) -> tuple[list[str], Any, dict[str, Any]]:
    """Main's sandbox wrap of *argv*, from one dict that the child spawn record keeps
    as it is: a copy of a server this engine would start is wrapped from these exact
    arguments. Returns the wrapped argv, its cleanup, and that dict."""
    wrap_kwargs: dict[str, Any] = dict(
        mode=request.sandbox_mode,
        strip_python_env=True,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        extra_hidden_dirs=request.extra_hidden_dirs,
        extra_private_dirs=scratch_window,
        extra_readonly_windows=session_readonly,
        extra_expose_files=request.extra_expose_files,
        **cwd_options,
        project_folder=str(getattr(host, "_spawn_work_dir", "") or ""),
        is_kiro_cli=is_kiro_cli,
    )
    wrapped, cleanup = await request.wrap_child(
        tools.wrap_argv_async,
        argv,
        **wrap_kwargs,
        forward_ssh_auth_sock_out=forward_applied,
        _prepare=tools.wrap_argv,
    )
    return wrapped, cleanup, wrap_kwargs


async def agent_env(host: Any, request: Any, tools: Any) -> Mapping[str, str]:
    """``agent.env`` for this spawn: the driver's snapshot, else read off-loop (guarded:
    the sandbox launcher is live). Kept for the child spawn record."""
    if request.agent_env is not None:
        return request.agent_env
    return await host._to_thread_guarding_sandbox(tools.agent_env_overlay)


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
    from kiro_crew.acp.launch import RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST, process_directory
    from kiro_crew.sandbox_slice import scope_slice_of

    setattr(
        host,
        child_spawn_record.HOST_ATTR,
        child_spawn_record.ChildSpawnRecord(
            wrap_kwargs=dict(wrap_kwargs),
            background_scope=background,
            # Weighted or not, every profile but the unbounded one sits in a scope.
            scoped=session_host_profile != RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
            rlimit_profile=session_host_profile,
            env=dict(env),
            cwd=process_directory(host)[0],
            wrapped_by_crew=bool(host._sandbox_wrapped_by_crew),
            scope_slice=scope_slice_of(argv),
            agent_env=dict(agent_env),
        ),
    )
