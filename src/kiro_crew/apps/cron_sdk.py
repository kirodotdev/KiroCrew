"""Cron SDK — app-scoped cron job management.

Wraps CronService with ownership enforcement so apps can only manage
their own cron jobs. Jobs are tagged with ``created_by = "app:{app_name}"``
for filtering and permission checks.

Concurrency safety & the sync/async contract
---------------------------------------------
The public mutation API — ``add_job`` / ``remove_job`` / ``update_job`` /
``remove_all`` — is **synchronous**, preserving the contract third-party App
Kit apps are written against (making them ``async def`` without a shim would
turn ``ctx.cron.add_job(...)`` into an un-awaited coroutine that never runs).
Each has an
``*_async`` sibling (``add_job_async`` / ``remove_job_async`` /
``update_job_async`` / ``remove_all_async``) for callers already on the gateway
event loop.

* **Sync methods never run on the loop.** ``_run_sync_mutator`` runs the
  blocking ``CronService`` mutator INLINE when there is no running event loop on
  the current thread (the genuinely loop-less contexts: CLI, MCP server process,
  a worker thread). When a loop IS running — an app calling the synchronous
  ``ctx.cron.*`` SDK from an on-loop ``on_startup`` hook or route handler — the
  call is REFUSED with ``CronSyncOnLoopError`` naming the ``*_async`` sibling.
  Offloading to a worker thread is not viable: the caller still has to
  block on the worker's result, so the loop stays parked for the bounded lock
  window and the whole gateway (chat, timers, heartbeats) stalls with it. Inline
  is not an option either — ``CronService._file_lock``'s structural guard
  rejects a store-lock acquisition on a thread with a live loop. On-loop sync
  callers must use ``*_async``. No in-tree caller is affected; ``bridges_crons.py``
  and ``hooks_integration.py`` use the async variants exclusively.
* ``remove_all`` removes every owned job in ONE atomic
  ``CronService.remove_jobs_by_owner`` transaction (not a per-id loop, and not
  a cache-only id snapshot): the owned set is SELECTED inside the same
  ``_file_lock`` transaction that removes it, against the freshly-reloaded
  on-disk state, so a job this app created in another process since the last
  cache refresh is still seen and removed — closing the cross-process window
  where uninstall could delete the app while leaving an ENABLED owned cron
  orphaned. A contended store removes them all or none and raises
  ``CronStoreBusy`` — never a partial state that leaves some app jobs orphaned
  and still ENABLED. ``CronStoreBusy`` propagates so cleanup failure is
  reported, not masked as 0.
* CronService uses atomic_write (write-to-tmp + os.replace) for persistence;
  cross-process safety is handled by its ``fcntl.flock`` store lock.
* Timer (re)arming after a mutation is owned by CronService itself (via
  ``_arm_timer`` / ``call_soon_threadsafe``): no caller has to drain an arm.
* If a cron job is executing when ``remove_all_async()`` or ``remove_job_async()``
  removes it, that run is ended and delivers nothing. The synchronous
  ``remove_all()`` and ``remove_job()`` run off the gateway loop and leave a run in
  flight to finish; it is not scheduled again.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, TypeVar

from kiro_crew.cron_script import resolve_script_path
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class CronSyncOnLoopError(RuntimeError):
    """Raised when a synchronous ``CronSDK`` mutator is called on a running
    event loop, where it could only complete by parking that loop.

    Carries the name of the ``*_async`` sibling to call instead. Distinct from
    ``CronLoopSafetyError`` (which the store lock raises): this one is refused
    at the SDK boundary before any lock is attempted.
    """


def _run_sync_mutator(
    fn: Callable[..., _T], *args: Any, _api: str = "", **kwargs: Any
) -> _T:
    """Invoke a blocking ``CronService`` sync mutator, or REFUSE if the caller
    is on a running event loop.

    * No running loop (CLI / MCP process / worker thread) → run ``fn`` inline.
      This is the intended synchronous path and the published SDK contract.
    * A running loop on this thread → raise ``CronSyncOnLoopError``.

    Why refuse rather than offload: handing ``fn`` to a worker thread moves the
    ``_file_lock`` acquisition off the loop thread, but the caller still has to
    block on the worker's result — so the loop stays parked for the whole
    bounded lock window (up to ``_LOCK_TIMEOUT_SECS``), freezing every other
    gateway task (chat, timers, heartbeats). Relocating the lock does not
    unblock the loop. Nor can the mutator run inline on the loop: CronService's
    structural guard (``CronLoopSafetyError``) rejects a store-lock acquisition
    on a thread with a live loop. There is no correct synchronous on-loop
    answer, so the SDK fails fast and names the ``*_async`` sibling instead of
    silently trading an app's convenience for a gateway-wide stall.

    The refusal is deterministic and immediate — an app author hits it on the
    first run of an on-loop call site, not under production lock contention.
    """
    _refuse_sync_on_loop(_api or getattr(fn, "__name__", "this method"))
    return fn(*args, **kwargs)  # loop-less — the intended synchronous path


def _refuse_sync_on_loop(api: str) -> None:
    """Raise ``CronSyncOnLoopError`` when this thread has a running event loop.

    Extracted rather than copied so the refusal has ONE spelling. Two sites need
    it and they must agree: :func:`_run_sync_mutator`, which guards the store
    mutation itself, and the synchronous ``add_job``, which must refuse BEFORE it
    vets. A second hand-written copy of the predicate is how the two drift.

    The earlier ordering refused only at the mutator, so an on-loop caller paid
    the vet's filesystem work first -- a stat, a body read for the content scan,
    and on the first call for that SDK instance a walk of the builtin manifest
    sources -- and got the refusal afterwards. The refusal is supposed to be the
    cheap, immediate answer an app author hits on their first on-loop call, so
    doing disk work on the loop before producing it defeats the point of failing
    fast. Refusing first costs nothing on the off-loop path, which is the only
    path that goes on to do the work.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return  # loop-less — the caller may proceed on its own thread
    raise CronSyncOnLoopError(
        f"CronSDK.{api}() is synchronous and cannot be called from a running "
        f"event loop: it would park the loop for the bounded cron-store lock "
        f"window and stall the whole gateway. Await CronSDK.{api}_async() "
        f"instead (same arguments and return value). Synchronous ctx.cron.* "
        f"calls remain supported off-loop (CLI, MCP process, worker thread)."
    )


