"""Start a per-chat copy of a server exactly as the chat's own engine would start it.

A server gatewayd keeps one copy per chat (a hazard retreat on record, or a stub that
is not poolable) is carried on the loopback front instead of a stub, and gatewayd
starts the chat's copy at its first call. Today that copy would be the engine's child,
so it must see what the engine's child sees:

* the **sandbox**: wrapped by ``sandbox.wrap_argv`` with the engine's own keyword
  arguments, as the engine's spawn kept them (``acp.child_spawn_record``), never
  recomputed;
* the **resource limits**: a cgroup scope built by the same function the engine's
  spawn used, with the same CPU class, and the engine's rlimit profile;
* the **environment**: the engine's complete spawn environment plus the server's
  declared env, never gatewayd's own;
* the **folder**: the session's folder.

This module adds no seal, mask or refusal of its own. Where it cannot reproduce the
engine's spawn (the engine entered an app's launch directory, delegated to a
harness's own sandbox, or had a scope or a Kiro Crew wrap this daemon cannot make),
:func:`reproducible` answers False and the chat keeps its stub.

:class:`PerChatLaunch` arrives in the grant frame, which only the owning gateway can
send (``http_front.apply_grant``). Its environment holds values, so it is never
logged and never written to a file, and its size is bounded (:func:`parse_launch`).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The largest launch object a grant may carry, as JSON. A real engine environment
#: is a few KiB; this bounds a frame that is not one.
MAX_LAUNCH_BYTES = 256 * 1024
#: The most environment entries a launch may carry.
MAX_ENV_ENTRIES = 2048
#: The launch field with the digest of the engine's ``agent.env`` map, ``""`` for none.
AGENT_ENV_FIELD = "agent_env"

#: The wrap keyword arguments ``acp.launch.launch`` passes, and their kinds. A key
#: outside this table refuses the launch: nothing reaches ``wrap_argv`` unchecked.
_WRAP_KEYS: dict[str, str] = {
    "mode": "str",
    "strip_python_env": "bool",
    "forward_ssh_auth_sock": "bool",
    "extra_hidden_dirs": "paths",
    "extra_private_dirs": "paths",
    "extra_readonly_windows": "paths",
    "extra_expose_files": "paths",
    "project_folder": "str",
    "is_kiro_cli": "bool",
    "exec_cwd": "str",
}


@dataclass(frozen=True)
class PerChatLaunch:
    """The chat engine's spawn inputs, as the grant carried them."""

    wrap_kwargs: Mapping[str, Any]
    background_scope: bool
    scoped: bool
    wrapped_by_crew: bool
    rlimit_profile: str
    env: Mapping[str, str] = field(repr=False)
    #: The session's folder: the copy's working directory.
    work_dir: str
    #: The chat whose copy this is (``kas_mcp_session_scope.scope_owner``).
    scope_owner: str
    #: The slice the engine's scope sits in (``--slice=``); ``""`` without a scope.
    scope_slice: str = ""
    #: The ``KIROCREW_MCP_SESSION_SCOPE`` value the launcher would set for this chat
    #: (``kas_mcp_session_scope.session_scope``), computed by the gateway.
    session_scope: str = ""
    #: The digest of the engine's ``agent.env`` map (:func:`launch_wire`).
    agent_env_digest: str = ""

    def __repr__(self) -> str:
        return (
            f"PerChatLaunch(mode={self.wrap_kwargs.get('mode')!r}, scoped={self.scoped}, "
            f"env_keys={len(self.env)})"
        )


def launch_wire(record: Any, work_dir: str, scope_owner: str) -> dict[str, Any]:
    """The grant's launch object for a ``ChildSpawnRecord`` (gateway side).

    ``session_scope`` is the launcher's own value for this chat, through its own
    function, so the copy carries the name a launcher-started server carries.
    """
    from kiro_crew.agent_sdk.kas_mcp_sessions import session_scope
    from kiro_crew.mcp_gateway.hashing import hash_declared_env

    agent_env = getattr(record, "agent_env", None) or {}
    wrap = {
        k: (list(v) if isinstance(v, (tuple, list)) else v) for k, v in record.wrap_kwargs.items()
    }
    return {
        "wrap": wrap,
        "background": bool(record.background_scope),
        "scoped": bool(record.scoped),
        "wrapped": bool(record.wrapped_by_crew),
        "rlimit": str(record.rlimit_profile),
        "env": dict(record.env),
        "work_dir": str(work_dir),
        "scope_owner": str(scope_owner),
        "slice": str(getattr(record, "scope_slice", "") or ""),
        "session_scope": session_scope(scope_owner),
        # Secret values too: a list made under one credential answers no other chat.
        AGENT_ENV_FIELD: hash_declared_env(agent_env) if agent_env else "",
    }


