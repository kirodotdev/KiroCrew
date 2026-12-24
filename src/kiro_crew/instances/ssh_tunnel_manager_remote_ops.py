"""Operations on a crew's own gateway, for ``kiro_crew.instances.ssh_tunnel_manager``.

The diagnosis ladder (now or scheduled after a failed recovery), the shared gate a
remote verb passes, ``kirocrew restart``, the "Update remote" job with its
version check, and the restart window both of them open.

Each ``SshTunnelManager`` member here is a module-level function whose first parameter
is ``self``; the class in :mod:`kiro_crew.instances.ssh_tunnel_manager` binds it by
name, so the instance state, every patch of a method and every ``__new__`` build stay
on the one class.


Instance fields written: ``_restarting``.

Instance fields read: ``_last_error``, ``_registry``, ``_remote_update_idle_poll_secs``,
``_remote_update_idle_wait_secs``, ``_remote_update_verify_interval_secs``,
``_remote_update_verify_secs``, ``_remote_updates``, ``_tunnels``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.instances.constants import (
    DIAGNOSTICS_CONNECT_TIMEOUT_CAP_SECS as _DIAGNOSTICS_CONNECT_TIMEOUT_CAP_SECS,
)
from kiro_crew.instances.diagnostics import (
    DiagnosisResult,
    diagnose_instance,
    diagnose_instance_fargate,
    diagnose_instance_ssm,
)
from kiro_crew.instances.registry import CONNECTION_METHODS, RUNNER_METHOD, Instance
from kiro_crew.instances.remote_update import (
    FAIL_IDLE_CHECK_FAILED,
    FAIL_PEER_CANNOT_WAIT,
    FAIL_STILL_BUSY,
    PHASE_RESTARTING,
    PHASE_VERIFYING,
    REMOTE_RESTART_APPLY_TIMEOUT_SECS,
    REMOTE_RESTART_TIMEOUT_SECS,
    REMOTE_UPDATE_TIMEOUT_SECS,
    RESTART_WHEN_IDLE_SUBCOMMAND,
    STATE_SUCCEEDED,
    STATE_UNCHANGED,
    STATE_UNVERIFIED,
    UPDATE_SUBCOMMAND,
    RemoteUpdateJob,
    clean_version,
    predates_option,
    read_gate_answer,
    update_subcommand,
)
from kiro_crew.instances.ssh_tunnel_manager_child import TunnelState
from kiro_crew.instances.ssh_tunnel_manager_transport import (
    _transport_method,
    _TransportParams,
    _unsupported_method_message,
)
from kiro_crew.instances.ssm_token_mint import run_remote_kirocrew_ssm
from kiro_crew.instances.token_mint import run_remote_kirocrew
from kiro_crew.instances.validation import (
    SshValidationError,
    SsmValidationError,
    UnsupportedConnectionMethodError,
)
from kiro_crew.security import redact, refuses

if TYPE_CHECKING:
    from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager

#: The manager's own logger: this code logs under the facade module's name.
logger = logging.getLogger("kiro_crew.instances.ssh_tunnel_manager")


async def diagnose(self: SshTunnelManager, instance_id: str) -> dict | None:
    """Run the failure-diagnosis ladder for *instance_id*.

    Read-only ordered probes (transport reachability → remote dashboard →
    local forward); the first broken link is the diagnosis. Result is stored
    on the live tunnel's status so it surfaces in ``status()``/``to_dict()``.
    Runs WITHOUT the manager lock (the probes do network I/O). Returns the
    result dict, or None for an unknown instance.
    """
    inst = await asyncio.to_thread(self._registry.get, instance_id)
    if inst is None:
        return None
    tunnel = self._tunnels.get(instance_id)
    local_port = (tunnel.status.local_port if tunnel else 0) or inst.local_port
    method = _transport_method(inst)
    if inst.via_instance_id:
        # A chained crew is probed along the hop THIS gateway opened — the
        # parent's host and the parent's loopback port — because that is the
        # link that can be broken here. Probing the crew's own coordinates
        # would dial a host this gateway has no route to and report every
        # healthy chain as unreachable. A parent that has gone from the
        # registry leaves nothing to probe, and that IS the diagnosis.
        parent = await self._with_parent(inst)
        if parent is None:
            result = DiagnosisResult(
                code="chain_parent_missing",
                reason=(
                    f"the crew this one is reached through ({inst.via_instance_id}) is no "
                    f"longer configured. Remove this crew, or re-add it from the crew that "
                    f"reaches it."
                ),
                probes=[{"name": "chain_parent", "ok": False}],
            )
        else:
            result = await diagnose_instance(
                parent.ssh_host,
                inst.via_remote_port,
                local_port,
                connect_timeout_secs=min(
                    self._connect_timeout_for("ssh"), _DIAGNOSTICS_CONNECT_TIMEOUT_CAP_SECS
                ),
            )
    elif method == RUNNER_METHOD:
        result = _diagnose_runner(tunnel, self._last_error.get(instance_id, ""))
    elif method == "fargate":
        result = await diagnose_instance_fargate(
            inst.ssm_target,
            local_port,
            aws_profile=inst.aws_profile,
            aws_region=inst.aws_region,
        )
    elif method == "ssm":
        result = await diagnose_instance_ssm(
            inst.ssm_target,
            inst.remote_port,
            local_port,
            aws_profile=inst.aws_profile,
            aws_region=inst.aws_region,
            ssm_run_as=inst.ssm_run_as,
            remote_bin=inst.remote_bin,
        )
    elif method not in CONNECTION_METHODS:
        # Nothing to probe: this build has no transport for the method, and
        # the SSH ladder would dial whatever ssh_host the record holds.
        result = DiagnosisResult(
            code=UnsupportedConnectionMethodError.code,
            reason=_unsupported_method_message(inst),
            probes=[],
        )
    else:
        result = await diagnose_instance(
            inst.ssh_host,
            inst.remote_port,
            local_port,
            connect_timeout_secs=min(
                self._connect_timeout_for("ssh"), _DIAGNOSTICS_CONNECT_TIMEOUT_CAP_SECS
            ),
        )
    diag = result.to_dict()
    # Re-fetch the tunnel (it may have changed during the probes) and attach.
    tunnel = self._tunnels.get(instance_id)
    if tunnel is not None:
        tunnel.status.diagnosis = diag
    logger.info("Instance %s diagnosis: %s", instance_id, diag.get("code"))
    return diag


def _diagnose_runner(tunnel: Any, last_error: str) -> DiagnosisResult:
    """A runner crew has one link, the server's channel: what it last said is the answer."""
    if tunnel is not None and tunnel.status.state is TunnelState.CONNECTED:
        return DiagnosisResult(code="ok", reason="the runner answers", probes=[])
    return DiagnosisResult(
        code="runner_unreachable",
        reason=last_error or "the runner is not connected; it connects when its chat is used",
        probes=[{"name": "runner", "ok": False}],
    )