#: Prefix the host writes into a cron job's ``created_by`` to mark the job as
#: owned by an installed app, rather than by a person.
#:
#: ``created_by`` is shared with a human creator's Slack user ID, so the prefix
#: is what separates the two readings. An app never supplies the value --
#: :class:`CronSDK` stamps it from the app name the host resolved -- so an app
#: can neither claim another app's jobs nor disguise its own as a person's.
APP_OWNER_PREFIX = "app:"


def owner_tag(app_name: str) -> str:
    """The ``created_by`` value marking a cron job as owned by *app_name*."""
    return f"{APP_OWNER_PREFIX}{app_name}"


def app_owner_name(created_by: str | None) -> str:
    """The app owning a job with this ``created_by``, or ``""`` if not app-owned.

    Returning the empty string rather than ``None`` for "not an app" keeps the
    result usable in a boolean test without the caller distinguishing an absent
    field from a person-owned one: both mean the same thing here.

    A bare ``"app:"`` names no app and is rejected. It is reachable: the stamp
    is built from a resolved app name, and an empty name would otherwise yield
    an empty key that matches no app while still reading as app-owned.
    """
    value = created_by or ""
    if not value.startswith(APP_OWNER_PREFIX):
        return ""
    return value[len(APP_OWNER_PREFIX) :]