def _kind_ok(kind: str, value: Any) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def parse_launch(raw: Any) -> Optional[PerChatLaunch]:
    """A :class:`PerChatLaunch` from a grant's ``launch`` object, or ``None`` when malformed."""
    if not isinstance(raw, dict):
        return None
    try:
        size = len(json.dumps(raw, separators=(",", ":")))
    except (TypeError, ValueError):
        return None
    if size > MAX_LAUNCH_BYTES:
        logger.warning(
            "per-chat launch refused: %d bytes, over the %d bound", size, MAX_LAUNCH_BYTES
        )
        return None
    wrap, env = raw.get("wrap"), raw.get("env")
    if not isinstance(wrap, dict) or not isinstance(env, dict) or len(env) > MAX_ENV_ENTRIES:
        return None
    for key, value in wrap.items():
        kind = _WRAP_KEYS.get(key)
        if kind is None or not _kind_ok(kind, value):
            return None
    if not isinstance(wrap.get("mode"), str):
        return None
    if not all(isinstance(k, str) and isinstance(v, str) and "\0" not in k for k, v in env.items()):
        return None
    flags = [raw.get(k) for k in ("background", "scoped", "wrapped")]
    texts = [raw.get(k) for k in ("rlimit", "work_dir", "scope_owner")]
    if not all(isinstance(f, bool) for f in flags) or not all(isinstance(t, str) for t in texts):
        return None
    if not raw["work_dir"] or not raw["scope_owner"]:
        return None
    extras = [raw.get(k, "") for k in ("slice", "session_scope", AGENT_ENV_FIELD)]
    if not all(isinstance(e, str) for e in extras):
        return None
    return PerChatLaunch(
        wrap_kwargs={k: (tuple(v) if isinstance(v, list) else v) for k, v in wrap.items()},
        background_scope=raw["background"],
        scoped=raw["scoped"],
        wrapped_by_crew=raw["wrapped"],
        rlimit_profile=raw["rlimit"],
        env=dict(env),
        work_dir=raw["work_dir"],
        scope_owner=raw["scope_owner"],
        scope_slice=extras[0],
        session_scope=extras[1],
        agent_env_digest=extras[2],
    )