async def restart_remote(self: SshTunnelManager, instance_id: str, *, force: bool = False) -> dict:
    """Restart the remote Kiro Crew gateway over the instance's transport.

    Uses the remote ``kirocrew restart`` (itself systemd/launchd-aware),
    resolved via the run-marker first (the running gateway's own launcher,
    keyed by ``remote_port``) and falling back to the bin-candidate ladder —
    so restart works even when ``~/.local/bin/kirocrew`` points at an
    uninstalled worktree. Validates the transport params first. After a
    restart the remote dashboard port bounces, so the local tunnel's health
    probe detects the drop and self-heals (Stage 2) — no manual reconnect
    needed. Returns ``{ok, message}``, with ``code`` on a refusal.

    Unless *force*, the remote runs ``restart --when-idle`` with no wait: one
    check of its in-flight work, and a restart only if there is none. This
    route answers synchronously, so a busy crew is refused ``busy`` with its
    counts rather than waited on, and a crew too old to check is refused
    ``peer_cannot_wait``. *force* runs the bare ``restart``. Either command may
    restart the gateway, so both run on :data:`REMOTE_RESTART_TIMEOUT_SECS`,
    or on the longer apply budget when the crew reports an armed update
    (:func:`_restart_budget`).
    """
    target = await self._remote_command_target(instance_id, "restart")
    if isinstance(target, dict):
        return {"ok": False, "message": target["message"]}
    inst, params = target
    budget = await _restart_budget(self, instance_id)
    if not force:
        rc, err = await self._run_restart_command(
            inst, params, RESTART_WHEN_IDLE_SUBCOMMAND, timeout_secs=budget
        )
        answer = read_gate_answer(rc, err)
        if answer.outcome == "busy":
            logger.info("Remote restart for %s refused: the crew is busy", instance_id)
            return {
                "ok": False,
                "code": "busy",
                "turns": answer.turns,
                "background": answer.background,
                "message": (
                    f"{inst.name} is running {answer.turns} chat turn(s) and "
                    f"{answer.background} background task(s); restart it when it is idle, "
                    "or force the restart to stop that work"
                ),
            }
        if answer.outcome == "unsupported":
            return {
                "ok": False,
                "code": FAIL_PEER_CANNOT_WAIT,
                "message": _cannot_wait_message(inst.name, "restart"),
            }
        if answer.outcome == "refused":
            return {"ok": False, "code": FAIL_IDLE_CHECK_FAILED, "message": err}
    else:
        rc, err = await self._run_restart_command(inst, params, "restart", timeout_secs=budget)
    if rc == 0:
        logger.info("Restarted remote gateway for %s", instance_id)
        self._hold_until_answered(instance_id)
        return {"ok": True, "message": "remote gateway restart requested"}
    logger.warning("Remote restart for %s failed (rc=%s): %s", instance_id, rc, err)
    return {"ok": False, "message": err or f"restart exited {rc}"}


