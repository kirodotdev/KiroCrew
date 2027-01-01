"""Running script hooks: the environment a hook process gets, one hook's sandboxed run
and its result, and ``ScriptHookStore``, which persists the Hooks page's hooks,
validates every edit and fires the hooks an event matches.

Composed onto ``kiro_crew.hooks``; see :mod:`kiro_crew.hook_runtime`.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.hooks import (
        _HOOK_BASE_ENV_KEYS,
        _HOOK_REAP_SECS,
        _HOOK_STREAM_CAP_BYTES,
        _HOOK_TRUNCATION_MARKER,
        _HOOKS_FILE,
        HOOK_EVENT_AGENT_SPAWN,
        HOOK_EVENT_APPROVAL_DECIDED,
        HOOK_EVENT_POST_TOOL_USE,
        HOOK_EVENT_PRE_TOOL_USE,
        HOOK_EVENT_STOP,
        HOOK_EVENT_USER_PROMPT_SUBMIT,
        HOOK_EVENTS_ALL,
        HOOK_EVENTS_APPROVAL,
        HOOK_EVENTS_KAS_ONLY,
        ScriptHook,
        _audit_governance_hook_decision,
        _coerce_bool,
        _communicate_capped,
        _context_matches,
        _decode_capped,
        _governance_pinned_command_ids,
        _hook_tool_matches,
        _hook_tool_regex_matches,
        _read_capped_stream,
        _script_hooks_capability_denied,
        current_context,
        effective_denied_regexes_from_config,
        is_unc_shape,
        logger,
        platform_compat,
        redact_via_context,
        security,
        validate_hook_fields,
        webhooks,
    )


def _apply_scope(hook: Any, data: dict, *, confirmed_folder: bool = False) -> None:
    """Set *hook*'s scope from the scope fields *data* names, validated and normalized.

    A field *data* leaves out keeps its value, so an edit that does not touch the
    scope keeps it. The folder is stored resolved, so the runner compares one
    spelling of the tree.

    With *confirmed_folder* the folder is one a person saw already resolved (a
    ``hook.create`` card). It is resolved once, here, and the value that passed the
    check is the value saved; a folder that now resolves elsewhere raises
    :class:`~kiro_crew.hook_scope.FolderMoved` and nothing is set.
    """
    # The facade rebinds this function onto its own globals, so the helpers are
    # read from their module at call time.
    from kiro_crew.hook_scope import FolderMoved, normalize_folder, validate_scope

    if "scope_bot" in data:
        bot = "" if data["scope_bot"] is None else data["scope_bot"]
        validate_scope(bot, "")
        hook.scope_bot = bot
    if "scope_folder" in data:
        folder = "" if data["scope_folder"] is None else data["scope_folder"]
        validate_scope("", folder)
        resolved = normalize_folder(folder)
        if confirmed_folder and resolved != folder:
            raise FolderMoved("the folder on the card now resolves to another path")
        hook.scope_folder = resolved


def _script_hook_enabled_from(data: dict) -> bool:
    """Read a stored ``enabled`` without the ``bool("false")`` trap (``ScriptHook.from_dict``).

    hooks.json is hand-editable. A real bool and the ``_coerce_bool``
    spellings (``"false"``, ``"off"``, ``"1"``, ...) map to their value. A
    JSON integer maps like its string spelling (``0`` off, any other int on),
    because a hand edit writes ``0`` as naturally as ``"0"``. ``null`` and an
    empty string load off, as they did before (both were falsy). An absent
    key keeps the long-standing default of enabled.

    Anything else (``"ture"``, ``"y"``, ``[1]``, ``1.0``, and a whitespace-only
    string such as ``"   "`` or a non-breaking space, which was truthy before)
    loads ENABLED, with a warning naming the hook. Off is not a safe guess: a
    PreToolUse hook is a deny gate, so reading a typo as off would silently
    drop it. Refusing the entry is not safe either: the gateway's registered
    store skips an entry it cannot load, so the gate would stop there too. On
    keeps the gate running in every process, and it is not a privilege gain:
    whoever can write hooks.json can write a real ``true``.
    """
    if "enabled" not in data:
        return True
    raw = data["enabled"]
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw != 0
    if raw is None or raw == "":
        return False
    # ``_coerce_bool`` holds the one list of spellings; a value it does not
    # recognise is the one whose answer depends on the default it is given.
    value = _coerce_bool(raw, default=True)
    if not value or _coerce_bool(raw, default=False):
        return value
    logger.warning(
        "Script hook %r has an unrecognised 'enabled' value (%s); loading it enabled",
        str(data.get("id", ""))[:64],
        type(raw).__name__,
    )
    return True


def _hook_path(inherited: str) -> str:
    """The PATH a hook runs with: *inherited* plus the user tool dirs.

    The user tool dirs are the ones the kiro-cli and MCP spawns get
    (``augmented_path("")``: ``~/.local/bin``, Homebrew, ...), so a hook finds
    its CLI under a desktop-app or service gateway's bare PATH. They go AFTER the
    inherited PATH, which keeps its own order: an added dir never shadows an
    inherited one, and a guard that must run a specific system binary names it
    by absolute path. ``run_script_hook`` calls this on the hook hop pool because
    the probe stats the filesystem. ``run_script_hook`` calls it only when the
    gateway has a PATH: an unset one stays unset, as on main, so the shell uses
    its own default. A set but empty PATH is kept: the shell reads it as the cwd.
    """
    from kiro_crew.env import augmented_path, dedup_path, fit_child_path

    # The inherited value is kept verbatim (an empty entry still means the cwd);
    # only the appended dirs are deduplicated against it.
    added = dedup_path(inherited + os.pathsep + augmented_path(""))
    seen = set(dedup_path(inherited).split(os.pathsep))
    extra = [d for d in added.split(os.pathsep) if d and d not in seen]
    return fit_child_path(os.pathsep.join([inherited, *extra]), inherited)


def _hook_subprocess_env(
    hook: "ScriptHook",
    context: str,
    acp_session_id: str | None = None,
    session_model: str | None = None,
) -> dict[str, str]:
    """Build the environment a script-hook subprocess runs with.

    A strict allowlist over ``os.environ`` (``_HOOK_BASE_ENV_KEYS``) plus the two
    hook-metadata variables the hook contract exposes — never a copy of the whole
    gateway environment, which would leak the gateway's credentials to every hook
    command (see ``_HOOK_BASE_ENV_KEYS``). A ``KIROCREW_HOME`` written with a ``~``
    or as a relative path is passed as the folder the gateway resolves it to. The metadata variables are set LAST so
    a same-named ambient variable can never shadow them.

    ``KIROCREW_HOOK_CONTEXT`` is capped at 500 chars on every event: the env
    var is bounded by ARG_MAX, and a large UserPromptSubmit prompt (pasted
    docs) fails subprocess creation the same way a multi-KB Stop segment does.
    For the events that echo their context onto stdin — UserPromptSubmit (the
    ``prompt`` key) and Stop (``assistant_text``) — the full text still reaches
    the hook there and drove matcher evaluation, so a hook reading stdin loses
    nothing. Other events (e.g. AgentSpawn) carry no dedicated context key on
    stdin, so for them this cap bounds what the env var conveys; their in-repo
    callers pass a short context (a session key), well under the cap.

    ``acp_session_id`` is the firing session's ACP session id, given only for an
    agent spec's own hooks that Crew runs in kiro-cli's place (see
    :mod:`kiro_crew.agent_sdk.spec_hooks`). It is set as ``KIRO_SESSION_ID``, the
    name kiro-cli gives the hooks it runs itself, so a spec hook reads the same
    value on either backend. Not known yet, it stays unset rather than empty.

    ``session_model`` is the model the firing session runs on, set as
    ``KIROCREW_SESSION_MODEL``. kiro-cli has no such variable, so the name is
    Kiro Crew's. Unknown, it stays unset.
    """
    env = {k: v for k, v in os.environ.items() if k in _HOOK_BASE_ENV_KEYS}
    # A hook reads this value as text. ``sh`` does not expand a ``~`` that came from a
    # variable, and a relative path would start at the hook's own working folder.
    home = env.get("KIROCREW_HOME")
    # Not ``os.path.isabs``: on Windows with Python 3.12 it accepts ``\\crew``, with no drive.
    if home and not Path(home).is_absolute():
        from kiro_crew.config.paths import data_home

        env["KIROCREW_HOME"] = str(data_home())
    env["KIROCREW_HOOK_EVENT"] = hook.event
    env["KIROCREW_HOOK_CONTEXT"] = context[:500]
    if acp_session_id:
        env["KIRO_SESSION_ID"] = acp_session_id
    if session_model:
        env["KIROCREW_SESSION_MODEL"] = session_model
    return env


@dataclass
class ScriptHookResult:
    """Result of executing a script hook."""

    hook_id: str
    hook_name: str
    event: str
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    error: str = ""
    duration_ms: int = 0
    #: A policy (governance or the shell deny list) refused the hook, so it never
    #: ran. ``exit_code`` stays 2 so the hook still blocks, fail-closed.
    refused: bool = False
    #: An agent spec's own hook, run by Crew in the harness's place. Taken from
    #: the hook's in-memory ``spec_origin``, never from its id, which a
    #: hand-written ``hooks.json`` controls.
    from_spec: bool = False
    #: The command string this run spawned, set when it ran to an exit; empty otherwise.
    command: str = ""
    #: For a governance refusal (``refused``): the evaluator layer that refused
    #: (``policy``, ``profile``, ``both``) and the bind type of the profile active for
    #: the hook (``surface``, ``app``, ``task``), as ``ToolHookResult`` carries them for
    #: a refused tool call. ``""`` when the refusal did not say, and for every other result.
    governance_layer: str = ""
    governance_bind: str = ""

    @property
    def blocked(self) -> bool:
        """PreToolUse exit code 2 = block tool."""
        return self.exit_code == 2

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0

    @property
    def pre_tool_blocks(self) -> bool:
        """Whether this PreToolUse result blocks the tool call.

        A Hooks-page hook fails closed: anything but exit 0 blocks. A spec hook
        follows kiro-cli, which runs it on the kiro-cli backend: exit 2 blocks,
        and a spec hook that crashed, was killed or timed out is a warning and the
        tool goes ahead, so one broken hook in an agent package cannot stop every
        tool call. A spec hook a policy refused to run (governance or the shell
        deny list) blocks too: it carries exit 2, and the guard its author wrote
        never gave a verdict, so letting the tool run would skip it unseen. The
        refusal is the block's reason (:attr:`failure_detail`).
        """
        if not self.from_spec:
            return self.exit_code != 0
        return self.exit_code == 2

    @property
    def failure_detail(self) -> str:
        """Why the hook failed, for logs: the refusal or error first, then stderr."""
        if self.error:
            return self.error[:200]
        if self.stderr:
            return self.stderr[-200:]
        return f"exited with code {self.exit_code}"


async def run_script_hook(
    hook: ScriptHook,
    context: str = "",
    hook_event: dict | None = None,
    cwd: str | None = None,
    acp_session_id: str | None = None,
    session_model: str | None = None,
) -> ScriptHookResult:
    """Execute a script hook's command with timeout.

    Passes hook event as JSON via STDIN (Kiro CLI compatible). ``cwd`` is the
    directory the command runs in; ``None`` keeps the gateway's own.
    ``acp_session_id`` becomes ``KIRO_SESSION_ID`` and ``session_model``
    ``KIROCREW_SESSION_MODEL`` (see ``_hook_subprocess_env``).
    """
    start = time.monotonic()
    # Governance: the ``capabilities.script_hooks`` gate (default OFF) may forbid
    # running script hooks for the active surface. Checked before the subprocess
    # spawns. The session key is carried on the hook_event when a caller threads
    # it — ``parent_session_key`` for a subagent's event (the spawning session
    # governs), else the firing session's own ``session_key``; absent →
    # policy-only resolution.
    sk = ""
    if hook_event:
        sk = str(hook_event.get("parent_session_key") or hook_event.get("session_key") or "")
    # The event this run fires for, read before any await: a dashboard edit
    # rewrites ``hook.event`` in place, so the live field may name another event
    # by the time the check below runs, while the stdin payload names this one.
    firing_event = str((hook_event or {}).get("hook_event_name") or hook.event)
    # An agent spec hook's payload spells the event as kiro-cli does
    # (``preToolUse``); the policy's ``events`` list names the store's ``PreToolUse``.
    firing_event = firing_event[:1].upper() + firing_event[1:]
    # The command the checks below vet and the subprocess runs, read once before
    # any await for the same reason: a dashboard edit rewrites ``hook.command``.
    command = hook.command
    # Imported here: ``kiro_crew.hooks`` runs this body on its own globals.
    import functools
    from contextvars import copy_context

    from kiro_crew.hook_event_governance import (
        HookDecision,
        event_refusal,
        hook_agent,
        hook_origin,
        hook_refusal,
        task_decided,
    )
    from kiro_crew.hook_fire_timing import (
        CURRENT_FIRE_TIMING,
        HookFireTiming,
        audit_append_queue_full,
        hook_audit_executor,
        hook_prepare_executor,
    )

    # The fire that awaits this run logs these phases; a direct call discards them.
    timing = CURRENT_FIRE_TIMING.get() or HookFireTiming(hook.name or hook.id, firing_event)
    # Offloaded: resolving the governance scope can walk the profile store, which
    # must not run on the gateway's shared event loop.
    # The checks are one decision: each hop reads the profile snapshot the first took.
    decision = HookDecision()
    gov_denied = capability_denied = None
    # A folded copy (``joined``) runs as this hook, so a task profile of its own agent can
    # refuse it; the agent comes from the hook, as a sub-agent's is judged on its parent's key.
    copies = (hook, *getattr(hook, "joined", ()))
    if len(copies) > 1 and not await timing.hop("gov_joined", decision.ask, task_decided, copies):
        copies = (hook,)  # the surface alone decides, as it did the one hook it ran
    for each in copies:
        agent = hook_agent(each)
        origin = await timing.hop("gov_origin", hook_origin, each)
        capability_denied = await timing.hop(
            "gov_capability", decision.ask, _script_hooks_capability_denied, sk, agent, origin
        )
        # The ``events``, ``hooks`` and ``commands`` lists, on the command read above.
        gov_denied = capability_denied or await timing.hop(
            "gov_event", decision.ask, event_refusal, sk, firing_event, agent, origin
        )
        gov_denied = gov_denied or await timing.hop(
            "gov_hook", decision.ask, hook_refusal, sk, each, command, agent, origin
        )
        if gov_denied:
            break
    if gov_denied:
        hook.last_run = time.time()
        hook.last_status = "blocked"
        hook.last_error = f"Blocked by governance: {gov_denied}"
        hook.run_count += 1
        _audit_governance_hook_decision(
            sk, f"run_script_hook:{each.name or each.id}", "denied", gov_denied, agent
        )
        refusal = f"Blocked by governance policy: {gov_denied}"
        if capability_denied:
            from kiro_crew.hook_event_governance import SCRIPT_HOOKS_SCOPE, hook_policy_name

            # The reason alone reads as if every tool were refused. Only a refused
            # PreToolUse hook blocks something: the call it guards.
            tools = "" if firing_event == HOOK_EVENT_PRE_TOOL_USE else "; tools are not affected"
            refusal = (
                f"Blocked by governance policy: {SCRIPT_HOOKS_SCOPE} refused hook "
                f"{hook_policy_name(each)!r}, so it was not run{tools} ({gov_denied})"
            )
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=refusal,
            exit_code=2,  # PreToolUse "block tool" convention
            refused=True,
            duration_ms=int((time.monotonic() - start) * 1000),
            # Who refused, as the refusal names it (``PolicyRefusal``); plain text names no one.
            governance_layer=str(getattr(gov_denied, "layer", "") or ""),
            governance_bind=str(getattr(gov_denied, "bind", "") or ""),
        )
    # Shell deny-list: the command runs via ``/bin/sh -c`` (``cmd /c`` on Windows)
    # below, OUTSIDE the ACP tool-permission/hook flow -- the same out-of-band
    # position a cron ``command`` runs in -- so the deny gate ``hooks.on_tool_call``
    # applies to a bash tool call never sees it. ``hooks.json`` stays writable
    # in-sandbox for ``register_hook`` (``sandbox._CREW_SANDBOX_VISIBLE_LEAVES``), so a
    # command a bash tool call would be REFUSED for must be refused here too rather
    # than running because it was spelled as a hook. Vetted against the SAME effective
    # deny set the tool gate and cron fire-time vet resolve -- the enabled built-ins
    # plus the user's own rules, honoring the Settings>Security opt-out with governance
    # pins force-re-added (``effective_denied_regexes_from_config``) -- through the
    # active context's PolicyAuthority so a companion edition's ADD-only overlay applies
    # too. A benign command matches nothing and runs unchanged; this is the fire-time
    # twin of cron's ``vet_job_at_fire_time``. ``is_denied`` emits the SEL ``deny_event``
    # itself, so no extra audit here. Off the loop like the governance check above: the
    # resolve reads the keystone file and the match runs regexes, neither of which
    # belongs on the gateway's shared event loop.
    #
    # A user-level agent spec's own hook skips the operator's own deny rules. The
    # deny list stops commands a model or a sandboxed process chose; this one was
    # written by the operator into the user-level agents tree, which every
    # sandboxed process sees read-only, so no agent can plant or edit it. kiro-cli
    # runs the same hook with no such vet, and 0.10 did too. An administrator's
    # governance pins and the edition overlay still bind it: those are not the
    # operator's to waive. A project spec's hook (a checkout an agent can write)
    # and a Hooks-page hook (``hooks.json`` is writable in-sandbox) stay fully
    # vetted. ``spec_origin`` is in-memory only, so a hand-written ``hooks.json``
    # cannot claim the exemption. Governance above still applies to every hook.
    # The bundled audit hook's command is the shipped text on every fire, so its
    # allow is kept per input (``security.bundled_audit_vet``).
    if command:

        def _shell_deny_reason() -> str | None:
            denied: list[str] | None = None
            if hook.spec_origin == "user":
                try:
                    denied = security.compute_effective_denied(
                        list(security.BUILTIN_DENIED_RULES) + security.edition_denied_rules(),
                        (),
                        True,
                        (),
                        _governance_pinned_command_ids(None),
                    )
                except Exception:  # fail closed to the full vet below
                    logger.debug("governance pin resolution failed", exc_info=True)
            if denied is None:
                denied = effective_denied_regexes_from_config()
            authority = current_context().security
            if hook.bundled_audit:
                from kiro_crew.security.bundled_audit_vet import vet_bundled_audit_command

                reason = vet_bundled_audit_command(authority, command, denied)
            else:
                reason = authority.is_denied(command, denied_regexes=denied)
            return redact_via_context(reason) if reason else None

        deny_reason = await timing.hop("deny_list", _shell_deny_reason)
        if deny_reason:
            hook.last_run = time.time()
            hook.last_status = "blocked"
            hook.last_error = deny_reason[:500]
            hook.run_count += 1
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error=deny_reason,
                # PreToolUse "block tool" convention, as the governance deny above.
                exit_code=2,
                refused=True,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
    # A script saved on Windows with a BOM or CRLF would run under /bin/sh as other
    # bytes than its author wrote, and a BOM guard exits 0: block it with exit 2. Not
    # ``refused``: that marks a policy refusal, and a file's bytes are not one.
    if command and not hook.bundled_audit and not platform_compat.IS_WINDOWS:
        from kiro_crew.script_line_endings import line_ending_refusal

        line_endings = await timing.hop("line_endings", line_ending_refusal, command, cwd)
        if line_endings:
            line_endings = redact_via_context(line_endings)
            hook.last_run = time.time()
            hook.last_status = "blocked"
            hook.last_error = line_endings[:500]
            hook.run_count += 1
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error=line_endings,
                # The deny reason a guard's exit 2 hands the agent is read from stderr.
                stderr=line_endings,
                exit_code=2,
                duration_ms=int((time.monotonic() - start) * 1000),
            )
    # Build hook event JSON for STDIN
    if hook_event is None:
        hook_event = {"hook_event_name": firing_event, "cwd": os.getcwd()}
    stdin_data = json.dumps(hook_event).encode()

    if hook.bundled_audit:
        # The bundled shell-audit hook only appends one record, so the gateway writes
        # that record itself: the same bytes to the same file, after the same checks
        # above, without the sandbox plan and the ``sh`` + ``python3`` it would start.
        # In-memory flag, set only for the shipped entry in its own spec slot.
        from kiro_crew.shell_audit_record import append_shell_audit_record

        if audit_append_queue_full():
            # Appends already wait behind stuck workers: queueing this one too would
            # hold its record in memory for as long as the data home stays stuck.
            # Each skipped append is one failed run, logged as a warning.
            error = "skipped the audit.log append: earlier appends are still waiting"
            hook.last_run = time.time()
            hook.run_count += 1
            hook.last_status = "error"
            hook.last_error = error
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error=error,
                exit_code=1,
                duration_ms=int((time.monotonic() - start) * 1000),
                command=command,
            )
        env = _hook_subprocess_env(hook, context, acp_session_id, session_model)
        try:
            # Bounded like the process it replaces: a data home on a stuck mount
            # must not hold the fire past the hook's own timeout. On its own pool,
            # because a write that stalls keeps its worker after the timeout.
            await asyncio.wait_for(
                timing.hop(
                    "audit_append",
                    append_shell_audit_record,
                    env,
                    stdin_data,
                    executor=hook_audit_executor(),
                ),
                timeout=hook.timeout,
            )
        except asyncio.TimeoutError:
            hook.last_run = time.time()
            hook.run_count += 1
            hook.last_status = "timeout"
            hook.last_error = f"Timed out after {hook.timeout}s"
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error=f"Timed out after {hook.timeout}s",
                duration_ms=int((time.monotonic() - start) * 1000),
            )
        except OSError as exc:
            error = redact_via_context(f"could not append to audit.log: {exc}")[:500]
            hook.last_run = time.time()
            hook.run_count += 1
            hook.last_status = "error"
            hook.last_error = error
            return ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error=error,
                exit_code=1,
                duration_ms=int((time.monotonic() - start) * 1000),
                command=command,
            )
        hook.last_run = time.time()
        hook.run_count += 1
        hook.last_status = "ok"
        hook.last_error = ""
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=0,
            duration_ms=int((time.monotonic() - start) * 1000),
            command=command,
        )

    # The lines the spawn shim's group anchor reads (``_GROUP_ANCHOR_SCRIPT``): an
    # empty probe line it skips, and the release line that makes it leave. Spelled
    # here, not imported: importing the shim would run its file from disk in the
    # gateway. test_script_hooks_gateway_death fails if the release line drifts.
    anchor_probe = b"\n"
    anchor_release = b"release\n"
    proc: Any = None
    # The write end of the pipe the spawn shim's group anchor reads (POSIX).
    # Only this process holds it, so when the gateway dies abruptly the anchor
    # reads end of file with no release line and kills the hook's group: the
    # hook's deadline dies with the gateway's event loop, and so does the hook.
    group_anchor = -1

    def group_still_anchored() -> bool:
        # Only the anchor reads the pipe, and a pipe with no reader refuses a
        # write, so this one lands only while the anchor still holds the id.
        try:
            os.write(group_anchor, anchor_probe)
        except OSError:
            return False
        return True

    async def kill_the_hook() -> bool:
        # SIGKILL the hook's tree, or its group once the shell is reaped. True
        # when a kill was sent.
        if proc.returncode is None:
            try:
                # Async variant offloads the Windows taskkill spawn — the hook
                # timeout path already runs on the event loop, so we never want
                # to stall it further while taskkill.exe walks the tree
                await platform_compat.kill_process_tree_async(proc.pid, platform_compat.SIGKILL)
                return True
            except ProcessLookupError:
                # The loop has reaped the shell but not yet run the callback
                # that publishes its exit: kill its group by the id, below.
                if not platform_compat.IS_POSIX:
                    raise
        if platform_compat.IS_POSIX and group_still_anchored():
            # The shell has exited and been reaped, but a child it left
            # running (``cmd &``) may still be in its group. The shell led
            # a session of its own, so its pid is that group's id, and the
            # anchor in the group keeps the id from being handed on.
            platform_compat.kill_process_group(proc.pid, platform_compat.SIGKILL)
            return True
        if platform_compat.IS_WINDOWS:
            # The shell has exited, so ``taskkill /T`` finds no tree, but a child
            # it left running (``start /b``) is still in the shell's tree Job,
            # whose pin keeps the shell's pid from naming another process.
            return await timing.hop("end_tree_job", platform_compat._end_tree_job, proc.pid)
        return False

    try:
        # circular import: sandbox → registry → apps → hooks, so import at call time
        from kiro_crew.channel_host.mcp_stdio import _spawn_tier
        from kiro_crew.sandbox import (
            create_subprocess_limited,
            sandboxed_spawn_argv,
            sandboxed_spawn_argv_async,
        )

        # A script hook inherits only the minimum env its shell + command need
        # (``_HOOK_BASE_ENV_KEYS``) plus the hook-metadata variables — NOT a
        # copy of the whole gateway environment, which would expose the gateway's
        # AWS/model/OAuth/connection-string credentials to every hook command.
        env = _hook_subprocess_env(hook, context, acp_session_id, session_model)
        # The allowlist snapshot above is taken on the loop; only the PATH probe,
        # which stats the filesystem, runs on the hook hop pool.
        if "PATH" in env:
            env["PATH"] = await timing.hop("hook_path", _hook_path, env["PATH"])
        # Shell per platform: POSIX /bin/sh -c, Windows cmd /c (no /bin/sh there).
        # The argv is what the sandbox/cgroup chokepoints below vet, on BOTH
        # platforms — only the eventual spawn form differs (see the Windows
        # branch under the spawn).
        if platform_compat.IS_WINDOWS:
            argv = ["cmd", "/c", command]
            # cmd.exe refuses a network-share working directory and starts in
            # C:\Windows. The drive letter mapped to that folder names the same folder.
            if cwd and is_unc_shape(cwd):
                # Imported here: chat_folders_paths imports kiro_crew.hooks at module scope.
                from kiro_crew.dashboard.chat_folders_paths import _drive_spelling

                cwd = await timing.hop("hook_cwd", _drive_spelling, cwd) or cwd
        else:
            argv = ["/bin/sh", "-c", command]

        # Route argv and the strict hook allowlist through the shared spawn
        # funnel. Besides filesystem isolation and cgroup limits, this lets an
        # outer systemd-run wrapper receive its user-bus locators while inserting
        # an inner `env -u` shim that removes them before the hook command execs.
        # Calling wrap_argv + cgroup_scope_argv directly would give the wrapper
        # the child-safe allowlist and make it fail before a PreToolUse policy
        # hook could run.
        # The prepare reads the caller's platform scope and governed sandbox
        # floor, so its own pool runs it in a copy of this task's context.
        def _prepare_at_hook_tier(
            argv: list[str], **kwargs: Any
        ) -> tuple[list[str], dict[str, str], str | None]:
            # The operator's ``agent.sandbox`` with the governance floor, never looser
            # than ``standard``, as a channel server gets it: ``strict`` and ``cc`` hide
            # from a hook what they hide from the agent, since a hook often runs a linter
            # or test over the agent's folder and so loads files the agent wrote. Read
            # here, on the prepare pool, because it reads the config.
            tier = _spawn_tier()
            # ``standard`` is the chokepoint's own default, so only a stricter tier is
            # named; that keeps the narrow ``(argv, *, env)`` prepare seam working.
            # No scratch window is passed: ``hooks.json`` is agent-writable, so a hook
            # one agent plants fires for other sessions, and a window on the firing
            # session's tree waits on a security review.
            if tier != "standard":
                kwargs["mode"] = tier
            return sandboxed_spawn_argv(argv, **kwargs)

        prepare_phase = timing.begin("prepare")
        wrapped_argv, env, cleanup_path = await sandboxed_spawn_argv_async(
            argv,
            env=env,
            executor=hook_prepare_executor(),
            _prepare=functools.partial(
                copy_context().run, prepare_phase.worker(_prepare_at_hook_tier)
            ),
        )
        timing.end(prepare_phase)
        spawn_phase = timing.begin("spawn")
        # Process-group isolation for clean tree-kill on timeout. Pass both flags
        # explicitly (NOT **dict unpack — breaks mypy's Popen overload resolution
        # on the build fleet): start_new_session=True is a no-op on Windows,
        # creationflags resolves to 0 (no-op) on POSIX. The Windows flag makes the
        # tree taskkill /T-reapable; POSIX setsid -> killpg.
        #
        # Both Windows spawns also carry CREATE_NO_WINDOW, so whether cmd.exe (a
        # console program) shows a window never depends on how the gateway was
        # started. The desktop shell and the detached restart give the gateway a
        # hidden console, which a hook spawned without the flag inherits; a
        # gateway with no console (started by pythonw, or by a launcher that
        # passes DETACHED_PROCESS) makes Windows allocate one per hook. CPython
        # hides that one on the shell spawn (STARTF_USESHOWWINDOW + SW_HIDE), but
        # the argv fall-through gives no such hint, so its window would show. With
        # the flag every hook gets a console with no window, which its own console
        # children share, under any launch and on either path. stdin stays the
        # pipe the event JSON is written to.
        no_console_window = platform_compat._SUBPROCESS_NO_WINDOW
        if platform_compat.IS_WINDOWS and wrapped_argv == argv:
            # cmd.exe must receive the operator's command line VERBATIM. Spawning
            # ``["cmd", "/c", command]`` as an argv routes it through
            # ``subprocess.list2cmdline``, which backslash-escapes every quote the
            # operator wrote — so a command as ordinary as
            # ``"C:\Program Files\Python\python.exe" -c "print(1)"`` arrives as
            # ``\"C:\Program Files\...\"`` and cmd.exe answers "is not recognized
            # as an internal or external command". ``create_subprocess_shell``
            # formats ``%ComSpec% /c "<command>"`` with no argv escaping, which is
            # the same parse the operator gets typing the line at a prompt (and
            # the only form under which ``%VAR%`` and a literal ``%`` both behave
            # as written — a temp ``.cmd`` wrapper would eat both).
            #
            # Guarded on the wrap being a no-op: Windows has no sandbox or cgroup
            # backend, so neither chokepoint can prepend anything today. Should
            # one ever appear, the wrapper MUST own the spawn — that case falls
            # through to the argv path below, choosing isolation over quoting.
            proc = await asyncio.create_subprocess_shell(
                command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=cwd,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP
                | no_console_window
                | platform_compat.CREATE_SUSPENDED,
            )
        else:
            # The anchor keeps the hook's group id from being reissued while the
            # run may still signal it; the ``finally`` at the end releases it.
            # It outlives the shell, so a gateway that is pid 1 would adopt it and,
            # reaping only the children it started, leave it a zombie. There no
            # anchor starts, so no kill by the reaped shell's id is sent.
            anchor_fd: int | None = None
            if platform_compat.IS_POSIX and os.getpid() != 1:
                anchor_fd, group_anchor = os.pipe()
            try:
                proc = await create_subprocess_limited(
                    *wrapped_argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    cwd=cwd,
                    start_new_session=platform_compat.IS_POSIX,
                    creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP
                    | no_console_window
                    | platform_compat.CREATE_SUSPENDED,
                    group_anchor_fd=anchor_fd,
                )
            finally:
                if anchor_fd is not None:
                    os.close(anchor_fd)
        timing.end(spawn_phase)
        if platform_compat.IS_WINDOWS:
            # Both Windows spawns start suspended, so the shell is in its tree Job
            # before it can start a child. A child whose parent exits first is out
            # of ``taskkill /T``'s reach; the Job's end on a timeout or a cancel
            # reaches it. Nothing ends the Job on a clean exit, as on POSIX.
            await timing.hop("tree_job", platform_compat.start_in_tree_job, proc)
        exit_phase = timing.begin("communicate")
        try:
            (
                stdout_b,
                stdout_trunc,
                stderr_b,
                stderr_trunc,
            ) = await asyncio.wait_for(
                _communicate_capped(proc, stdin_data, _HOOK_STREAM_CAP_BYTES),
                timeout=hook.timeout,
            )
        finally:
            if cleanup_path:
                try:
                    os.unlink(cleanup_path)
                except OSError:
                    pass
        timing.end(exit_phase)
        elapsed = int((time.monotonic() - start) * 1000)
        exit_code = proc.returncode or 0
        # Decode with the upstream byte cap so redaction never sees an unbounded
        # string, THEN redact the full capped streams through the canonical
        # companion-aware shim before any truncation or return. Both fields are
        # returned by the test API, and stdout can also become model context for
        # prompt/spawn hooks; redacting the capped text first prevents a credential
        # that straddles a presentation boundary (e.g. the 500-char stderr cut for
        # last_error) from leaking as an unredacted fragment.
        stdout_text = _decode_capped(stdout_b, stdout_trunc).strip()
        stderr_text = _decode_capped(stderr_b, stderr_trunc).strip()
        stdout_safe = redact_via_context(stdout_text) if stdout_text else ""
        stderr_safe_full = redact_via_context(stderr_text) if stderr_text else ""
        # An agent spec hook's ``max_output_size`` bounds the stdout every caller
        # receives (model context on AgentSpawn and UserPromptSubmit), in UTF-8
        # bytes as kiro-cli counts it. Cut after redaction, so the cut cannot sever
        # a secret before redaction has seen it whole.
        if hook.max_output_size > 0:
            stdout_bytes = stdout_safe.encode("utf-8")
            if len(stdout_bytes) > hook.max_output_size:
                stdout_safe = (
                    stdout_bytes[: hook.max_output_size].decode("utf-8", "ignore")
                    + _HOOK_TRUNCATION_MARKER
                )
        # An exit-2 deny reason is authored text and reads from the head; any
        # other failure is a crash whose diagnosis is printed last, so its
        # last_error excerpt keeps the tail. When the byte cap fired the real
        # tail was discarded before decoding, so the head is the only honest
        # excerpt left, and the truncation marker is re-appended so the excerpt
        # still says it is clipped. Redaction already ran on the full capped
        # stream above, so neither cut can sever a secret.
        if exit_code == 2:
            stderr_safe = stderr_safe_full[:500]
        elif stderr_trunc:
            head_len = 500 - len(_HOOK_TRUNCATION_MARKER)
            stderr_safe = stderr_safe_full[:head_len] + _HOOK_TRUNCATION_MARKER
        else:
            stderr_safe = stderr_safe_full[-500:]
        hook.last_run = time.time()
        if exit_code == 2:
            hook.last_status = "blocked"
            hook.last_error = stderr_safe or "Blocked (exit 2)"
        elif exit_code == 0:
            hook.last_status = "ok"
            hook.last_error = ""
        else:
            hook.last_status = "error"
            hook.last_error = stderr_safe or f"Exited with code {exit_code}"
        hook.run_count += 1
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stdout=stdout_safe,
            stderr=stderr_safe_full,
            exit_code=exit_code,
            duration_ms=elapsed,
            command=command,
        )
    except asyncio.CancelledError:
        # A cancelled caller (a torn-down session, a cancelled turn) must not leave
        # the hook running: kill its tree, then let the cancellation propagate.
        if proc is not None:
            try:
                await kill_the_hook()
            except Exception:
                logger.debug("hook tree kill on cancel failed", exc_info=True)
        raise
    except asyncio.TimeoutError:
        # Kill the whole process tree (shell + grandchildren) to prevent orphans.
        # platform_compat: killpg on POSIX, taskkill /T on Windows (os.killpg /
        # signal.SIGKILL are POSIX-only and would AttributeError on win32).
        try:
            if await kill_the_hook():
                # Reap the killed tree WITHOUT re-buffering: a hook that timed
                # out having already flooded its pipes must not be able to OOM
                # us during cleanup. Drain both pipes concurrently under
                # the same cap and discard; sequential reads can deadlock when
                # residual data fills the other pipe.
                # Bounded too: a descendant that left the killed group (setsid)
                # can hold a pipe open, and the caller's turn waits on this.
                await asyncio.wait_for(
                    asyncio.gather(
                        _read_capped_stream(proc.stdout, _HOOK_STREAM_CAP_BYTES),
                        _read_capped_stream(proc.stderr, _HOOK_STREAM_CAP_BYTES),
                        proc.wait(),
                    ),
                    timeout=_HOOK_REAP_SECS,
                )
        except Exception:
            pass
        elapsed = int((time.monotonic() - start) * 1000)
        hook.last_run = time.time()
        hook.last_status = "timeout"
        hook.last_error = f"Timed out after {hook.timeout}s"
        hook.run_count += 1
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=f"Timed out after {hook.timeout}s",
            duration_ms=elapsed,
        )
    except Exception as exc:
        elapsed = int((time.monotonic() - start) * 1000)
        safe_error = redact_via_context(str(exc))
        hook.last_run = time.time()
        hook.last_status = "error"
        hook.last_error = safe_error[:500]
        hook.run_count += 1
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=safe_error,
            duration_ms=elapsed,
        )
    finally:
        # After the last signal this run sends by the group's id: the release
        # line makes the anchor leave without touching the group, so a child the
        # hook left running past a clean exit keeps running.
        if group_anchor >= 0:
            try:
                os.write(group_anchor, anchor_release)
            except OSError:
                pass  # no anchor reads the pipe: nothing to release
            os.close(group_anchor)


class ScriptHookStore:
    """Persist script hooks to ~/.kiro/crew/hooks.json."""

    def __init__(self, config_dir: Path | None = None, *, load: bool = True):
        from kiro_crew.config.loader import config_dir as _cfg_dir

        self._dir = config_dir or _cfg_dir()
        self._path = self._dir / _HOOKS_FILE
        self._hooks: dict[str, ScriptHook] = {}
        # Entries that cannot be deserialized must remain inert, but they still
        # belong to the user. Preserve their raw JSON values across later status
        # and CRUD writes so fail-soft loading does not become silent data loss.
        self._unparsed_hook_entries: list[object] = []
        # True while the hooks in the file are not the hooks in memory: the last
        # load could not read or represent the file, so ``self._hooks`` is empty
        # (or partial) rather than a copy of it. Saving that would replace every
        # hook the file holds, so ``_write_hooks_file`` refuses while it is set and
        # each mutation reloads first (``_atomic_mutation``).
        self._load_failed = False
        # Mutations are offloaded with asyncio.to_thread (the persistence takes a
        # file lock and fsyncs, which must not block the loop) rather than being
        # implicitly serialised on the single event-loop thread, so two of them can
        # genuinely interleave: A mutates, B mutates, B persists, then A persists a
        # snapshot taken BEFORE B's change and drops it. Re-entrant because the
        # persist path is called from inside the same held section.
        self._mutex = threading.RLock()
        # ``load=False`` is a snapshot its caller reads in (``persisted_hook_store``):
        # writing a fire's status back would put that snapshot over a newer save.
        self._persists_fire_status = load
        if load:
            self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            # Bytes: json.loads detects UTF-8 (BOM or not), UTF-16 and UTF-32.
            data = json.loads(self._path.read_bytes())
        except (ValueError, OSError) as exc:
            logger.warning("Failed to load hooks: %s", exc)
            self._load_failed = True
            return
        self._load_data(data)

    def _load_data(self, data: object) -> None:
        # Deserialize each hook independently: a single malformed entry (a
        # non-dict, or a dict `from_dict` cannot coerce) must not take down the
        # whole store and drop every OTHER hook the user has. `from_dict` is
        # already fail-soft (it normalizes junk fields), so a raise here would be
        # unexpected — but a foreign / hand-corrupted entry is possible, so keep
        # it inert and preserve its raw value for future rewrites.
        #
        # A malformed root or `hooks` collection cannot be represented by the
        # list-shaped store. Keep it inert so gateway startup remains available;
        # `_write_hooks_file` validates the locked, current bytes and refuses any
        # mutation rather than overwriting data the store cannot preserve.
        if not isinstance(data, dict):
            logger.warning("Failed to load hooks: root is not an object")
            self._load_failed = True
            return
        hooks_data = data.get("hooks", [])
        if not isinstance(hooks_data, list):
            logger.warning("Failed to load hooks: hooks collection is not a list")
            self._load_failed = True
            return

        for h in hooks_data:
            try:
                if not isinstance(h, dict):
                    raise TypeError("hook entry is not an object")
                # The full authoring vocabulary, not the fired subset: a hook
                # stored against a Kiro Agent trigger must survive a reload,
                # and the narrower set would quarantine it as unparseable.
                if h.get("event", HOOK_EVENT_USER_PROMPT_SUBMIT) not in HOOK_EVENTS_ALL:
                    # Name the row. The recovery for a row whose event left the
                    # vocabulary is to rename it by hand, and the operator cannot
                    # do that from "Skipping unparseable hook entry" alone. The
                    # value is from a hand-edited file, so it is sliced rather
                    # than logged whole.
                    raise ValueError(
                        f"hook entry {str(h.get('id'))[:64]!r} has an invalid event "
                        f"{str(h.get('event'))[:64]!r}"
                    )
                hook = ScriptHook.from_dict(h)
                # Loaded as written, so a save keeps the row; ``fire`` never runs it.
                if hook.matcher and not isinstance(hook.matcher, str):
                    logger.warning(
                        "Script hook %r has a matcher that is not text (%s); it does not "
                        "run, and as a PreToolUse hook it blocks every tool call",
                        str(h.get("id", ""))[:64],
                        type(hook.matcher).__name__,
                    )
                # Keep insertion inside the per-entry guard: a hand-edited ID
                # can be an unhashable list/dict even when from_dict succeeds.
                self._hooks[hook.id] = hook
            except Exception:
                logger.warning("Skipping unparseable hook entry", exc_info=True)
                self._unparsed_hook_entries.append(h)
                continue

    def _save(self) -> None:
        self._write_hooks_file(
            [
                *(h.to_dict() for h in self._hooks.values()),
                *self._unparsed_hook_entries,
            ]
        )

    def _write_hooks_file(self, hooks_data: Sequence[object]) -> None:
        """Write the ``hooks`` list while PRESERVING every other top-level key.

        ``hooks.json`` is shared: this store owns the ``hooks`` key, but the
        ``register_hook`` MCP tool stores webhook resume contexts as top-level
        keys (one per hook id) in the same file. Writing ``{"hooks": [...]}``
        wholesale erases all of them, so any script-hook create / update /
        toggle / delete would silently drop every pending webhook context. Merge
        instead of replace.

        An unreadable file ABORTS the write rather than proceeding with "no
        foreign keys". Continuing would leave the script hooks recoverable — but
        the foreign keys are not:
        a corrupt read means their contents are unknown, and writing the merged
        result would replace the file with only what this store happens to hold,
        permanently erasing every registered webhook context. Refusing leaves
        both sets on disk for an operator to repair. The caller sees
        :class:`webhooks.WebhookStoreUnreadable`.

        The read-merge-write runs under the SAME ``hooks.json.lock`` the other
        writers take, and lands via atomic replace. Merging without the lock
        still loses data, just through a narrower window: a ``register_hook``
        call that commits between this read and this write is erased by the
        stale snapshot.
        """
        self._dir.mkdir(parents=True, exist_ok=True)
        with webhooks.locked(self._path):
            if self._load_failed:
                # The in-memory hooks are not the file's: writing them would erase
                # every hook the failed load could not read.
                raise webhooks.WebhookStoreUnreadable(
                    f"{self._path.name} could not be loaded; refusing to overwrite it "
                    "and erase the hooks it holds"
                )
            data: dict = {}
            if self._path.exists():
                try:
                    loaded = json.loads(self._path.read_bytes())
                    if not isinstance(loaded, dict):
                        raise webhooks.WebhookStoreUnreadable(
                            f"{self._path.name} root is not an object; refusing to overwrite it"
                        )
                    if "hooks" in loaded and not isinstance(loaded["hooks"], list):
                        raise webhooks.WebhookStoreUnreadable(
                            f"{self._path.name} hooks collection is not a list; "
                            "refusing to overwrite it"
                        )
                    data = {k: v for k, v in loaded.items() if k != "hooks"}
                except webhooks.WebhookStoreUnreadable:
                    raise
                except (ValueError, OSError) as exc:
                    logger.warning("hooks.json unreadable, refusing to overwrite it: %s", exc)
                    raise webhooks.WebhookStoreUnreadable(
                        f"{self._path.name} is unreadable; refusing to overwrite it "
                        "and erase the registered webhook contexts"
                    ) from exc
            data["hooks"] = hooks_data
            webhooks.write_json_atomic(self._path, data)

    def list_all(self) -> list[ScriptHook]:
        return list(self._hooks.values())

    def get(self, hook_id: str) -> ScriptHook | None:
        return self._hooks.get(hook_id)

    @contextmanager
    def _atomic_mutation(self):
        """Undo the in-memory change if persistence fails.

        ``_save`` refuses to overwrite an unreadable ``hooks.json`` rather than
        erasing the webhook contexts kept in the same file, and the write itself
        can fail on a full or read-only disk. Every mutation below edits
        ``self._hooks`` first, so without this the process would keep serving a
        change that never reached disk — a hook toggled on would keep firing, a
        deleted one would keep existing — while the API reported 503.

        A deep copy is used because ``update`` and ``toggle`` mutate the stored
        ``ScriptHook`` in place; a shallow dict copy would share those objects and
        restore nothing. The set is small (tens of hooks), so the copy is cheap
        next to the fsync it guards.

        A store whose load failed reloads from disk first, so the mutation applies
        to the hooks the file actually holds; when the file still cannot be loaded
        the mutation raises :class:`webhooks.WebhookStoreUnreadable` before it
        changes anything. Callers hold ``self._mutex``.
        """
        if self._load_failed:
            self._hooks = {}
            self._unparsed_hook_entries = []
            self._load_failed = False
            try:
                self._load()
            except BaseException:
                self._load_failed = True
                raise
            if self._load_failed:
                raise webhooks.WebhookStoreUnreadable(
                    f"{self._path.name} could not be loaded; refusing to overwrite it "
                    "and erase the hooks it holds"
                )
        snapshot = copy.deepcopy(self._hooks)
        try:
            yield
        except BaseException:
            self._hooks = snapshot
            raise

    def create(self, data: dict, *, confirmed_folder: bool = False) -> ScriptHook:
        hook = ScriptHook.from_dict(data)
        if not hook.id:
            hook.id = str(uuid.uuid4())[:8]
        # A hook on an event no event fires is saved OFF unless the caller said
        # otherwise. Nothing runs it either way today, so this costs the author
        # nothing now -- and it is the whole activation contract for later: the
        # change that starts firing these events inherits hooks that are already
        # disabled, so it cannot silently run a shell command somebody wrote
        # months earlier and never reconfirmed. ``fire`` skips a disabled hook;
        # the Test endpoint does not read ``enabled``, so Test still works, which
        # is the only way one of these runs at all. The six still default OFF:
        # this side has no call site for them, so a row left at its default would
        # look armed while nothing here runs it. An explicit ``enabled: true`` is
        # honoured, because a Kiro Agent can already ask for them, so that consent
        # names a moment that exists.
        if "enabled" not in data and hook.event in HOOK_EVENTS_KAS_ONLY:
            hook.enabled = False
        # Enforce the SAME invariants `update` does, via the shared validator:
        # checking them only in `update` lets a direct/internal caller of `create`
        # bypass the command+skills invariant, event membership and timeout bounds,
        # persisting a hook the update path would reject and that later silently
        # fails to fire. `from_dict` clamps the timeout on the way
        # in, but validate against the ORIGINAL `data` so a caller that passed an
        # out-of-range timeout is told rather than having it silently clamped —
        # matching the API schema's reject-don't-clamp behavior. Raises
        # ValueError (mapped to HTTP 400 by the dashboard handler). The matcher is
        # read from `data` for the same reason as the timeout: `from_dict` drops one
        # stored against an event no event fires, which is right for a hand-edited
        # file and wrong for a caller who asked for it -- a POST carrying a matcher
        # must be told, not silently saved without the filter it named. So is the
        # mode: `from_dict` loads an unknown one as glob, and a caller who sent it
        # must be told rather than saved with a mode it did not ask for.
        validate_hook_fields(
            event=hook.event,
            timeout=data.get("timeout", hook.timeout),
            command=hook.command,
            skills=hook.skills,
            matcher=str(data.get("matcher", hook.matcher) or ""),
            matcher_mode=data.get("matcher_mode", hook.matcher_mode),
        )
        _apply_scope(hook, data, confirmed_folder=confirmed_folder)
        with self._mutex, self._atomic_mutation():
            self._hooks[hook.id] = hook
            self._save()
        return hook

    def update(self, hook_id: str, data: dict) -> ScriptHook | None:
        with self._mutex, self._atomic_mutation():
            hook = self._hooks.get(hook_id)
            if not hook:
                return None
            was_dormant = hook.event in HOOK_EVENTS_KAS_ONLY
            for k in ("name", "event", "matcher", "matcher_mode", "command", "timeout", "enabled"):
                if k in data:
                    setattr(hook, k, data[k])
            # The activation contract has to hold on BOTH write paths. `create`
            # stores a hook on one of the six switched off; without this, an edit
            # moving an ALREADY-ENABLED hook from a live event onto one of the six
            # kept it enabled, and the change that starts firing these events would
            # inherit exactly the pre-authorised command the contract exists to
            # prevent -- reached by an ordinary edit rather than anything exotic.
            #
            # Only on the TRANSITION into the set, and only when the caller did not
            # name `enabled`. A hook already on one of the six keeps whatever state
            # it has, so editing the command of one somebody deliberately switched
            # ON does not silently switch it off again -- the edit form always sends
            # `event`, so keying on presence rather than on the transition would do
            # exactly that.
            if (
                "event" in data
                and not was_dormant
                and hook.event in HOOK_EVENTS_KAS_ONLY
                and "enabled" not in data
            ):
                hook.enabled = False
            # A move onto one of the six also drops a matcher the caller did not
            # send. `from_dict` applies the same normalization on load, and its note
            # says why: `update` validates the MERGED fields, so a stored matcher
            # meeting the pairing refusal leaves a hook that cannot be edited -- or
            # even switched off -- without the caller also naming a field it never
            # touched, and the refusal names that field rather than anything the
            # request carried. A matcher present IN `data` still refuses, exactly as
            # `create` refuses one: a caller who asks for a filter these events
            # cannot use is told, not silently saved without it.
            if (
                "event" in data
                and "matcher" not in data
                and hook.matcher
                and hook.event in HOOK_EVENTS_KAS_ONLY
            ):
                logger.warning(
                    "hook %s moved onto %s; dropping its matcher (no event fires "
                    "this, so there is no payload to filter)",
                    hook.id,
                    hook.event,
                )
                hook.matcher = ""
            if "skills" in data:
                skills_raw = data["skills"]
                hook.skills = (
                    [str(s) for s in skills_raw if isinstance(s, str)]
                    if isinstance(skills_raw, list)
                    else []
                )
            # Validate the MERGED hook through the shared validator — the same
            # one `create` uses — so both write paths enforce one contract:
            # event membership, timeout bounds, the command+skills invariant and
            # its event pairing, and regex syntax. Validating post-merge (not the
            # request dict) is what catches a partial update that would otherwise
            # bypass a schema check keyed on the request — e.g. a matcher sent
            # without its matcher_mode, or skills added to a hook already on a
            # tool event. Raises ValueError (mapped to HTTP 400 by the handler).
            validate_hook_fields(
                event=hook.event,
                timeout=hook.timeout,
                command=hook.command,
                skills=hook.skills,
                matcher=hook.matcher,
                matcher_mode=hook.matcher_mode,
            )
            _apply_scope(hook, data)
            self._save()
        return hook

    def delete(
        self, hook_id: str, still: Callable[[ScriptHook], bool] | None = None
    ) -> bool | None:
        """Delete *hook_id*; ``False`` when no such hook.

        With *still*, the hook goes only while ``still(hook)`` holds, judged under the
        same lock as the delete; one that fails it stays, and ``None`` says so.
        """
        with self._mutex, self._atomic_mutation():
            if hook_id in self._hooks:
                if still is not None and not still(self._hooks[hook_id]):
                    return None
                del self._hooks[hook_id]
                self._save()
                return True
        return False

    def toggle(self, hook_id: str) -> ScriptHook | None:
        with self._mutex, self._atomic_mutation():
            hook = self._hooks.get(hook_id)
            if not hook:
                return None
            hook.enabled = not hook.enabled
            self._save()
        return hook

    async def fire(
        self,
        event: str,
        context: str = "",
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_response: dict | None = None,
        subagent_id: str | None = None,
        parent_session_key: str | None = None,
        agent_role: str | None = None,
        session_key: str | None = None,
        hook_continuation_count: int = 0,
        extra_hooks: Sequence[ScriptHook] = (),
        extra_hooks_cwd: str | None = None,
        extra_hooks_tool_names: Sequence[str] | None = None,
        tool_match_names: Sequence[str] | None = None,
        acp_session_id: str | None = None,
        session_model: str | None = None,
        replay: bool = False,
        request_id: str | None = None,
        approval_decision: str | None = None,
        extra_hooks_tool_response: dict | None = None,
        extra_hooks_tool_id: str | None = None,
        turn_transcript: list[dict] | None = None,
    ) -> list[ScriptHookResult]:
        """Fire all enabled hooks matching the given event. Returns results.

        ``request_id`` and ``approval_decision`` belong to the two notify-only approval
        events: both carry ``request_id`` (with ``session_key`` it names the
        prompt), and ``ApprovalDecided`` also carries it as ``decision``.

        ``extra_hooks`` run after the stored ones, through the same matcher, gate
        and spawn, and are never persisted: they belong to the caller (an agent
        spec's own ``hooks`` on a backend that cannot run them, see
        :mod:`kiro_crew.agent_sdk.spec_hooks`), not to this store. They run in
        ``extra_hooks_cwd`` -- the session's workspace, where the harness that
        would otherwise run them runs them -- and their payload's ``cwd`` says so.
        On AgentSpawn and UserPromptSubmit, whose output goes into the prompt, an
        extra hook whose command is a stored hook's, or for an agent spec's own hook the
        Windows ``cmd.exe`` form a spec is written with (``_spec_hook_script``), where that
        stored hook already
        exited 0 with output in this fire, is skipped, so a script that
        is both is not injected twice. Every other event still runs both copies.
        ``tool_match_names``, when given, are every name the call is known by (its
        title, its canonical tool name, its ``@server/tool`` form); a tool matcher
        then matches when it matches any of them. ``tool_name`` stays what the
        payload says.

        For PreToolUse/PostToolUse, matcher filters by tool name. When
        ``extra_hooks_tool_names`` is given, an extra hook's tool matcher is
        compared with those names instead: the tool's identity in the vocabulary
        the extra hooks were written in, which ``tool_name`` (the call's title)
        does not carry. It matches when any name does, and an empty sequence
        leaves only an unscoped (``*``) extra hook matching. The first name is
        also the ``tool_name`` a ``~/.kiro/hooks`` file hook's stdin reports. An
        agent spec's own hook reads kiro-cli's field names instead
        (:func:`kiro_crew.agent_sdk.spec_hooks.kiro_cli_hook_payload`). A
        standalone hook file's regex tool matcher is tested against
        ``extra_hooks_tool_id``, the KAS tool id stated for the call, alone.
        For AgentSpawn/UserPromptSubmit/Stop, all hooks for that event fire.

        Optional ``subagent_id``, ``parent_session_key``, and ``agent_role`` are
        emitted into the hook_event payload so hook scripts can attribute tool
        calls to the specific agent/session that fired them. They describe a
        SPAWNED subagent: ``subagent_id`` is its id and ``parent_session_key`` is
        the session that spawned it. Parent contexts (dashboard chat, generic LLM
        helpers) leave them as ``None`` — a hook may read a present
        ``parent_session_key`` as "this event came from a subagent".

        ``session_key`` is the firing session's OWN key (``dashboard:<slot>``,
        a channel session key, …), emitted as ``session_key`` whenever the caller
        knows it, on top-level and subagent events alike. It is the field for
        per-session attribution; before it existed the dashboard runner reused
        ``parent_session_key`` for that, which made every composer turn look like
        a subagent to a hook keyed on the field's documented meaning.

        ``acp_session_id`` is the firing session's ACP session id. Only the
        ``extra_hooks`` get it, as ``KIRO_SESSION_ID`` in their env and both
        ``session_id`` (kiro-cli's own key) and ``acp_session_id`` on their
        stdin: they are the spec hooks kiro-cli would
        run with ``KIRO_SESSION_ID`` set. The stored hooks never had it on any
        backend, so they still do not.

        ``session_model`` is the model the firing session runs on. Every hook
        this fire runs, stored or extra, gets it as ``KIROCREW_SESSION_MODEL``.

        ``replay`` marks a ``UserPromptSubmit`` for a prompt the caller sends
        again, unchanged, after the prompt hooks already ran for an earlier
        attempt of it: every hook this fire runs, stored or extra, then gets
        ``"replay": true`` on its stdin, so a hook can tell the re-send from a new
        prompt. Off, and on any other event, the key is absent.

        ``extra_hooks_tool_response`` is the ``tool_response`` the ``extra_hooks`` get
        in place of the cut one (:func:`kiro_crew.hook_output.spec_hook_output`), since
        kiro-cli hands the hooks it runs the whole result; the stored hooks keep the cut.

        For the Stop event, the full ``context`` (the final assistant segment) is
        used for matcher evaluation and echoed to stdin as ``assistant_text``;
        only the ``KIROCREW_HOOK_CONTEXT`` env var is length-capped downstream in
        ``run_script_hook`` (ARG_MAX safety), so a hook keying on the tail of the
        segment reads it from stdin JSON rather than the truncated env var.
        ``turn_transcript``, when given, goes on a Stop's stdin as is: the turn's
        text and tool calls in order, which the caller has already redacted.
        """
        results = []
        # Build base hook event (Kiro CLI format)
        hook_event: dict = {"hook_event_name": event, "cwd": os.getcwd()}
        if event == HOOK_EVENT_USER_PROMPT_SUBMIT:
            if context:
                hook_event["prompt"] = context
            if replay:
                hook_event["replay"] = True
        elif event == HOOK_EVENT_STOP:
            # Echo the final assistant segment to stdin so a hook keying on the
            # tail — e.g. the harness [OPTIONS:] line, past the env var's cap —
            # reads the whole thing here rather than the truncated env var.
            # Unconditional (even when "") so an empty/no-output Stop turn still
            # carries the key and a hook that always reads it never KeyErrors.
            hook_event["assistant_text"] = context
            # Advisory self-limiting signals: hook_continuation_count is the depth
            # of the current unbroken continuation run (0 on a normal turn), and
            # stop_hook_active is its boolean shorthand (count > 0). Kiro's Stop
            # contract defines no cap and neither field, so these are additive: a
            # hook may self-limit, diagnose, or surface the count to the model,
            # while a real gate hook checks its own condition and ignores them.
            # Stamped unconditionally so the keys are always present.
            hook_event["hook_continuation_count"] = hook_continuation_count
            hook_event["stop_hook_active"] = hook_continuation_count > 0
            if turn_transcript is not None:
                hook_event["turn_transcript"] = turn_transcript
        if tool_name:
            hook_event["tool_name"] = tool_name
        if tool_input is not None:
            hook_event["tool_input"] = tool_input
        if tool_response is not None:
            hook_event["tool_response"] = tool_response
        if subagent_id:
            hook_event["subagent_id"] = subagent_id
        if parent_session_key:
            hook_event["parent_session_key"] = parent_session_key
        if agent_role:
            hook_event["agent_role"] = agent_role
        if session_key:
            hook_event["session_key"] = session_key
        if event in HOOK_EVENTS_APPROVAL:
            hook_event["request_id"] = request_id or ""
            if event == HOOK_EVENT_APPROVAL_DECIDED:
                hook_event["decision"] = approval_decision or ""

        extra_ids = {id(h) for h in extra_hooks}
        # The extra hooks' own payload: their workspace as ``cwd``, and on a tool
        # event the tool named in their vocabulary rather than the call's title.
        extra_event = dict(hook_event)
        if extra_hooks_cwd:
            extra_event["cwd"] = extra_hooks_cwd
        if extra_hooks_tool_names:
            extra_event["tool_name"] = extra_hooks_tool_names[0]
        if extra_hooks_tool_response is not None:
            extra_event["tool_response"] = extra_hooks_tool_response
        stored_run: dict[str, str] = {}
        if session_model:
            stored_run["session_model"] = session_model
        extra_run = dict(stored_run)
        if extra_hooks_cwd:
            extra_run["cwd"] = extra_hooks_cwd
        if acp_session_id:
            # ``session_id`` is the key kiro-cli's own hook payload uses;
            # ``acp_session_id`` stays for hooks that already read that key.
            extra_event["session_id"] = acp_session_id
            extra_event["acp_session_id"] = acp_session_id
            extra_run["acp_session_id"] = acp_session_id
        # An agent spec's own hook was written for kiro-cli, so it reads kiro-cli's
        # field names. A ``~/.kiro/hooks`` file hook (``user_file``) was written for
        # KAS, whose names are the ones above, and keeps them.
        spec_event = extra_event
        if extra_hooks:
            # circular import: spec_hooks imports kiro_crew.hooks at load time.
            from kiro_crew.agent_sdk.spec_hooks import kiro_cli_hook_payload

            spec_event = kiro_cli_hook_payload(extra_event, event, extra_hooks_tool_names)
        # Only a hook that passes its matcher changes the status bookkeeping
        # (last_run / run_count / last_status). A fire that matched nothing has
        # nothing to record, so it must not rewrite hooks.json: that rewrite ran
        # on EVERY tool call and turn, hook or not. An agent spec hook
        # (``extra_hooks``) is never written to the file, so only a stored hook
        # that matched marks the fire for a write.
        touched = False
        from kiro_crew.hook_fire_timing import (
            CURRENT_FIRE_TIMING,
            EventFireTiming,
            HookFireTiming,
            hook_persist_executor,
        )

        event_timing = EventFireTiming(event)
        # Stored commands whose output this fire injects into the prompt. An extra
        # hook with one of them is the same script registered twice. On the other
        # events each copy gets other input, and its result can block or start a turn.
        injected: set[str] = set()
        prompt_event = event in (HOOK_EVENT_AGENT_SPAWN, HOOK_EVENT_USER_PROMPT_SUBMIT)
        # circular import: agent imports hooks, which runs this module at load time.
        from kiro_crew.agent import _spec_hook_script

        # Call time: an owner imports project modules only for type checking.
        from kiro_crew.hook_scope import in_scope, is_scoped, scope_key, scope_of

        # One decision per fire, from the session the call runs under; never from
        # the tool call's arguments.
        caller = scope_key(
            session_key, subagent_id=subagent_id, parent_session_key=parent_session_key
        )
        caller_scope: tuple[str, str] | None = None
        try:
            for hook in [*self._hooks.values(), *extra_hooks]:
                if not hook.enabled or hook.event != event:
                    continue
                if is_scoped(hook):
                    if caller_scope is None:
                        # Off the loop: naming the caller's bot reads the config.
                        caller_scope = await asyncio.to_thread(scope_of, caller)
                    if not in_scope(hook, caller_scope, caller):
                        continue
                if id(hook) in extra_ids and injected:
                    duplicate = hook.command in injected
                    if not duplicate and hook.spec_origin in ("user", "project"):
                        # Off the loop: the read-back stats the script, maybe on a mapped drive.
                        script = await asyncio.to_thread(_spec_hook_script, hook.command)
                        duplicate = script in injected
                    if duplicate:
                        logger.debug("Hook %s (%s): already ran as a stored hook", hook.id, event)
                        continue
                timing = HookFireTiming(hook.name or hook.id, event)
                # Matcher filtering: for tool hooks, match tool name; for others, match context
                if hook.matcher:
                    if not isinstance(hook.matcher, str):
                        # A hand-edited list or number cannot be matched, and running the
                        # hook anyway would widen it to every call. A PreToolUse hook is
                        # a gate, and a gate with no verdict blocks.
                        if event == HOOK_EVENT_PRE_TOOL_USE:
                            error = (
                                f"hook {str(hook.id)[:64]!r} has a matcher that is not text "
                                f"({type(hook.matcher).__name__}); fix it in hooks.json"
                            )
                            results.append(ScriptHookResult(hook.id, hook.name, event, error=error))
                        continue
                    tool_events = (HOOK_EVENT_PRE_TOOL_USE, HOOK_EVENT_POST_TOOL_USE)
                    if event in tool_events or event in HOOK_EVENTS_APPROVAL:
                        if (
                            id(hook) in extra_ids
                            and getattr(hook, "matcher_mode", "glob") == "regex"
                        ):
                            # A hook file's regex tool matcher (``^(?!...)``) meets the
                            # one tool id KAS states, as the engine tests it, in a bounded
                            # child off the loop. With no id a PreToolUse hook runs (its
                            # exit code decides) and a PostToolUse one does not. A
                            # Hooks-page hook's matcher is a glob whatever its mode.
                            matched = (
                                await timing.hop(
                                    "matcher",
                                    _hook_tool_regex_matches,
                                    hook.matcher,
                                    extra_hooks_tool_id,
                                )
                                if extra_hooks_tool_id
                                else event == HOOK_EVENT_PRE_TOOL_USE
                            )
                            if not matched:
                                timing.warn_if_slow(logger)
                                continue
                        elif extra_hooks_tool_names is not None and id(hook) in extra_ids:
                            if hook.matcher != "*" and not any(
                                _hook_tool_matches(hook.matcher, name)
                                for name in extra_hooks_tool_names
                            ):
                                continue
                        elif not any(
                            _hook_tool_matches(hook.matcher, name)
                            for name in (tool_match_names or (tool_name,))
                        ):
                            continue
                    else:
                        # An empty text (a Stop turn ending on a tool call) is still
                        # matched, so only a matcher that meets "" (``*``) runs on it.
                        # Offload to a thread: regex mode spawns a bounded subprocess
                        # (_bounded_pattern_search), which must not block the event loop.
                        matched = await timing.hop(
                            "matcher", _context_matches, hook.matcher, hook.matcher_mode, context
                        )
                        if not matched:
                            timing.warn_if_slow(logger)
                            continue
                if id(hook) not in extra_ids:
                    touched = True
                # A skills-only hook injects a skill-loading directive without a subprocess,
                # only on UserPromptSubmit/AgentSpawn, where that text has a consumer.
                if (
                    hook.skills
                    and not hook.command
                    and event
                    in (
                        HOOK_EVENT_USER_PROMPT_SUBMIT,
                        HOOK_EVENT_AGENT_SPAWN,
                    )
                ):
                    # The same governance gates as a command hook, so omitting the command
                    # cannot bypass a disabled capabilities.script_hooks.
                    sk = parent_session_key or session_key or ""
                    import kiro_crew.hook_event_governance as heg

                    owner = heg.hook_agent(hook)
                    orig = await timing.hop("gov_origin", heg.hook_origin, hook)
                    # Off the event loop, as in run_script_hook: the scope lookup can walk
                    # the governance profile store. One snapshot for all three checks.
                    decision = heg.HookDecision()
                    gov_denied = await timing.hop(
                        "gov_capability",
                        decision.ask,
                        _script_hooks_capability_denied,
                        sk,
                        owner,
                        orig,
                    )
                    if not gov_denied:
                        gov_denied = await timing.hop(
                            "gov_event", decision.ask, heg.event_refusal, sk, event, owner, orig
                        )
                    if not gov_denied:
                        gov_denied = await timing.hop(
                            "gov_hook", decision.ask, heg.hook_refusal, sk, hook, None, owner, orig
                        )
                    if gov_denied:
                        hook.last_run = time.time()
                        hook.last_status = "blocked"
                        hook.last_error = f"Blocked by governance: {gov_denied}"
                        hook.run_count += 1
                        _audit_governance_hook_decision(
                            sk,
                            f"skills_only_hook:{hook.name or hook.id}",
                            "denied",
                            gov_denied,
                            owner,
                        )
                        logger.info(
                            "Hook %s (%s): skills-only blocked by governance: %s",
                            hook.name,
                            event,
                            gov_denied,
                        )
                        timing.warn_if_slow(logger)
                        event_timing.add(timing)
                        continue
                    # Audit the allow decision before proceeding.
                    _audit_governance_hook_decision(
                        sk,
                        f"skills_only_hook:{hook.name or hook.id}",
                        "allowed",
                        "skills-only hook permitted",
                        owner,
                    )
                    from kiro_crew.skill_package_key import split_package_key

                    skills_directive = " ".join(
                        f"${split_package_key(s.rpartition('/')[2])[1]}" for s in hook.skills
                    )
                    hook.last_run = time.time()
                    hook.last_status = "ok"
                    hook.last_error = ""
                    hook.run_count += 1
                    result = ScriptHookResult(
                        hook_id=hook.id,
                        hook_name=hook.name,
                        event=hook.event,
                        stdout=f"Load skills: {skills_directive}",
                        exit_code=0,
                        duration_ms=0,
                    )
                    results.append(result)
                    logger.info(
                        "Hook %s (%s): skills-only injection (%d skills)",
                        hook.name,
                        event,
                        len(hook.skills),
                    )
                    timing.warn_if_slow(logger)
                    event_timing.add(timing)
                    continue
                timing_token = CURRENT_FIRE_TIMING.set(timing)
                try:
                    if id(hook) in extra_ids:
                        payload = (
                            spec_event if hook.spec_origin in ("user", "project") else extra_event
                        )
                        result = await run_script_hook(hook, context, payload, **extra_run)
                        result.from_spec = bool(hook.spec_origin)
                    else:
                        result = await run_script_hook(hook, context, hook_event, **stored_run)
                        if prompt_event and result.exit_code == 0 and result.stdout:
                            injected.add(result.command)
                finally:
                    CURRENT_FIRE_TIMING.reset(timing_token)
                    # Also on cancellation: a turn torn down mid-fire is the slow case.
                    timing.warn_if_slow(logger)
                    event_timing.add(timing)
                results.append(result)
                if result.exit_code not in (0, 2):
                    # The one WARNING for a failed hook, whichever caller fired it, so
                    # a caller that only reads exit-0 stdout cannot leave it unlogged.
                    logger.warning(
                        "Hook %s (%s) failed: %s", hook.name, event, result.failure_detail
                    )
                else:
                    # Exit 0 is the routine case (a PostToolUse hook fires after every
                    # tool call it matches), so it is DEBUG; the SEL still records each
                    # fire's governance decision. A block (exit 2) stays INFO.
                    log = logger.debug if result.exit_code == 0 else logger.info
                    log(
                        "Hook %s (%s): %s in %dms (exit=%d)",
                        hook.name,
                        event,
                        hook.last_status,
                        result.duration_ms,
                        result.exit_code,
                    )
            # Snapshot inside the worker under the mutex: a snapshot taken on the event
            # loop leaves a window for a concurrent CRUD mutation before the write.
            # On its own pool, so saves stalled on the data home never hold the
            # workers other hooks' governance checks run on.
            if touched and self._persists_fire_status:
                persist_timing = HookFireTiming("hook status write", event)
                await persist_timing.hop(
                    "persist", self._persist_current, executor=hook_persist_executor()
                )
                persist_timing.warn_if_slow(logger)
        finally:
            event_timing.warn_if_slow(logger)
        return results

    def _persist_current(self) -> None:
        """Persist the live hook set, serialised against CRUD mutations.

        This path only records status bookkeeping after a fire; the hook set
        itself is unchanged. `_save` refuses to write over an unreadable
        `hooks.json` so it cannot destroy the webhook contexts sharing that
        file, but that refusal must not propagate here: `fire()` is awaited
        from the PRE_TOOL_USE path, which turns an exception into a rejected
        tool call, so a corrupt file would block every tool call in dashboard
        chat until an operator repaired it. Log and continue instead. The CRUD
        paths keep failing loud, where losing the write does change the hook set.
        """
        with self._mutex:
            try:
                self._save()
            except (webhooks.WebhookStoreUnreadable, OSError) as exc:
                logger.warning(
                    "Could not persist hook status bookkeeping: %s. "
                    "Hook execution continues; %s needs repair before "
                    "hook edits can be saved.",
                    exc,
                    self._path,
                )

    def _save_snapshot(self, hooks_data: list[dict]) -> None:
        """Thread-safe save using pre-captured hook snapshot."""
        with self._mutex:
            self._write_hooks_file([*hooks_data, *self._unparsed_hook_entries])