def launch_digest(launch: PerChatLaunch) -> str:
    """A digest of everything a copy is started from, normalized; never logged or stored.

    Two launches that differ in any of these get different copies: the wrap
    arguments, the environment, the folder, the slice, the rlimit profile, the CPU
    class, and whether the engine was wrapped and scoped.
    """
    shape = {
        "wrap": {k: list(v) if isinstance(v, tuple) else v for k, v in launch.wrap_kwargs.items()},
        "env": dict(launch.env),
        "work_dir": launch.work_dir,
        "slice": launch.scope_slice,
        "rlimit": launch.rlimit_profile,
        "background": launch.background_scope,
        "wrapped": launch.wrapped_by_crew,
        "scoped": launch.scoped,
        "session_scope": launch.session_scope,
    }
    blob = json.dumps(shape, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()


def copy_key(
    scope_owner: str,
    server_name: str,
    launch_identity: str,
    launch: PerChatLaunch,
    agent: str = "",
) -> str:
    """What one chat's copy of one launch is keyed by: chat, server, program, launch, agent.

    A sub-agent of the chat's own agent on its chat's engine has the chat's scope
    owner and the same spawn record, so it joins the chat's copy; one whose launch
    differs in anything (a session folder of its own, an engine started again with
    other arguments), or that declares the server as another *agent* (whose declared
    env the copy is started with), gets its own, so a copy is only ever started
    from what it was made for.
    """
    blob = "\0".join((scope_owner, server_name, launch_identity, launch_digest(launch), agent))
    return hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()


def reproducible(launch: PerChatLaunch) -> bool:
    """Whether this daemon can start a copy exactly as the engine started its children.

    Blocking (the scope probe reads ``/proc`` and ``/sys``): call off the loop.
    """
    from kiro_crew import sandbox

    wrap = launch.wrap_kwargs
    if wrap.get("exec_cwd") or wrap.get("is_kiro_cli"):
        # An app's launch directory, or a harness's own sandbox: neither is a
        # wrap this daemon reproduces for a child.
        return False
    if launch.wrapped_by_crew and sandbox.detect_backend(str(wrap["mode"])) == "none":
        return False
    if launch.scoped:
        from kiro_crew.sandbox_slice import scope_parent_slice_name

        if not sandbox._probe_cgroup_scope()[0]:
            return False
        # The copy's scope must sit where the engine's sits. gatewayd knows the
        # instance slice, never a Shared Crew principal's, so such a chat keeps its
        # stub rather than being charged to a guessed slice.
        if not launch.scope_slice or scope_parent_slice_name() != launch.scope_slice:
            return False
    return True


def wrap_argv_for_copy(
    launch: PerChatLaunch,
    command: str,
    args: list[str],
    *,
    cgroup_scope_argv: Callable[[list[str]], list[str]],
) -> tuple[list[str], str | None]:
    """The copy's argv: the engine's wrap, then the engine's kind of scope.

    *cgroup_scope_argv* is ``sandbox.cgroup_scope_argv``, passed by the spawner
    (:func:`spawn_copy`) so the function that starts the copy is the one that
    names its scope. Returns the argv and the wrap's own cleanup path. Raises ``RuntimeError`` when
    the result is not what the engine had (no Kiro Crew wrap where it had one, no
    scope where it had one): the copy is then not started. Blocking: off the loop.
    """
    import contextlib

    from kiro_crew import sandbox
    from kiro_crew.platform.bootstrap import compose_policy_context_unbooted
    from kiro_crew.platform.context import scoped_context

    # gatewayd runs no boot, and the wrap reads the edition's sandbox floor, tier masks
    # and executable resolver from the platform context: compose the policy boot would
    # install and apply it to this wrap only, as the shared backend's wrap does
    # (``backend._sandboxed_backend_argv``). Composed for every wrap, so a ceiling
    # tightened since the last one binds this one; a refused compose raises, and the
    # copy does not start. ``None``: the process's own context answers, unscoped.
    policy = compose_policy_context_unbooted()
    scope = scoped_context(policy) if policy is not None else contextlib.nullcontext()
    with scope:
        argv, cleanup = sandbox.wrap_argv([command, *args], **dict(launch.wrap_kwargs))
    # Any step after the wrap that raises, a refusal below included, removes the
    # wrap's launcher or profile file: no child will exec it.
    try:
        if launch.wrapped_by_crew and not sandbox.wrapped_by_crew_sandbox(argv):
            raise RuntimeError("the chat's sandbox could not be applied to its copy")
        scoped = cgroup_scope_argv(argv)
        if launch.background_scope:
            scoped = sandbox.background_scope_argv(scoped)
        if launch.scoped and scoped == argv:
            raise RuntimeError("the chat's resource scope could not be applied to its copy")
        if launch.scoped:
            from kiro_crew.sandbox_slice import scope_slice_of

            if scope_slice_of(scoped) != launch.scope_slice:
                raise RuntimeError("the copy's scope would sit in another slice than its engine's")
        if scoped == argv:
            # No scope wrap was added: a ``--scope`` and ``--`` in the wrapped argv are
            # the server's arguments and the wrap's, never systemd-run's. A scope this
            # host adds is named whatever the launch says, so it is stopped and recorded.
            return scoped, cleanup
        import secrets

        from kiro_crew.sandbox_slice import name_scope_unit

        return name_scope_unit(scoped, secrets.token_hex(8), COPY_SCOPE_UNIT_PREFIX), cleanup
    except BaseException:
        _discard(cleanup)
        raise


#: The prefix of a copy's own scope unit: not a runtime's (``kirocrew-rt-``) nor a
#: client's (``kirocrew-cl-``), so no runtime-scope reader counts it, and gatewayd
#: stops exactly the unit it named when that copy ends (:func:`stop_scope`).
COPY_SCOPE_UNIT_PREFIX = "kirocrew-pc-"


def scope_unit_of(argv: list[str]) -> str | None:
    """The copy scope unit *argv* names (:func:`wrap_argv_for_copy`), or ``None``."""
    if not argv or argv[0].replace("\\", "/").rpartition("/")[2] != "systemd-run":
        return None  # no scope was added: what follows is the server's own launch
    end = argv.index("--") if "--" in argv else len(argv)
    for flag, value in zip(argv[:end], argv[1:end]):
        if flag == "--unit" and value.startswith(COPY_SCOPE_UNIT_PREFIX):
            return value
    return None


#: The longest a scope stop is waited for, the scope reaper's own bound
#: (``session_scope_reap._systemctl_stop``).
_SCOPE_STOP_SECS = 15.0


async def stop_scope(unit: str) -> bool:
    """End everything in the copy's own scope *unit*, and the scope; whether it is gone.

    Only the unit this copy's start named (:func:`scope_unit_of`), with the same
    ``systemctl --user stop`` the scope reaper runs: a browser the server started in
    a session of its own outlives the server's process group, never its scope. A
    child process the loop waits on, not a worker thread: many copies ending in one
    sweep must not hold gatewayd's default executor, which every record and sidecar
    read shares. A stop that fails is not taken as a live scope when systemd no
    longer knows the unit: a scope whose last process ended is collected on its own
    (``LoadState`` ``not-found``), which is how most copies end.
    """
    from kiro_crew import platform_compat

    systemctl = platform_compat.trusted_system_bin_quiet("systemctl")
    if systemctl is None:
        return False
    rc, _out = await _systemctl(systemctl, "stop", unit)
    if rc == 0:
        return True
    if rc is None:
        # Hung past its bound, or could not run: the unit may well be live.
        return False
    rc, out = await _systemctl(systemctl, "show", "-p", "LoadState", "--value", unit)
    return rc == 0 and out.strip() == "not-found"


async def _systemctl(systemctl: str, *args: str) -> tuple[Optional[int], str]:
    """``systemctl --user <args>``, bounded; its exit status (``None`` past the bound) and output."""
    import asyncio
    import contextlib

    try:
        proc = await asyncio.create_subprocess_exec(
            systemctl,
            "--user",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None, ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), _SCOPE_STOP_SECS)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        return None, ""
    return proc.returncode, (out or b"").decode("utf-8", "replace")