async def _restart_budget(mgr: SshTunnelManager, instance_id: str) -> float:
    """The budget for a restart command on *instance_id*, read from its ``/api/status``.

    :data:`REMOTE_RESTART_APPLY_TIMEOUT_SECS` only when the crew reports an
    update armed on it (a positive number in ``update_armed_at``): its new
    gateway applies that update before it serves. Any other answer, a failed
    read or an error keeps :data:`REMOTE_RESTART_TIMEOUT_SECS`. Nothing from
    the payload is logged, kept or forwarded.
    """
    try:
        ok, payload = await mgr.peer_capability(instance_id, "/api/status")
    except Exception:
        return REMOTE_RESTART_TIMEOUT_SECS
    armed_at = payload.get("update_armed_at") if ok and isinstance(payload, dict) else None
    if isinstance(armed_at, (int, float)) and not isinstance(armed_at, bool) and armed_at > 0:
        return REMOTE_RESTART_APPLY_TIMEOUT_SECS
    return REMOTE_RESTART_TIMEOUT_SECS


def _cannot_wait_message(name: str, verb: str) -> str:
    """The refusal for a crew whose build has no idle check: do *verb* there instead."""
    return (
        f"{name} runs a version that cannot report its in-flight work, so it was not "
        f"restarted. {verb.capitalize()} it from its own dashboard, or force the restart "
        "to stop whatever is running"
    )