class CronSDK:
    """App-scoped cron job management."""

    def __init__(self, app_name: str, cron_service: Any) -> None:
        self._app_name = app_name
        self._bundle_root: Path | None = None
        self._bundle_root_cached = False
        self._cron = cron_service
        self._owner_prefix = owner_tag(app_name)
        # The manifest bridge's own instance sets a list here to receive each job
        # :meth:`remove_all_async` removes, as the store held it under the removal's
        # lock; an app's ``ctx.cron`` leaves it None.
        self._removed_rows: list[Any] | None = None

    @property
    def app_name(self) -> str:
        return self._app_name

    # ── Shared vetting (deny-by-default, before any job is built) ──

    def _app_bundle_root(self) -> Path | None:
        """This app's own tree, the base a relative ``script`` spec resolves against.

        Derived ONLY from ``self._app_name``, which this SDK instance was
        constructed with and no caller can change. That is a security boundary,
        not a convenience: ``ctx.cron`` hands a ``CronSDK`` to every app holding
        the ``cron`` permission, and the resolved root is what
        :func:`resolve_script_path` confines the script to before it is persisted
        for the launcher to execute. A root taken from a method keyword would let
        one app name a root of its choosing and get a ``.py`` under it executed,
        which is the cross-bundle confinement bypass the root exists to prevent.

        Chosen the same way ``apps.bridges._registration_source`` chooses it: a
        shipped builtin's bundle is its IMMUTABLE package directory, so a mutable
        installed directory borrowing a builtin's name cannot supply the script;
        everything else uses the installed snapshot. Imports are function-local,
        matching the ``mcp_cron`` imports below, because ``bridges`` imports this
        module and a module-level edge back into the apps package would close a
        cycle.

        BLOCKING on its first call: ``shipped_builtin_app_root`` WALKS the builtin
        manifest sources (``iterdir``, then ``resolve`` + ``read_text`` +
        ``json.loads`` per entry). MEMOISED per instance so a registrar looping
        over an app's jobs pays that walk once, not once per job, and the async
        mutators run the vet that reaches it inside ``asyncio.to_thread`` so the
        walk never lands on the gateway event loop.

        Returns ``None`` when the root cannot be determined, which leaves
        :func:`resolve_script_path` on its context-free behaviour rather than
        inventing a base directory.
        """
        if self._bundle_root_cached:
            return self._bundle_root
        try:
            from kiro_crew.apps.execution import shipped_builtin_app_root
            from kiro_crew.apps.manager import app_dir

            shipped = shipped_builtin_app_root(self._app_name)
            self._bundle_root = shipped if shipped is not None else app_dir(self._app_name)
        except Exception:  # noqa: BLE001 — an undeterminable root must not deny the job
            self._bundle_root = None
        self._bundle_root_cached = True
        return self._bundle_root

    def _vet_command_script(self, name: str, command: str, script: str) -> str:
        """Vet ``command`` / ``script`` BEFORE a job is created (deny-by-default).

        Returns the ``script`` spec to PERSIST: unchanged when empty, otherwise
        the resolved absolute ``"<path>.py:<func>"``. Callers store the returned
        value, because every later consumer re-resolves ``job.script`` holding
        no app context — the fire-time governance gate, the launcher, the
        dashboard source endpoint — and a relative spec on the record would be
        re-resolved against THEIR process CWD.

        A rejected payload never lands in the cron service's in-memory state.
        Safe even if a future caller reaches a mutator without the upstream
        ``bridges_crons.py`` vetting; legitimate callers (which already vet and skip
        bad entries) are unaffected. command/script are NOT executed here — at
        fire time the gateway routes them through the OS-level sandbox
        (``cron_script.run_command_sandboxed`` / ``run_script_sandboxed``). The
        ``mcp_cron`` vetting imports are lazy to avoid the
        ``mcp_cron -> security -> ... -> bridges -> cron_sdk`` import cycle.
        BLOCKING, and it always was: it stats the script, reads its body for the
        content scan, and on its first call for this instance walks the builtin
        manifest sources to find the bundle. So it runs either on a thread the
        caller already owns -- the sync ``add_job`` path, which calls
        ``_refuse_sync_on_loop`` BEFORE reaching here, so an on-loop caller is
        turned away without paying any of this -- or inside ``asyncio.to_thread``,
        which is how both async mutators call it. An earlier revision named
        ``_run_sync_mutator`` as the guard for the sync path; that refusal is real
        but lands AFTER this function, so it did not keep the work off the loop. The
        bundle root is NOT a parameter: it is derived from ``self._app_name``
        alone, because a caller-chosen root would be a confinement bypass (see
        :meth:`_app_bundle_root`).

        Raises ``ValueError`` on rejection (SEL-audited).
        """
        if command:
            from kiro_crew.mcp_cron import _command_cron_platform_refusal, _vet_shell_command

            err = _vet_shell_command(command) or _command_cron_platform_refusal()
            if err:
                sel().log_api_access(
                    caller="cron_sdk",
                    operation="cron_command_vetted",
                    outcome="denied",
                    resources=f"app={self._owner_prefix} cron={name}",
                    error=err,
                )
                raise ValueError(f"cron command rejected: {err}")
            sel().log_api_access(
                caller="cron_sdk",
                operation="cron_command_vetted",
                outcome="allowed",
                resources=f"app={self._owner_prefix} cron={name}",
            )
        if script:
            from kiro_crew.mcp_cron import _vet_script_file

            # resolve_script_path rejects a missing or sensitive file, and any
            # path outside ~/.kiro/crew/crons/ or this app's own bundle, by
            # raising. Emit a SEL denied audit on that path too, mirroring
            # bridges_crons.py, so every denial is audited. `app_root` is what makes a
            # bundle-relative spec ("job.py:run", the only spelling an app can
            # write without knowing the install location) resolve next to the
            # app instead of against the gateway process's CWD.
            try:
                file_path, func_name = resolve_script_path(script, app_root=self._app_bundle_root())
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                sel().log_api_access(
                    caller="cron_sdk",
                    operation="cron_script_vetted",
                    outcome="denied",
                    resources=f"app={self._owner_prefix} cron={name}",
                    error=str(exc),
                )
                raise ValueError(f"cron script rejected: {exc}") from exc
            err = _vet_script_file(file_path)
            if err:
                sel().log_api_access(
                    caller="cron_sdk",
                    operation="cron_script_vetted",
                    outcome="denied",
                    resources=f"app={self._owner_prefix} cron={name}",
                    error=err,
                )
                raise ValueError(f"cron script rejected: {err}")
            sel().log_api_access(
                caller="cron_sdk",
                operation="cron_script_vetted",
                outcome="allowed",
                resources=f"app={self._owner_prefix} cron={name}",
            )
            return f"{file_path}:{func_name}"
        return script

    def _vet_agent(
        self,
        name: str,
        agent: str,
        agent_sequence: list[str] | None,
        command: str,
        script: str,
    ) -> None:
        """Refuse a job that starts a model turn and names none of the app's agents.

        Such a job would run on the owner's default agent, with every tool the owner
        has (``cron_service.identity.app_schedule_lacks_agent``). Raises
        ``ValueError`` (SEL-audited) before anything is stored. In memory only.
        """
        from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT, app_schedule_lacks_agent

        if app_schedule_lacks_agent(
            agent or "", "", agent_sequence=agent_sequence, command=command, script=script
        ):
            sel().log_api_access(
                caller="cron_sdk",
                operation="cron_agent_vetted",
                outcome="denied",
                resources=f"app={self._owner_prefix} cron={name}",
                error=APP_JOB_NEEDS_AGENT,
            )
            raise ValueError(APP_JOB_NEEDS_AGENT)

    def _vet_update_agent(self, job_id: str, kwargs: dict[str, Any]) -> None:
        """The :meth:`_vet_agent` rule for an update that changes ``agent_id``."""
        if "agent_id" not in kwargs:
            return
        from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT, app_update_lacks_agent

        job = self._find_owned_job(job_id)
        if job is not None and app_update_lacks_agent(job, str(kwargs["agent_id"] or "")):
            sel().log_api_access(
                caller="cron_sdk",
                operation="cron_agent_vetted",
                outcome="denied",
                resources=f"app={self._owner_prefix} job={job_id}",
                error=APP_JOB_NEEDS_AGENT,
            )
            raise ValueError(APP_JOB_NEEDS_AGENT)

    def _add_job_kwargs(
        self,
        name: str,
        message: str,
        *,
        every_secs: int | None,
        cron_expr: str | None,
        agent: str,
        command: str,
        script: str,
        agent_sequence: list[str] | None,
        env: dict[str, str] | None,
        persistent_session: bool,
        silent: bool,
        enabled: bool,
        timezone: str,
        skip_dates: list[str] | None,
        approval_mode: str,
        timeout_secs: int,
        timeout: int,
        strict_schedule: bool = False,
        folder_id: str = "",
        app_manifest_digest: str = "",
        auto_pause_after_failures: int | None = None,
        alert_after_failures: int | None = None,
        hook: str = "",
    ) -> dict[str, Any]:
        """Build the kwargs common to the sync/async ``CronService.add_job``.

        Threads every field so the job is persisted FULLY-FORMED and owner-tagged
        in ONE locked build+persist (no follow-up unlocked ``_save()`` that could
        race a concurrent create).

        ``timezone``/``skip_dates`` are threaded here rather than left to a
        follow-up ``update_job``: they are the two calendar-validity-sensitive
        fields ``CronService.add_job`` owns and validates before its single
        locked save, so passing them at create keeps the fully-formed-on-first-
        save invariant instead of persisting a job that resolves to UTC and
        correcting it in a second write.

        ``approval_mode``/``timeout_secs``/``timeout`` are threaded for the same
        invariant, and each one has a reason a follow-up ``update_job`` cannot
        serve:

        * ``approval_mode`` decides whether the job's tool calls auto-approve.
          Setting it in a second write leaves a window in which the job exists
          on disk with hook-based approval, and a due-scan landing in that
          window runs it under the mode the app did not ask for.
        * ``timeout_secs`` is cross-validated against the subprocess timeout
          ONLY at create (``build_job``); the update path range-checks it and
          does not re-run that cross-check. Setting it after the fact therefore
          skips the very check that refuses a wake budget too short to cover
          its own subprocess, which is the duplicate-launch hazard that check
          exists to prevent.
        * ``timeout`` is what makes ``timeout_secs`` usable on the command and
          script jobs an app most often registers: that cross-check compares the
          wake budget against this value, falling back to 300s for a command and
          30s for a script when it is unset, so without it an app cannot create
          a command job with a wake budget under 305s at all.
        """
        if not hook:
            # A hook job runs no model turn; the store refuses one naming an agent.
            self._vet_agent(name, agent, agent_sequence, command, script)
        # An app-created cron is NOT promoted to a member selection even when
        # ``agent`` names a crew member: apps are confined (as Spawn SDK confines
        # them with an agent-scope check) and must not reach a member's private
        # memory by naming it. The name is passed through as ``agent_id``, so an
        # app cron behaves exactly as it does on main and can only reach global
        # V1 memory.
        # Read here, as the store reads them, so an unreadable value (an infinite
        # float included) is the store's ValueError, not an OverflowError.
        from kiro_crew.cron_service.fields import whole_seconds

        kwargs: dict[str, Any] = dict(
            name=name,
            message=message,
            every_secs=every_secs,
            cron_expr=cron_expr,
            agent_id=agent or "",
            command=command or "",
            script=script or "",
            agent_sequence=agent_sequence or None,
            env=env or None,
            persistent_session=persistent_session,
            silent=silent,
            enabled=enabled,
            timezone=timezone or "",
            skip_dates=skip_dates or None,
            approval_mode=approval_mode or "",
            timeout_secs=whole_seconds("timeout_secs", timeout_secs) if timeout_secs else 0,
            timeout=whole_seconds("timeout", timeout) if timeout else 0,
            folder_id=folder_id or "",
            created_by=self._owner_prefix,
        )
        # Only when set: the stamp travels through ``add_job_if_absent_async``
        # into ``build_job``, which accepts it; the explicit ``add_job`` /
        # ``add_job_async`` signatures do not, and an app's own create carries
        # no stamp, so their kwargs stay exactly what they were.
        if app_manifest_digest:
            kwargs["app_manifest_digest"] = app_manifest_digest
        # Only when set, for the same reason: the manifest bridge is the one caller
        # that asks for an exact start time.
        if strict_schedule:
            kwargs["strict_schedule"] = True
        # Only when set, like the two above: a manifest entry's own failure limit.
        if auto_pause_after_failures is not None:
            kwargs["auto_pause_after_failures"] = auto_pause_after_failures
        if alert_after_failures is not None:
            kwargs["alert_after_failures"] = alert_after_failures
        # Only when set, like the stamp: ``hook="on_schedule"`` calls this app's own
        # backend hook on the schedule (level 129), and the store holds it to that.
        if hook:
            kwargs["hook"] = hook
        return kwargs

    # ── Create ──

    def add_job(
        self,
        name: str,
        message: str,
        *,
        every_secs: int | None = None,
        cron_expr: str | None = None,
        agent: str = "",
        command: str = "",
        script: str = "",
        agent_sequence: list[str] | None = None,
        env: dict[str, str] | None = None,
        persistent_session: bool = True,
        silent: bool = False,
        enabled: bool = True,
        timezone: str = "",
        skip_dates: list[str] | None = None,
        approval_mode: str = "",
        timeout_secs: int = 0,
        timeout: int = 0,
        hook: str = "",
    ) -> Any:
        """Create a cron job owned by this app. **Synchronous** (preserves the
        published SDK contract). See :meth:`add_job_async` for the loop-native
        variant. Raises ``CronSyncOnLoopError`` if called on a running event loop
        (use :meth:`add_job_async` there). Returns the created CronJob object.

        ``timezone`` is an IANA zone name (e.g. ``"America/Los_Angeles"``) that
        the schedule and any ``skip_dates`` are evaluated in. Leaving it empty
        falls back to the gateway config's timezone and then to UTC, so an app
        scheduling against a user's local time should pass it explicitly.
        ``CronService.add_job`` validates both fields before the single locked
        save, so an unknown zone or a malformed ``YYYY-MM-DD`` raises
        ``ValueError`` at create time instead of silently resolving to UTC when
        the job fires.

        ``approval_mode`` is ``""`` (Normal, hook-based approval, the default),
        ``"trust_reads"`` (Reads: read-only calls run) or ``"auto"`` (Trust),
        which auto-approves the job's tool calls; the spellings
        ``cron_service.approval_modes`` lists are accepted too. An unattended
        agent job needs ``"auto"`` AT CREATE: with hook-based approval every
        tool call waits on a prompt nobody is present to answer, so the run
        stalls and repeated failures eventually auto-pause the job. Any other
        value raises ``ValueError``.

        ``timeout_secs`` is the per-wake execution budget in seconds (1..86400;
        ``0`` keeps the 1800s default). ``timeout`` bounds only the
        script/command subprocess (0..86400; ``0`` keeps the per-kind default of
        30s for a script and 300s for a command). On a command or script job the
        two are cross-validated here at create: the wake budget must cover the
        subprocess timeout plus a cleanup allowance, because a shorter budget
        cancels the executor future while the subprocess keeps running and the
        next wake launches a duplicate.

        ``hook="on_schedule"`` (level 129) makes a job that calls this app's own
        ``backend.hooks.on_schedule(ctx, event)`` on the schedule instead of starting a
        model turn; pass ``message=""`` and no agent, command, script, env,
        ``persistent_session=False``, ``approval_mode`` or ``timeout``.
        ``timeout_secs`` is then 1..600 (``0`` keeps 60): past it the hook is
        cancelled and the run fails. Each refusal is ``ValueError``.

        A manifest folder is NOT assignable here: app cron registration goes
        through :meth:`add_job_if_absent_async`, which is the only method
        ``bridges`` calls, so a ``folder_id`` on this method would be an
        untested parameter no caller reaches.
        """
        # Refuse BEFORE vetting, not after. The vet is blocking -- a stat, a body
        # read for the content scan, and on this instance's first call a walk of
        # the builtin manifest sources -- and `_run_sync_mutator` below would only
        # refuse once that work was already done on the loop. Same predicate, one
        # spelling: see `_refuse_sync_on_loop`.
        _refuse_sync_on_loop("add_job")
        script = self._vet_command_script(name, command, script)
        job = _run_sync_mutator(
            self._cron.add_job,
            _api="add_job",
            **self._add_job_kwargs(
                name, message,
                every_secs=every_secs, cron_expr=cron_expr, agent=agent,
                command=command, script=script, agent_sequence=agent_sequence,
                env=env, persistent_session=persistent_session, silent=silent,
                enabled=enabled, timezone=timezone, skip_dates=skip_dates,
                approval_mode=approval_mode, timeout_secs=timeout_secs,
                timeout=timeout, hook=hook,
            ),
        )
        self._audit_add(job)
        return job

    async def add_job_async(
        self,
        name: str,
        message: str,
        *,
        every_secs: int | None = None,
        cron_expr: str | None = None,
        agent: str = "",
        command: str = "",
        script: str = "",
        agent_sequence: list[str] | None = None,
        env: dict[str, str] | None = None,
        persistent_session: bool = True,
        silent: bool = False,
        enabled: bool = True,
        timezone: str = "",
        skip_dates: list[str] | None = None,
        approval_mode: str = "",
        timeout_secs: int = 0,
        timeout: int = 0,
        hook: str = "",
    ) -> Any:
        """Event-loop-native :meth:`add_job`: routes through
        ``CronService.add_job_async`` (bounded store-lock spin offloaded to a
        worker thread), so an on-loop caller awaits without ever parking the
        loop. Returns the created CronJob object.

        ``timezone``/``skip_dates`` behave exactly as in :meth:`add_job` --
        validated at the persistence owner and folded into the single locked
        save, so a job never exists with the wrong calendar settings.
        ``approval_mode``/``timeout_secs``/``timeout`` likewise behave as in
        :meth:`add_job`, and this is the variant an app hook actually calls, so
        it is the one an unattended agent job needs ``approval_mode="auto"`` on.
        Folder assignment is likewise absent for the reason given there.
        """
        # Off-loop: the vet stats the script, reads its body for the content
        # scan, and may walk the builtin manifest sources for the bundle root.
        # This coroutine is awaited on the gateway loop (app enable, gateway
        # start), so running that filesystem work inline would park every request
        # and the heartbeat for its duration.
        script = await asyncio.to_thread(self._vet_command_script, name, command, script)
        job = await self._cron.add_job_async(
            **self._add_job_kwargs(
                name, message,
                every_secs=every_secs, cron_expr=cron_expr, agent=agent,
                command=command, script=script, agent_sequence=agent_sequence,
                env=env, persistent_session=persistent_session, silent=silent,
                enabled=enabled, timezone=timezone, skip_dates=skip_dates,
                approval_mode=approval_mode, timeout_secs=timeout_secs,
                timeout=timeout, hook=hook,
            ),
        )
        self._audit_add(job)
        return job

    async def add_job_if_absent_async(
        self,
        name: str,
        message: str,
        *,
        every_secs: int | None = None,
        cron_expr: str | None = None,
        agent: str = "",
        command: str = "",
        script: str = "",
        agent_sequence: list[str] | None = None,
        env: dict[str, str] | None = None,
        persistent_session: bool = True,
        silent: bool = False,
        enabled: bool = True,
        timezone: str = "",
        skip_dates: list[str] | None = None,
        approval_mode: str = "",
        timeout_secs: int = 0,
        timeout: int = 0,
        strict_schedule: bool = False,
        folder_id: str = "",
        app_manifest_digest: str = "",
        auto_pause_after_failures: int | None = None,
        alert_after_failures: int | None = None,
        hook: str = "",
    ) -> Any:
        """Atomic add-if-absent by job name; returns None when already present.

        Routes through ``CronService.add_job_if_absent``, whose existence check
        and append happen under ONE store file lock after a fresh ``_sync()`` —
        so two concurrent registrars (e.g. a CLI enable racing gateway boot)
        cannot both snapshot the name as absent and persist duplicates. The
        bounded lock spin runs in a worker thread, keeping on-loop callers safe.

        ``timezone``/``skip_dates`` are threaded through the same build as
        :meth:`add_job`, so the winning registrar's job is calendar-correct on
        its first and only save.
        ``approval_mode``/``timeout_secs``/``timeout`` ride the same build for
        the same reason. This method matters most for ``approval_mode``: it is
        the one ``bridges`` calls for every manifest cron, and it returns None
        when the name is already present, so an app that set the mode in a
        follow-up ``update_job`` would skip that write on every registration
        after the first and leave the job on whatever mode it was created with.

        ``app_manifest_digest`` is the bridge's stamp of the manifest entry the
        job was built from (see ``bridges.app_cron_manifest_digest``); an app
        calling this through the SDK leaves it empty.
        """
        return await self._add_job_if_absent_async(
            {},
            name, message,
            every_secs=every_secs, cron_expr=cron_expr, agent=agent,
            command=command, script=script, agent_sequence=agent_sequence,
            env=env, persistent_session=persistent_session, silent=silent,
            enabled=enabled, timezone=timezone, skip_dates=skip_dates,
            approval_mode=approval_mode, timeout_secs=timeout_secs,
            timeout=timeout,
            strict_schedule=strict_schedule,
            folder_id=folder_id,
            app_manifest_digest=app_manifest_digest,
            auto_pause_after_failures=auto_pause_after_failures,
            alert_after_failures=alert_after_failures,
            hook=hook,
        )

    async def _add_job_if_absent_async(
        self,
        restore: Mapping[str, Any],
        name: str,
        message: str,
        *,
        command: str = "",
        script: str = "",
        approval_mode: str = "",
        **fields: Any,
    ) -> Any:
        """:meth:`add_job_if_absent_async`, rebuilding a job a disable removed.

        *restore* is empty, or the manifest bridge's ``job_id`` and ``run_generation``
        of that job (``bridges_crons``), which ``build_job`` takes. Kept off the
        public method so an app's own code cannot choose the id of a job it adds.
        """
        # Off-loop, same reason as add_job_async: this is the method `bridges`
        # awaits on the gateway loop for every app cron at enable and at start.
        # The vet derives the bundle root itself, from this SDK's own app name,
        # and memoises it -- so the walk happens once per instance rather than
        # once per job, and never on the loop.
        script = await asyncio.to_thread(self._vet_command_script, name, command, script)
        job = await self._cron.add_job_if_absent_async(
            # Owner-scoped, as list_jobs is: names are not unique in the store, so a
            # user's or another app's job of the same name must not count as present.
            lambda existing, n=name, o=self._owner_prefix: (
                existing.name == n and getattr(existing, "created_by", "") == o
            ),
            **restore,
            **self._add_job_kwargs(
                name, message, command=command, script=script, approval_mode=approval_mode, **fields
            ),
        )
        if job is not None:
            self._audit_add(job)
        return job

    def _audit_add(self, job: Any) -> None:
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_add_job",
            outcome="ok",
            resources=job.id,
        )
        logger.info("App %s created cron job: %s (id=%s)", self._app_name, job.name, job.id)

    # ── Read ──

    def list_jobs(self) -> list[Any]:
        """List only jobs owned by this app."""
        return [
            j
            for j in self._cron.list_jobs(include_disabled=True)
            if getattr(j, "created_by", "") == self._owner_prefix
        ]

    async def list_jobs_async(self, include_disabled: bool = False) -> list[Any]:
        """This app's own jobs, read fresh from the store (seam level 27).

        The service's ``list_jobs_async``: the store is re-read under its lock on a
        worker thread, so a pause the owner just made from the CLI or the dashboard
        is seen, which :meth:`list_jobs`'s in-memory snapshot may miss for up to one
        timer poll. Then held to the jobs this app owns (``created_by`` is
        ``app:<name>``), like :meth:`list_jobs`. *include_disabled* keeps paused jobs,
        as on the service, whose default leaves them out. A non-bool is
        ``ValueError``. Follow it with :meth:`raise_if_store_unreadable` before
        deciding there is nothing to change.
        """
        if type(include_disabled) is not bool:
            raise ValueError("include_disabled must be a boolean")
        jobs = await self._cron.list_jobs_async(include_disabled)
        return [j for j in jobs if getattr(j, "created_by", "") == self._owner_prefix]

    def raise_if_store_unreadable(self) -> None:
        """Raise ``backend_sdk.CronStoreUnreadable`` when the last store load failed (level 27).

        The service's own latch, read with no I/O, so it is safe on the event loop. An
        unreadable ``crons.json`` loads as an EMPTY job list without raising, so an app
        that compares its jobs with what it wants would otherwise report a no-op over a
        corrupt store. Call it right after :meth:`list_jobs_async`, which refreshes the
        latch under the store lock; asked first, it is one poll stale. It says only
        whether the store this app's jobs live in could be read; the error is the
        service's own, worded once for every caller.
        """
        self._cron.raise_if_store_unreadable()

    # ── Remove one ──

    def remove_job(self, job_id: str) -> bool:
        """Remove a job only if owned by this app. **Synchronous**; raises
        ``CronSyncOnLoopError`` on a running event loop (use
        :meth:`remove_job_async` there). Raises ``PermissionError`` if the job
        belongs to a different app.
        """
        self._assert_owned(job_id, "cron_remove_job")
        result = _run_sync_mutator(
            self._cron.remove_job,
            job_id,
            _api="remove_job",
            actor=self._owner_prefix,
            source="cron_sdk",
        )
        self._audit_remove(job_id)
        return result

    async def remove_job_async(self, job_id: str) -> bool:
        """Event-loop-native :meth:`remove_job` (routes through
        ``CronService.remove_job_async``)."""
        self._assert_owned(job_id, "cron_remove_job")
        result = await self._cron.remove_job_async(
            job_id, actor=self._owner_prefix, source="cron_sdk"
        )
        if result:
            await end_removed_runs(self._cron, [job_id])
        self._audit_remove(job_id)
        return result

    def _audit_remove(self, job_id: str) -> None:
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_remove_job",
            outcome="ok",
            resources=job_id,
        )
        logger.info("App %s removed cron job: %s", self._app_name, job_id)

    # ── Enable / disable ──

    def set_enabled(self, job_id: str, enabled: bool) -> bool:
        """Pause/resume an owned job without replacing its ID or history.

        Synchronous, off-loop only. Ownership is rechecked inside the service's
        lock against the freshly loaded store, not an SDK cache snapshot.
        """
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        try:
            result = _run_sync_mutator(
                self._cron.enable_job,
                job_id,
                enabled,
                expected_owner=self._owner_prefix,
                _api="set_enabled",
            )
        except PermissionError:
            self._audit_enabled(job_id, "denied")
            raise
        self._audit_enabled(job_id, "ok")
        return result

    async def set_enabled_async(self, job_id: str, enabled: bool) -> bool:
        """Event-loop-native :meth:`set_enabled`; same ownership and audit rules."""
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        try:
            result = await self._cron.enable_job_async(
                job_id, enabled, expected_owner=self._owner_prefix
            )
        except PermissionError:
            self._audit_enabled(job_id, "denied")
            raise
        self._audit_enabled(job_id, "ok")
        return result

    def _audit_enabled(self, job_id: str, outcome: str) -> None:
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_set_enabled",
            outcome=outcome,
            resources=job_id,
        )

    # ── Update ──

    def update_job(self, job_id: str, **kwargs: Any) -> Any:
        """Update a job only if owned by this app. **Synchronous**; raises
        ``CronSyncOnLoopError`` on a running event loop (use
        :meth:`update_job_async` there). Raises ``PermissionError`` if the job
        belongs to a different app.
        Returns the updated CronJob or None.
        """
        self._assert_owned(job_id, "cron_update_job")
        if "enabled" in kwargs or "user_paused" in kwargs:
            raise ValueError("Use set_enabled or set_enabled_async to pause/resume a job")
        self._vet_update_agent(job_id, kwargs)
        result = _run_sync_mutator(self._cron.update_job, job_id, _api="update_job", **kwargs)
        self._audit_update(job_id)
        return result

    async def update_job_async(self, job_id: str, **kwargs: Any) -> Any:
        """Event-loop-native :meth:`update_job` (routes through
        ``CronService.update_job_async``)."""
        self._assert_owned(job_id, "cron_update_job")
        if "enabled" in kwargs or "user_paused" in kwargs:
            raise ValueError("Use set_enabled or set_enabled_async to pause/resume a job")
        self._vet_update_agent(job_id, kwargs)
        result = await self._cron.update_job_async(job_id, **kwargs)
        self._audit_update(job_id)
        return result

    def _audit_update(self, job_id: str) -> None:
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_update_job",
            outcome="ok",
            resources=job_id,
        )
        logger.info("App %s updated cron job: %s", self._app_name, job_id)

    # ── Run now ──

    async def run_job_async(self, job_id: str) -> bool:
        """Run a job this app owns now, off schedule, leaving its schedule as it is.

        ``True`` means the run was dispatched, as by the dashboard's Run button (a
        paused job runs too); ``False`` means a run of it is already in flight, or
        the gateway is restarting.
        Raises ``PermissionError`` (SEL-audited) for a job this app does not own.
        Async only: the run starts as a task on the running loop.
        """
        self._assert_owned(job_id, "cron_run_job")
        started = self._cron.trigger_run(job_id, expected_owner=self._owner_prefix)
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_run_job",
            outcome="ok" if started else "rejected",
            resources=job_id,
        )
        return started

    # ── Remove all (atomic) ──

    def remove_all(self) -> int:
        """Remove all jobs owned by this app in ONE atomic transaction.

        Called on disable/uninstall. Delegates to
        ``CronService.remove_jobs_by_owner_sync``, which — inside a SINGLE
        ``_file_lock`` transaction — reloads from disk, SELECTS every job whose
        ``created_by`` matches this app, removes them, and saves. Selecting the
        owned set INSIDE the lock (against the freshly-reloaded on-disk state,
        not a cache-only ``list_jobs()`` snapshot) is what closes the
        cross-process orphan window: a job this app created in another process
        since the last cache refresh is still seen and removed, so uninstall
        cannot delete the app while leaving an ENABLED owned cron behind.
        All-or-nothing — a contended store removes them all or none and raises
        ``CronStoreBusy``, never a partial state that leaves some app jobs
        orphaned and still ENABLED. The removed jobs' run history is deleted
        with them, as on a removal by id. **Synchronous**; raises
        ``CronSyncOnLoopError`` on a running event loop (use
        :meth:`remove_all_async` there). Propagates ``CronStoreBusy`` so a
        failed cleanup is reported, not masked as ``0``. Returns the count
        removed.
        """
        removed = _run_sync_mutator(
            self._cron.remove_jobs_by_owner_sync,
            self._owner_prefix,
            delete_history=True,
            _api="remove_all",
        )
        self._audit_remove_all(removed)
        return len(removed)

    async def remove_all_async(self) -> int:
        """Event-loop-native :meth:`remove_all`: routes through the atomic
        ``CronService.remove_jobs_by_owner`` (off-loop worker). Selects the
        owned set INSIDE the lock against the reloaded on-disk state (closing
        the cross-process orphan window), with the same all-or-nothing
        guarantee and ``CronStoreBusy`` propagation."""
        rows = self._removed_rows
        if rows is None:
            removed = await self._cron.remove_jobs_by_owner(self._owner_prefix, delete_history=True)
        else:
            found: list[Any] = rows

            # Selected inside the lock, so a pause another process saved since this
            # process last read the store is on the row it receives.
            def remove(job: Any) -> bool:
                found.append(job)
                return False

            removed = await self._cron.remove_jobs_by_owner(
                self._owner_prefix, keep=remove, delete_history=True
            )
        await end_removed_runs(self._cron, removed)
        self._audit_remove_all(removed)
        return len(removed)

    def _audit_remove_all(self, removed: list[str]) -> None:
        if not removed:
            return
        sel().log_api_access(
            caller=f"app:{self._app_name}",
            operation="cron_remove_all",
            outcome="ok",
            resources=",".join(removed),
        )
        logger.info("App %s removed %d cron job(s)", self._app_name, len(removed))

    # ── Ownership helpers ──

    def _assert_owned(self, job_id: str, operation: str) -> None:
        """Raise ``PermissionError`` (SEL-audited) if ``job_id`` isn't ours."""
        if self._find_owned_job(job_id) is None:
            sel().log_api_access(
                caller=f"app:{self._app_name}",
                operation=operation,
                outcome="denied",
                resources=job_id,
                error="ownership violation",
            )
            raise PermissionError(f"Job {job_id} not owned by app {self._app_name}")

    def _find_owned_job(self, job_id: str) -> Any | None:
        """Find a job by ID, only if owned by this app."""
        for job in self._cron.list_jobs(include_disabled=True):
            if job.id == job_id and getattr(job, "created_by", "") == self._owner_prefix:
                return job
        return None