def copy_env(launch: PerChatLaunch) -> dict[str, str]:
    """The copy's environment before its declared env: the engine's, as kept.

    Plus ``KIROCREW_MCP_SESSION_SCOPE`` with the launcher's own value for this chat,
    the one name a launcher-started server gets from its declaration rather than
    from its engine. Nothing is filtered: what the engine has, the copy has.
    """
    from kiro_crew.agent_sdk.kas_mcp_sessions import SESSION_SCOPE_ENV

    env = dict(launch.env)
    if launch.session_scope:
        env[SESSION_SCOPE_ENV] = launch.session_scope
    return env


def _discard(path: str | None) -> None:
    import os

    if path:
        try:
            os.remove(path)
        except OSError:
            pass


async def spawn_copy(
    pool_key: Any,
    launch: PerChatLaunch,
    command: str,
    args: list[str],
    env: dict[str, str],
    work_dir: str,
    initialize_timeout_secs: float,
    generation_id: str,
    attempt_id: str,
    *,
    managed_control_plane: bool = False,
) -> Any:
    """Wrap the copy as the engine's child (:func:`wrap_argv_for_copy`), start it, return its ``Backend``.

    Through ``create_subprocess_limited``, the engine's own spawn primitive, with the
    engine's rlimit profile, in its own session so the daemon's kill paths reach it.
    The wrap's launcher or profile file goes when the copy exits, or at once when the
    start fails. On Windows an absolute *command* starts its ``PATHEXT`` match, as the
    pooled spawn does (``backend.spawn_backend``), unless *managed_control_plane*.
    """
    import asyncio
    import contextlib
    import os
    import time

    from kiro_crew import platform_compat, sandbox
    from kiro_crew.mcp_gateway import backend as backend_mod
    from kiro_crew.mcp_gateway import hashing
    from kiro_crew.sandbox import create_subprocess_limited, shielded_prepare_off_loop

    launch_command = command
    if platform_compat.IS_WINDOWS and os.path.isabs(command) and not managed_control_plane:
        from kiro_crew.env import saved_command_casing
        from kiro_crew.kas_env_shim import windows_child_command

        # CreateProcess adds no extension to a path, so an extension-less launcher
        # with its .exe beside it fails with WinError 193. A managed control plane
        # starts the very binary the daemon attested.
        launch_command = await asyncio.to_thread(
            lambda: saved_command_casing(windows_child_command(command, env) or command)
        )

    def prepare() -> tuple[list[str], dict[str, str], str | None]:
        argv, cleanup = wrap_argv_for_copy(
            launch, launch_command, args, cgroup_scope_argv=sandbox.cgroup_scope_argv
        )
        return argv, env, cleanup

    # A start cancelled meanwhile waits for the wrap and removes its launcher or profile.
    argv, _env, cleanup = await shielded_prepare_off_loop(prepare)
    unit = scope_unit_of(argv)
    try:
        if unit:
            # On disk before systemd-run makes the scope, so a gatewayd that dies at
            # any point after leaves this scope to the next one's reap
            # (``backend_record``). Inside the ``try``: a start cancelled here
            # leaves no pending unit and no wrap file.
            from kiro_crew.mcp_gateway import backend_record

            _LIVE_SCOPES[unit] = (0, None)
            if not await backend_record.publish():
                # Unrecorded, a gatewayd that died would leave the scope to nobody.
                raise RuntimeError(_NOT_RECORDED)
        process = await create_subprocess_limited(
            *argv,
            profile=launch.rlimit_profile,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=work_dir,
            env=env,
            start_new_session=platform_compat.IS_POSIX,
            # As the pooled backend: its own group keeps a console Ctrl+C off it.
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            limit=backend_mod.READ_BUFFER_LIMIT_BYTES,
        )
    except BaseException:
        _discard(cleanup)
        if unit:
            # No process means no scope: systemd-run never ran.
            _LIVE_SCOPES.pop(unit, None)
        raise
    start_id = platform_compat.get_process_start_id(process.pid)
    if process.stdin is None or process.stdout is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        if unit:
            _LIVE_SCOPES.pop(unit, None)
        raise RuntimeError("subprocess pipes not attached")
    stderr_tail: list[str] = []
    stderr_task = None
    if process.stderr is not None:
        stderr_task = asyncio.create_task(
            backend_mod._pump_stderr(process.stderr, pool_key.human_readable(), stderr_tail),
            name=f"mcp-gateway-copy-stderr-{process.pid}",
        )
    now = time.monotonic()
    backend = backend_mod.Backend(
        pool_key=pool_key,
        process=process,
        stdin=process.stdin,
        stdout=process.stdout,
        created_at=now,
        last_used_at=now,
        initialize_timeout_secs=initialize_timeout_secs,
        backend_generation_id=generation_id,
        attempt_id=attempt_id,
        launch_hash=hashing.hash_command(command, args),  # the approved launch, unwrapped
        launch_argv=(command, *args),
    )
    backend._last_ping_response_mono = now
    backend._stderr_task = stderr_task
    backend._stderr_tail = stderr_tail
    backend.start_id = start_id
    discard_wrap_on_exit(backend, cleanup, unit)
    if unit:
        _LIVE_SCOPES[unit] = (process.pid, start_id)
    return backend