async def _remote_command_target(
    self: SshTunnelManager, instance_id: str, verb: str
) -> tuple[Instance, _TransportParams] | dict:
    """Resolve where a fixed ``kirocrew <verb>`` would run, or why it cannot.

    The ONE gate every remote CLI verb shares (restart, update), so each
    refuses the same instances for the same reasons, before any command is
    built. Returns ``(inst, params)`` or a refusal ``{code, message}`` with
    ``code`` one of ``not_found`` / ``invalid_transport`` / ``chained`` /
    ``headless``.
    """
    inst = await asyncio.to_thread(self._registry.get, instance_id)
    if inst is None:
        return {"code": "not_found", "message": "unknown instance"}
    # An asg:/param: crew runs the verb where its open forward leads, so the job
    # acts on and reads back the machine its pane shows; with none open, on the
    # instance the target names now.
    st = self.status(instance_id)
    live = st is not None and st.state is TunnelState.CONNECTED
    try:
        params = self._resolve_transport(
            self._with_dialled_target(inst) if live else await self._with_resolved_target(inst),
            await self._with_parent(inst),
        )
    except (SshValidationError, SsmValidationError) as e:
        return {
            "code": "invalid_transport",
            "message": f"invalid {inst.connection_method} settings: {e}",
        }
    if params.is_chained:
        # A chained crew is reached through another crew's hop, so this
        # gateway has no shell on it: the verb would have to be dispatched
        # at the PARENT, acting on the wrong machine. Run it from the crew
        # that reaches it.
        return {
            "code": "chained",
            "message": (
                f"{inst.name} is reached through {params.via_instance_id}, so this "
                f"dashboard cannot run commands on it. {verb.capitalize()} it from "
                f"that crew."
            ),
        }
    if params.method == RUNNER_METHOD:
        return {
            "code": "runner",
            "message": (
                f"{inst.name} runs on its runner, whose own Kiro Crew version it uses; "
                f"{verb} the runner instead"
            ),
        }
    if params.method == "fargate" or params.headless:
        # Refused before any command is built: the far end runs no kirocrew
        # gateway, so a verb dispatched at it would only fail remotely --
        # and on the MicroVM lane it fails as ``sudo: unknown user``, which
        # reads like a misconfigured row rather than a verb that does not
        # apply to this crew.
        return {
            "code": "headless",
            "message": (
                f"a headless crew runs no Kiro Crew gateway to {verb}; "
                "stop and relaunch it instead"
            ),
        }
    return inst, params


async def _run_remote_subcommand(
    self: SshTunnelManager,
    inst: Instance,
    params: _TransportParams,
    subcommand: str,
    *,
    timeout_secs: float,
    stdout_tail: bool = False,
) -> tuple[int, str]:
    """Run ``kirocrew <subcommand>`` over *params*' transport.

    *subcommand* is built in this module, never from caller input: a literal, or
    ``update --release`` with this hub's own version (:func:`update_subcommand`).
    *timeout_secs* is the command's whole budget, connect included, and every
    caller names one (:data:`REMOTE_UPDATE_TIMEOUT_SECS` for ``update``,
    :data:`REMOTE_RESTART_TIMEOUT_SECS` for a command that may restart the
    gateway, :data:`REMOTE_RESTART_APPLY_TIMEOUT_SECS` when the crew reports an
    armed update): the runners' own defaults are sized for a token mint, not a
    restart, so a call cannot fall back on them. *stdout_tail* asks the runner
    to add a redacted stdout tail to a failure's message, passed only when set.
    """
    extra: dict[str, Any] = {"timeout_secs": timeout_secs}
    if stdout_tail:
        extra["stdout_tail"] = True
    if params.method == "ssm":
        return await run_remote_kirocrew_ssm(
            params.ssm_target,
            subcommand,
            aws_profile=params.aws_profile,
            aws_region=params.aws_region,
            ssm_run_as=params.ssm_run_as,
            remote_bin=params.remote_bin,
            marker_port=inst.remote_port,
            **extra,
        )
    return await run_remote_kirocrew(
        params.ssh_host,
        subcommand,
        remote_bin=params.remote_bin,
        marker_port=inst.remote_port,
        connect_timeout_secs=self._mint_timeout_for(params.method),
        **extra,
    )


async def _run_restart_command(
    self: SshTunnelManager,
    inst: Instance,
    params: _TransportParams,
    subcommand: str,
    *,
    timeout_secs: float,
) -> tuple[int, str]:
    """Run *subcommand*, which may restart *inst*'s gateway, as a restart in progress.

    The crew reads as restarting (:func:`restart_in_progress`) while the command
    runs, a busy or refused idle check included. What holds that past a zero
    exit is the caller's: the update job's version check, or
    :func:`_hold_until_answered` after a plain restart. Runs with the stdout
    tail, which the idle check's answer is read from.
    """
    self._restarting[inst.id] += 1
    try:
        return await self._run_remote_subcommand(
            inst, params, subcommand, timeout_secs=timeout_secs, stdout_tail=True
        )
    finally:
        self._restarting[inst.id] -= 1


def _hold_until_answered(self: SshTunnelManager, instance_id: str) -> None:
    """Keep a restarted crew restarting until it answers its version read again.

    A plain restart has no job to say when the crew is back, and a
    service-managed crew's restart command returns before its new gateway
    serves, so the window stays open in a tracked task until the first answer,
    or until the update job's own verify window would have closed.
    """
    self._restarting[instance_id] += 1

    async def _wait() -> None:
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._remote_update_verify_secs
            while not await self._peer_version(instance_id) and loop.time() < deadline:
                await asyncio.sleep(self._remote_update_verify_interval_secs)
        finally:
            self._restarting[instance_id] -= 1

    self._track_recovery(instance_id, asyncio.create_task(_wait()))


def restart_in_progress(self: SshTunnelManager, instance_id: str) -> bool:
    """Whether this hub is restarting *instance_id*'s gateway right now.

    True while a command that may restart it runs, after a plain restart until
    the crew answers again, and while its update job checks the version it came
    back on. The sidebar's poll routes read it to answer a crew that does not
    answer in that window ``proxy_peer_restarting``, not ``proxy_peer_unreachable``.
    """
    if self._restarting[instance_id] > 0:
        return True
    job = self._remote_updates.get(instance_id)
    return job is not None and job.running and job.phase == PHASE_VERIFYING


async def start_remote_update(
    self: SshTunnelManager, instance_id: str, *, force: bool = False
) -> dict:
    """Start the explicit "Update remote" job, or say why it cannot start.

    Refused exactly like :meth:`restart_remote` (unknown, invalid transport,
    chained, headless), checked HERE before anything is scheduled, so the
    caller learns of a refusal synchronously. A crew already updating is
    refused ``already_running`` rather than queued. Otherwise the job runs
    in the background (:meth:`_update_then_restart`) and this returns
    ``{ok: True, job}`` at once. Returns ``{ok: False, code, message}`` on
    a refusal. *force* is the "Restart now" a job that stopped short of its
    restart offers: it skips the update that job already installed and
    restarts the crew without waiting for its in-flight work.
    """
    target = await self._remote_command_target(instance_id, "update")
    if isinstance(target, dict):
        return {"ok": False, **target}
    inst, params = target

    job = self._remote_updates.start(
        instance_id, lambda j: self._update_then_restart(j, inst, params)
    )
    if job is not None:
        # Set before the body's first step runs: the task starts on a later turn.
        job.force = force
    if job is None:
        return {
            "ok": False,
            "code": "already_running",
            "message": f"{inst.name} is already updating",
        }
    logger.info("Remote update started for %s", instance_id)
    return {"ok": True, "job": job.to_dict()}