#: What a chat is told when its copy is refused for want of a saved record.
_NOT_RECORDED = "the MCP server was not started: gatewayd could not save its process record"
#: unit -> (pid, start id) of every copy whose scope this daemon has not stopped yet.
_LIVE_SCOPES: dict[str, tuple[int, Optional[str]]] = {}


def live_scopes() -> list[tuple[int, Optional[str], str]]:
    """``(pid, start id, unit)`` of each live copy scope, for the backend record."""
    return [(pid, start, unit) for unit, (pid, start) in _LIVE_SCOPES.items()]


#: How often a process is asked whether it exited while its pipes are still open.
_EXIT_POLL_SECS = 1.0


async def _exited(process: Any) -> None:
    """Return once *process* has exited, whoever still holds its pipes.

    ``Process.wait`` also waits for each pipe's end, and a child the server left running
    keeps its stderr open: that child is what the scope stop ends, so it cannot be waited
    for. ``returncode`` is set at the exit itself.
    """
    import asyncio

    waited = asyncio.ensure_future(process.wait())
    try:
        while not waited.done() and process.returncode is None:
            await asyncio.wait({waited}, timeout=_EXIT_POLL_SECS)
    finally:
        waited.cancel()


def discard_wrap_on_exit(backend: Any, path: str | None, unit: str | None = None) -> None:
    """Once the copy's process has exited: remove its wrap file and stop its scope.

    The process exits however the copy ends (its chat released it, its engine died,
    it was idle, gatewayd replaced it); the scope *unit* then still holds whatever
    the server left running, and stopping it ends that and removes the scope.
    """
    if not path and not unit:
        return
    import asyncio

    async def _after_exit() -> None:
        try:
            await _exited(backend.process)
        finally:
            _discard(path)
            if unit:
                if await stop_scope(unit):
                    _LIVE_SCOPES.pop(unit, None)
                else:
                    # Kept on the record: the next reap tries this unit again.
                    logger.warning("per-chat copy: its scope %s did not stop", unit)

    task = asyncio.get_running_loop().create_task(_after_exit())
    _WRAP_REAPS.add(task)
    task.add_done_callback(_WRAP_REAPS.discard)