async def _update_then_restart(
    self: SshTunnelManager, job: RemoteUpdateJob, inst: Instance, params: _TransportParams
) -> None:
    """The job body: ``kirocrew update``, a restart once idle, then a version check.

    A release hub runs ``update --release <its version>`` (:func:`update_subcommand`)
    and reruns the bare ``update`` once, with the same budget, when the crew's CLI
    answers argparse's exit 2 because it predates the option.

    The restart waits for the crew's in-flight work (:meth:`_restart_when_idle`).
    A job started with ``force`` skips the update and runs the bare ``restart``.

    ``update`` gets the long :data:`REMOTE_UPDATE_TIMEOUT_SECS` budget (a
    wheel download plus install) and a redacted stdout tail on failure,
    because the CLI prints its failure reasons to stdout. A failed
    ``update`` never restarts, so the remote keeps serving the build it
    has. The remote's own policy provider, install layout and updater
    decide what ``update`` does. Each restart command runs on
    :data:`REMOTE_RESTART_TIMEOUT_SECS`, which covers the connect, the old
    gateway's shutdown and the new one's boot, or on the longer apply budget
    when the crew reports an armed update: a budget the restart
    outlives reads as a failed restart, and the job ends before its
    version check although the crew came back.

    A zero exit does not prove an install: ``kirocrew update`` also exits 0
    when it is already on its channel's newest build and when the install
    is managed elsewhere. The running gateway only reports a new version
    after its restart, so the outcome is read from the crew's own
    ``/api/version`` once it is back: a different version than before is
    ``succeeded``, the same one is ``unchanged``, and no answer within
    :data:`REMOTE_UPDATE_VERIFY_SECS` is ``unverified``. So is any answer
    when the version before the update could not be read.
    """
    iid = inst.id
    job.version_before = await self._peer_version(iid)
    # "Restart now" (``force``) follows a job that already installed the update
    # and stopped short of its restart, so it restarts without updating again.
    if not job.force:
        subcommand = update_subcommand()
        rc, err = await self._run_remote_subcommand(
            inst,
            params,
            subcommand,
            timeout_secs=REMOTE_UPDATE_TIMEOUT_SECS,
            stdout_tail=True,
        )
        if subcommand != UPDATE_SUBCOMMAND and predates_option(rc):
            # A crew built before `--release`: its parser refused the option and
            # ran nothing, so the bare update is the one it can run.
            rc, err = await self._run_remote_subcommand(
                inst,
                params,
                UPDATE_SUBCOMMAND,
                timeout_secs=REMOTE_UPDATE_TIMEOUT_SECS,
                stdout_tail=True,
            )
        if rc != 0:
            logger.warning("Remote update for %s failed (rc=%s): %s", iid, rc, err)
            job.fail(err or f"update exited {rc}")
            return
    job.advance(PHASE_RESTARTING)
    if job.force:
        budget = await _restart_budget(self, iid)
        rc, err = await self._run_restart_command(inst, params, "restart", timeout_secs=budget)
        if rc != 0:
            logger.warning("Remote restart after update for %s failed (rc=%s): %s", iid, rc, err)
            job.fail(err or f"restart exited {rc}")
            return
    elif not await self._restart_when_idle(job, inst, params):
        return
    job.advance(PHASE_VERIFYING)
    after = await self._await_peer_version_change(iid, job.version_before)
    # No version from before the update: any answer differs from "", so it
    # cannot show the crew changed. That is unverified, not a success.
    if not after or not job.version_before:
        outcome = STATE_UNVERIFIED
    elif after == job.version_before:
        outcome = STATE_UNCHANGED
    else:
        outcome = STATE_SUCCEEDED
    logger.info(
        "Remote update for %s finished: %s (%s -> %s)", iid, outcome, job.version_before, after
    )
    job.finish(outcome, version_after=after)