#: The tasks that remove a copy's wrap file after it exits, held so they finish.
_WRAP_REAPS: set[Any] = set()


async def finish_scope_stops(timeout: float) -> list[str]:
    """Wait up to *timeout* in all for the scope stops in flight; the units still live.

    A clean gatewayd stop calls this after its pool ended every copy's process: a
    unit returned here was not stopped and stays on the record the next gatewayd
    reaps (``backend_record``).
    """
    import asyncio

    pending = [task for task in _WRAP_REAPS if not task.done()]
    if pending:
        await asyncio.wait(pending, timeout=timeout)
    return sorted(_LIVE_SCOPES)


#: The attribute a copy's ``Backend`` carries its launch on, so a respawn starts the
#: copy the same way (``daemon.replacement``). Absent on every other backend.
_LAUNCH_ATTR = "_per_chat_launch"


def remember_launch(backend: Any, launch: Optional[PerChatLaunch]) -> None:
    if launch is not None:
        setattr(backend, _LAUNCH_ATTR, launch)


def launch_of(backend: Any) -> Optional[PerChatLaunch]:
    launch = getattr(backend, _LAUNCH_ATTR, None)
    return launch if isinstance(launch, PerChatLaunch) else None


def named_by_copy(backend: Any, msg: dict[str, Any], copy_id: Any) -> dict[str, Any]:
    """A server's request *msg* naming its call by *copy_id*, the id the copy sent it under.

    Several MCP sessions share a per-chat copy's one connection (``http_per_chat``), and
    only that id says whose call the server's ``relatedRequestId`` means. The request of
    any other backend goes out as it came.
    """
    if launch_of(backend) is None:
        return msg
    meta = {**msg["params"]["_meta"], "relatedRequestId": copy_id}
    return {**msg, "params": {**msg["params"], "_meta": meta}}


def names_the_copys_call(backend: Any, msg: dict[str, Any]) -> dict[str, Any]:
    """:func:`named_by_copy` for a notification, whose call is looked up here."""
    meta = (msg.get("params") or {}).get("_meta")
    related = meta.get("relatedRequestId") if isinstance(meta, dict) else None
    pending = backend._pending_requests.get(str(related)) if related is not None else None
    return msg if pending is None else named_by_copy(backend, msg, pending.original_id)


#: :func:`keeps_its_stub`'s answer for an env that names a vault secret.
VAULT = "vault secret"


def keeps_its_stub(server_name: str, stub_argv: list[str]) -> str:
    """Why the server's declared env rules out a per-chat copy; ``""`` when it does not.

    :data:`VAULT`: only gatewayd resolves its secret, so its stub has no process of the
    chat's own to run either. Any other server here has one: it opts out of a start at the
    first call (``KIROCREW_MCP_LAZY=off``: it pushes while nobody calls it), or its env
    cannot be read. Blocking (reads the declared-env sidecar): call off the loop.
    """
    try:
        from kiro_crew.agent_sdk.kas_mcp_sessions import opted_out
        from kiro_crew.mcp_gateway import gatewayd as facade
        from kiro_crew.mcp_gateway import stub as stub_mod
        from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX

        args = stub_mod._parse_args(stub_argv)
        name = facade.env_sidecar_name(str(args.agent or ""), server_name)
        pairs = facade._load_env_sidecar(facade._env_sidecar_dir_for_config() / name) or {}
    except (SystemExit, OSError, ValueError, AttributeError):
        return "unreadable env"
    if any(str(v).startswith(SECRET_URI_PREFIX) for v in pairs.values()):
        return VAULT
    return "opted out" if opted_out(pairs) else ""


def secret_reference_names(env: Mapping[str, str]) -> list[str]:
    """The names of *env* whose value is a ``secret://`` reference (names only, sorted).

    The one check a per-chat copy's environment passes before its start: gatewayd
    never resolves a vault secret into a process in a chat's sandbox.
    """
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    return secret_reference_keys(env)