async def _restart_when_idle(
    self: SshTunnelManager, job: RemoteUpdateJob, inst: Instance, params: _TransportParams
) -> bool:
    """Restart the crew once it reports no in-flight work; ``False`` if it did not.

    Each ask is one remote ``restart --when-idle --max-wait 0``: the crew checks
    its own turns, subagents and workflows, and restarts only when there are
    none. While it is busy the job shows ``waiting_for_idle`` with the counts
    (and the work the crew named, never logged) and asks again every
    ``_remote_update_idle_poll_secs``, for up to
    ``_remote_update_idle_wait_secs``; then it fails ``still_busy``. A crew
    whose build has no idle check fails ``peer_cannot_wait``. Either is
    retried with ``force``, which restarts at once. Every ask is the one
    command that restarts when the crew is idle, so each runs on
    :data:`REMOTE_RESTART_TIMEOUT_SECS`, or on the longer apply budget when the
    crew reports an armed update (read once, before the first ask); a busy
    answer returns at once.
    """
    iid = inst.id
    loop = asyncio.get_running_loop()
    deadline = loop.time() + self._remote_update_idle_wait_secs
    budget = await _restart_budget(self, iid)
    while True:
        # With the stdout tail: the answer's marker is the CLI's last stdout line.
        rc, err = await self._run_restart_command(
            inst, params, RESTART_WHEN_IDLE_SUBCOMMAND, timeout_secs=budget
        )
        answer = read_gate_answer(rc, err)
        if answer.outcome == "restarted":
            job.advance(PHASE_RESTARTING)
            return True
        if answer.outcome == "unsupported":
            logger.info("Remote update for %s: the crew cannot wait for its work", iid)
            job.fail(_cannot_wait_message(inst.name, "update"), code=FAIL_PEER_CANNOT_WAIT)
            return False
        if answer.outcome == "refused":
            # The crew could not tell whether it is idle, so it restarted
            # nothing; only a forced restart gets past that.
            logger.info("Remote update for %s: the crew could not check its work", iid)
            job.advance(PHASE_RESTARTING)
            job.fail(err, code=FAIL_IDLE_CHECK_FAILED)
            return False
        if answer.outcome == "failed":
            logger.warning("Remote restart after update for %s failed (rc=%s): %s", iid, rc, err)
            job.advance(PHASE_RESTARTING)
            job.fail(err or f"restart exited {rc}")
            return False
        job.wait_for_idle(answer.turns, answer.background, answer.holders, answer.holders_more)
        if loop.time() >= deadline:
            logger.info("Remote update for %s: still busy when the wait ran out", iid)
            job.fail(
                f"{inst.name} was still running {answer.turns} chat turn(s) and "
                f"{answer.background} background task(s), so it was not restarted",
                code=FAIL_STILL_BUSY,
            )
            return False
        await asyncio.sleep(self._remote_update_idle_poll_secs)


async def _peer_version(self: SshTunnelManager, instance_id: str) -> str:
    """The crew's own ``/api/version``, or ``""`` when it does not answer.

    A peer is untrusted input and the value is kept in the job and logged,
    so it must be version-shaped AND come through the credential redactor
    unchanged: a token that happens to fit the version shape is dropped,
    never stored.
    """
    try:
        ok, raw = await self.peer_version(instance_id)
    except Exception:
        return ""
    if not ok:
        return ""
    version = clean_version(raw)
    return version if version and not refuses(version, redact) else ""


async def _await_peer_version_change(self: SshTunnelManager, instance_id: str, before: str) -> str:
    """Read the restarted crew's version until it differs from *before*.

    Returns the first version that differs, or, once the
    ``_remote_update_verify_secs`` window closes, whatever the crew last
    answered (``before`` itself, or ``""`` if it never answered). The old
    gateway can still answer for a moment after ``restart`` returns, so one
    read is not enough.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + self._remote_update_verify_secs
    while True:
        after = await self._peer_version(instance_id)
        if after and after != before:
            return after
        if loop.time() >= deadline:
            return after
        await asyncio.sleep(self._remote_update_verify_interval_secs)


def remote_update_job(self: SshTunnelManager, instance_id: str) -> dict | None:
    """The latest update job for *instance_id* as a dict, or ``None``."""
    job = self._remote_updates.get(instance_id)
    return job.to_dict() if job is not None else None


def _schedule_diagnosis(self: SshTunnelManager, instance_id: str) -> None:
    """Fire-and-forget a diagnosis run (tracked so it isn't GC'd)."""
    task = asyncio.create_task(self.diagnose(instance_id))
    self._track_recovery(instance_id, task)
    task.add_done_callback(
        lambda t: (
            logger.error("Diagnosis task crashed for %s: %s", instance_id, t.exception())
            if not t.cancelled() and t.exception()
            else None
        )
    )
