"""The real :class:`~kiro_crew.cloud.launch_job.LaunchEngine` — binds the launch
job's abstract steps to the tested ``cloud/`` engine functions.

Kept separate from the HTTP handlers so it can be unit tested by monkeypatching
the ``cloud`` modules, with no aiohttp and no live AWS. It adds **no** new AWS
logic: ``preflight`` reuses ``iam.reachability_check``, ``provision`` reuses
``ec2.deploy``, sign-in reuses ``login.*``, and ``register`` reuses
``connect.register_instance`` — the same calls the CLI wizard already makes.

The one read of its own is best-effort progress: given ``on_progress``,
``provision`` polls ``ec2.list_stack_events`` (the call the CLI wizard streams)
on a daemon thread while ``ec2.deploy`` blocks, and reports which sub-step the
stack is in. The poll never fails, slows or outlives the provision call. A second
daemon thread ends that blocked deploy once the launch is cancelled.
"""

from __future__ import annotations

import logging
import signal
import subprocess
import threading
from typing import Any, Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.cloud import connect as connect_mod
from kiro_crew.cloud import ec2, iam, instance_types, login, sizes
from kiro_crew.cloud.aws import AWSError
from kiro_crew.cloud.login_target import KiroLoginTarget

logger = logging.getLogger(__name__)

# How often the provision sub-step poller reads the stack events. One read can
# block up to ~60 s, so a tighter interval would buy nothing.
_PROGRESS_POLL_S = 12.0

# How often a provision checks for a cancel while ``aws cloudformation deploy`` waits.
_CANCEL_POLL_S = 1.0

#: The provision sub-steps, reported through ``provision(on_progress=...)``. The
#: stack events cannot tell the on-box install from the crew starting, so there
#: is no third one.
SUBSTEP_CREATING = "Creating the instance…"
SUBSTEP_INSTALLING = "Installing Kiro Crew on the instance…"

# Matches login.wait_until_logged_in's own default budget (30 checks, none started
# after login.SIGNIN_WAIT_SECONDS), but spent one attempt at a time so cancellation is
# observed between attempts; the last attempt's check and 5 s pause can end past it.
_SIGNIN_ATTEMPTS = 30


def _end_deploy_on_cancel(
    cancelled: Callable[[], bool],
) -> tuple[Callable[[subprocess.Popen[Any]], None], Callable[[], None]]:
    """Return ``ec2.deploy``'s ``proc_sink`` and the stop function of a cancel watch.

    ``aws cloudformation deploy`` blocks until the stack is healthy, minutes after
    the owner cancelled, and the launch acts on a cancel only once ``provision``
    returns. Once *cancelled* answers True, the watch ends the processes under the
    deploy, each pinned to its start identity, and then the deploy itself: the
    sandbox launcher forks the CLI, and that child holds the pipes ``run_aws``
    reads until they close. On Linux the deploy's own process group is stopped
    meanwhile, so nothing in it starts or reaps a process between the read and the
    kill; macOS has no such group (``ec2._create_new_stack`` says why). The deploy
    then fails at once, so the launch's cancel
    path deletes the stack while AWS is still creating it. The watch runs until
    stopped, so each later spawn the sink is handed (``run_aws`` starting a refused
    launch once more) is ended too.
    """
    procs: list[tuple[subprocess.Popen[Any], str | None]] = []  # each with its start id
    stop = threading.Event()

    def reads_as(pid: int, *states: str) -> bool:
        stat = platform_compat.read_proc_stat(pid)
        return stat is not None and stat.state in states

    def all_stopped(*pids: int) -> bool:
        return all(reads_as(pid, "T", "Z", "X") for pid in pids)

    def within_a_second(test: Callable[[], bool]) -> bool:
        return any(test() or stop.wait(0.01) for _ in range(100)) and test()

    def end_children(proc: subprocess.Popen[Any], started: str | None) -> None:
        def is_the_deploy() -> bool:
            # Once the deploy is reaped its pid, and so the tree under it, may be a stranger's.
            return bool(started) and platform_compat.get_process_start_id(proc.pid) == started

        def members() -> dict[int, int | None]:
            return platform_compat.linux_pgroup_members(proc.pid) or {}

        own_group = platform_compat.IS_LINUX
        if own_group:
            # Stopped, the launcher cannot exit, so its pid (the group's id too) stays its own.
            proc.send_signal(signal.SIGSTOP)
            if not within_a_second(lambda: reads_as(proc.pid, "T")) or not is_the_deploy():
                return
            platform_compat.kill_process_group(proc.pid, signal.SIGSTOP)
            # A fork in flight shows its child once its parent has stopped: read after that.
            if not within_a_second(lambda: all_stopped(proc.pid, *members())):
                return
        tree = list(reversed(platform_compat.pinned_descendants(proc.pid) or []))
        if not tree or not is_the_deploy():
            return
        held = True
        if own_group:
            # A helper whose parent has exited is under init now, but still in the group.
            # Its start id is that read's own: a later one may be a stranger's.
            group = members()
            known = {proc.pid, *(pid for pid, _ in tree)}
            tree += [(p, str(ticks)) for p, ticks in group.items() if ticks and p not in known]
            # Only a stopped parent cannot reap a child and free its pid before the signal.
            held = all(group.get(pid) for pid in (proc.pid, *group)) and within_a_second(
                lambda: all_stopped(*(pid for pid, _ in tree))
            )
        sig = platform_compat.SIGKILL
        for pid, start_id in tree:
            # Tried once: by pid, one already killed and reaped may be a stranger. An exited
            # orphan needs no signal, and init may reap it and free its pid at any time.
            if platform_compat._pidfd_signal_pinned(pid, start_id, sig) is False and held:
                if not own_group or reads_as(pid, "T"):
                    platform_compat._signal_pinned_pid(pid, start_id, sig)
        if not held:
            return  # the caller ends the whole group
        if own_group:
            platform_compat.kill_process_group(proc.pid, signal.SIGCONT)
        # Only the launcher reaps the CLI it forked, and then it exits.
        proc.wait(timeout=5)

    def watch() -> None:
        while not stop.wait(_CANCEL_POLL_S):
            proc, started = procs[-1] if procs else (None, None)
            if proc is None or proc.poll() is not None or not cancelled():
                continue
            try:
                end_children(proc, started)
            except Exception:  # noqa: BLE001 - a stopped deploy must still be ended
                logger.warning("cancelled deploy's processes not all ended", exc_info=True)
            platform_compat.kill_popen_tree(proc)

    def sink(proc: subprocess.Popen[Any]) -> None:
        procs.append((proc, platform_compat.get_process_start_id(proc.pid)))

    threading.Thread(target=watch, name="launch-deploy-cancel", daemon=True).start()
    return sink, stop.set


class _RealSigninHandle:
    """Wraps ``login.start_device_login`` as a launch-job SigninHandle.

    The login *target* is held on the handle so START and RESUME name the same
    identity: a resume that re-launches the device flow without it would turn
    an Identity Center sign-in into a Builder ID one the moment the first
    device code timed out.
    """

    def __init__(
        self, instance_id: str, profile: str, region: str, target: KiroLoginTarget | None = None
    ) -> None:
        self._iid = instance_id
        self._profile = profile
        self._region = region
        self._target = target or KiroLoginTarget()
        try:
            prompt = login.start_device_login(
                instance_id, profile, region, open_browser=False, target=self._target
            )
        except Exception:  # noqa: BLE001 - see below
            # start_device_login shells out to SSM. A transient failure here must not
            # raise straight out of this constructor -> begin_signin -> the launch
            # worker: failing the job BEFORE register() runs leaves a provisioned,
            # billing instance that is never registered and so never appears in the
            # crew list -- the same stranding wait() guards against, and this
            # constructor is the other path that can reach it. Continue with an
            # empty, unconfirmed prompt so the launch still
            # reaches register(): the crew becomes visible and the user finishes
            # sign-in from the dashboard (or deletes it) rather than paying for an
            # invisible instance. Broad on purpose — an exec/sandbox failure arrives
            # as an unrelated exception type, and every mode means the same thing here.
            logger.info(
                "could not start Kiro sign-in for %s; continuing unconfirmed",
                instance_id,
                exc_info=True,
            )
            prompt = None
        self._prompt = prompt
        self.already_logged_in = bool(getattr(prompt, "already_logged_in", False))
        self.url = str(getattr(prompt, "url", "") or "")
        self.code = str(getattr(prompt, "code", "") or "")
        self.ports = list(getattr(prompt, "ports", []) or [])
        # A VERIFIED refusal, not a transient: ``start_device_login`` sets this
        # when the box already holds a session for a DIFFERENT identity than the
        # pinned target (a re-launch onto a reused stack is the ordinary way to
        # get there). Without it the orchestrator sees "no URL, not logged in"
        # and files the step as the benign "sign in from the dashboard" case,
        # finishing DONE while the crew serves chats under the wrong account.
        self.error = str(getattr(prompt, "error", "") or "")

    def wait(self, cancel: threading.Event) -> bool:
        if cancel.is_set():
            return False
        try:
            # Resuming the background login is INSIDE this handler on purpose. A
            # transient SSM failure here must not propagate out of wait(), fail the
            # whole job, and return before STEP_CONNECT, because that leaves a
            # provisioned, billing instance never registered and so never in the
            # crew list. "We could not confirm sign-in" is the honest outcome, and it
            # lets the launch finish registering so the user can see the crew and
            # complete sign-in from the dashboard (the device code is preserved).
            login.resume_login_daemon(self._iid, self._profile, self._region, target=self._target)
            # Poll one attempt at a time so a cancel lands within ~5s. Calling
            # wait_until_logged_in() with its default 30 attempts would ignore
            # cancellation for up to ~150s, leaving the UI showing "cancelling"
            # while the job keeps waiting on a device code nobody will approve.
            deadline = login._now() + login.SIGNIN_WAIT_SECONDS
            for _ in range(_SIGNIN_ATTEMPTS):
                if cancel.is_set():
                    return False
                if login.wait_until_logged_in(
                    self._iid, self._profile, self._region, attempts=1, target=self._target
                ):
                    return True
                if login._now() >= deadline:
                    return False
            return False
        except Exception:  # noqa: BLE001 - see below
            # Deliberately broad, not just AWSError: these helpers shell out to the
            # AWS CLI, so an exec/sandbox failure arrives as an unrelated exception
            # type. Every failure mode means the same thing to the caller — sign-in
            # is unconfirmed — and none of them justifies stranding a paid instance
            # outside the crew list.
            logger.info("could not confirm Kiro sign-in for %s", self._iid, exc_info=True)
            return False

    def close(self) -> None:
        if self._prompt is None:
            return
        try:
            self._prompt.close()
        except Exception:  # pragma: no cover - best effort
            logger.info("device-login prompt close failed (non-fatal)", exc_info=True)

    def abort(self) -> bool:
        """Stop the remote login — for a CANCELLED sign-in only.

        Separate from :meth:`close`, which every path calls: an unconfirmed
        sign-in deliberately leaves its login polling so the preserved device code
        can still be approved from the dashboard. Only a cancel means the opposite,
        that no later approval should land. Deliberately NOT ``login.logout``: the
        box may hold an older, valid session the cancelled attempt never touched.

        Returns whether the remote cleanup is CONFIRMED to have run.
        ``cancel_device_login`` already answers that, and discarding its answer
        made the one state this method exists to prevent — a login still polling
        on the box after the owner cancelled — indistinguishable from a clean
        stop. A caught exception is also ``False``. Never raises: the caller is
        unwinding a cancellation, so a failure is reported (WARNING here, and on
        the job by :func:`~kiro_crew.cloud.launch_job._abort_signin`) rather than
        propagated.
        """
        try:
            stopped = bool(login.cancel_device_login(self._iid, self._profile, self._region))
        except Exception:  # noqa: BLE001 - cleanup, and the caller is unwinding
            logger.warning("could not stop the Kiro login on %s", self._iid, exc_info=True)
            return False
        if not stopped:
            # WARNING, not INFO: a device code still being polled can sign this
            # crew in minutes after the owner said no.
            logger.warning(
                "the Kiro login on %s was not confirmed stopped; it may still complete",
                self._iid,
            )
        return stopped


def _instance_created(events: list[dict[str, str]]) -> bool:
    return any(
        ev.get("resource") == "Instance" and ev.get("status") == "CREATE_COMPLETE" for ev in events
    )


def _start_progress_poller(
    tag: str, profile: str, region: str, on_progress: Callable[[str], None]
) -> Callable[[], None]:
    """Report the provision sub-step, then follow the stack events; return the stop function.

    The stop function never waits for a stack-event read in flight, only for a
    report already being delivered, and every report after it is dropped. That
    keeps the caller's own writes to the step, made after ``provision`` returns
    or raises, from ever being overwritten. A failed read or report is ignored:
    progress is best-effort and must not fail or slow a launch.
    """
    stop = threading.Event()
    lock = threading.Lock()

    def report(text: str) -> None:
        with lock:
            if stop.is_set():
                return
            try:
                on_progress(text)
            except Exception:  # noqa: BLE001 - progress is best-effort
                logger.debug("provision progress report failed", exc_info=True)

    def run() -> None:
        while not stop.wait(_PROGRESS_POLL_S):
            try:
                created = _instance_created(ec2.list_stack_events(tag, profile, region))
            except Exception:  # noqa: BLE001 - progress is best-effort
                logger.debug("stack event poll failed for %s", tag, exc_info=True)
                continue
            if created:
                # The last sub-step: nothing later to report, so stop reading.
                report(SUBSTEP_INSTALLING)
                return

    def halt() -> None:
        with lock:
            stop.set()

    # Reported here, on the caller's thread, so it lands before anything
    # ``ec2.deploy`` itself writes to the step.
    report(SUBSTEP_CREATING)
    threading.Thread(target=run, name=f"launch-progress-{tag}", daemon=True).start()
    return halt


class RealLaunchEngine:
    """Drives a launch against the user's AWS account via the ``cloud/`` engine."""

    def preflight(self, profile: str, region: str) -> None:
        reach = iam.reachability_check(profile, region)
        if not reach.get("reachable"):
            # A named cause (no CLI, no such profile, Region not enabled) leads: its note
            # carries the fix, where the CLI's own text does not.
            plain = reach.get("note") if reach.get("cause") else ""
            detail = (
                plain
                or reach.get("detail")
                or reach.get("note")
                or "AWS credentials did not resolve"
            )
            raise AWSError(str(detail))

    def provision(
        self,
        *,
        tag: str,
        size_key: str,
        profile: str,
        region: str,
        subnet_id: str = "",
        instance_type: str = "",
        on_network_fallback: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
        on_tag_checked: Optional[Callable[[], None]] = None,
        on_stack_id: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Create the stack for a fresh *tag* and return its instance id.

        *on_stack_id* gets the id of each stack this launch created (``ec2.deploy``), so
        a later delete names that stack and never one rebuilt under the same name.

        Until ``ec2.deploy``'s lookup has found no stack with the name, the tag may be
        another launch's: a failure before then (in this setup, a check, the lookup, or a
        name already in use) is marked ``tag_unverified`` and ``created_nothing``, so
        ``run_launch`` deletes nothing by it. So is a create AWS refuses because the name
        was taken after the lookup. *on_tag_checked* is called once the name is
        checked free, before any create, so ``run_launch`` can write that down.
        """
        checked: list[bool] = []

        def _checked() -> None:
            checked.append(True)
            if on_tag_checked is not None:
                on_tag_checked()

        try:
            return self._create(
                tag=tag,
                size_key=size_key,
                profile=profile,
                region=region,
                subnet_id=subnet_id,
                instance_type=instance_type,
                on_network_fallback=on_network_fallback,
                on_progress=on_progress,
                cancelled=cancelled,
                on_tag_checked=_checked,
                on_stack_id=on_stack_id,
            )
        except Exception as exc:
            # Refused by the create after the lookup: the name went to another launch.
            if not checked or isinstance(exc, ec2.TagInUse):
                setattr(exc, "tag_unverified", True)
                raise ec2._created_nothing(exc)
            raise

    def _create(
        self,
        *,
        tag: str,
        size_key: str,
        profile: str,
        region: str,
        subnet_id: str = "",
        instance_type: str = "",
        on_network_fallback: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
        on_tag_checked: Optional[Callable[[], None]] = None,
        on_stack_id: Optional[Callable[[str], None]] = None,
    ) -> str:
        # A custom type is checked against the Region's offerings again here: the
        # job may have waited, and its architecture picks the AMI.
        tier = (
            instance_types.custom_tier(instance_type, profile, region)
            if instance_type
            else sizes.get_tier(size_key)
        )
        halt = _start_progress_poller(tag, profile, region, on_progress) if on_progress else None
        sink: Optional[Callable[[subprocess.Popen[Any]], None]] = None
        unwatch: Optional[Callable[[], None]] = None
        if cancelled is not None:
            sink, unwatch = _end_deploy_on_cancel(cancelled)
        # No dashboard_port override: the stack binds its own DashboardPort
        # default. A crew once needed a bespoke port here because the tunnel
        # forced local_port == remote_port and hard-failed on a busy one; the
        # hub now picks its local forward port independently, so crews can
        # share the stock remote port instead of each consuming a fresh one.
        try:
            result = ec2.deploy(
                tag=tag,
                tier=tier,
                profile=profile,
                region=region,
                subnet_id=subnet_id,
                on_network_fallback=on_network_fallback,
                cancelled=cancelled,
                proc_sink=sink,
                # ``run_launch`` drew this tag for this launch: a stack with the name
                # is someone else's, and updating it would hand it to this job.
                create_only=True,
                on_tag_checked=on_tag_checked,
                on_stack_id=on_stack_id,
            )
        finally:
            if unwatch is not None:
                unwatch()
            if halt is not None:
                halt()
        return result.instance_id

    def resume_provision(
        self,
        *,
        tag: str,
        profile: str,
        region: str,
        on_progress: Optional[Callable[[str], None]] = None,
        stack_id: str = "",
    ) -> str:
        """The instance of the stack a launch stopped by a gateway restart had started.

        Never creates a stack: the restart may have come before, during or after the
        create, and a second stack for one launch bills twice. A stack AWS is still
        creating is waited on; one that is not complete with an instance after that
        raises, so the launch fails and its rollback runs as for any failed provision.
        By *stack_id* when the launch kept one. Else by name, as before ids were kept;
        the id that lookup finds is not recorded (the name may hold a stack rebuilt while
        the gateway was down). ``run_launch`` never resumes an app's host that way.
        """
        halt = _start_progress_poller(tag, profile, region, on_progress) if on_progress else None
        try:
            stack = ec2.describe(tag, profile, region, **ec2.by_id(stack_id))
            if stack.get("stack_status") == "CREATE_IN_PROGRESS":
                ec2.wait_for_create(tag, profile, region, **ec2.by_id(stack_id))
                stack = ec2.describe(tag, profile, region, **ec2.by_id(stack_id))
        finally:
            if halt is not None:
                halt()
        status = stack.get("stack_status") or "not found"
        if status not in ec2._COMPLETE_STATES or not stack.get("instance_id"):
            raise AWSError(
                f"Kiro Crew restarted during this setup, and the stack {ec2.stack_name(tag)} "
                f"did not finish creating ({status})."
            )
        return str(stack["instance_id"])

    def begin_signin(
        self,
        *,
        instance_id: str,
        profile: str,
        region: str,
        login_target: KiroLoginTarget | None = None,
    ) -> _RealSigninHandle:
        return _RealSigninHandle(instance_id, profile, region, login_target)

    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None:
        # remote_port stays at register_instance's own default, which matches
        # the stack's DashboardPort default bound above — the two ends of one
        # crew must name the same port or the tunnel forwards to nothing.
        registered = connect_mod.register_instance(
            instance_id,
            name=f"Kiro Crew Cloud ({tag})",
            profile=profile,
            region=region,
        )
        if registered is None:
            # register_instance is best-effort BY CONTRACT: it returns None both when the
            # Instances feature is unavailable and when the registry write raises, logging
            # instead of propagating. Ignoring that return marks the launch `done` while
            # the crew is absent from the dashboard — the user is told setup succeeded and
            # is left paying for an instance that never appears in their crew list. Fail
            # loudly, and name the instance so it can still be recovered by hand.
            raise RuntimeError(
                f"The crew was created (instance {instance_id}, stack {tag}) but could not "
                "be added to your crews. It is running and billing — add it under Remote "
                "crew, or delete it, so it does not sit idle."
            )

    def resource_exists(self, *, tag: str, profile: str, region: str, stack_id: str = "") -> bool:
        """Whether this launch's stack exists; raises when AWS cannot say."""
        return ec2.find_stack(tag, profile, region, **ec2.by_id(stack_id)) is not None

    def teardown(self, *, tag: str, profile: str, region: str, stack_id: str = "") -> bool:
        """Delete a stack this launch created — the rollback for a cancelled setup.

        Returns True only when AWS CONFIRMS the stack is gone. Requesting the delete
        is not the same as it succeeding: a stack can land in DELETE_FAILED, and
        reporting "Removed" off the back of an accepted request would tell the user
        their billing stopped when an instance may still be running.

        The request is issued with ``wait=False`` and confirmed separately so the
        caller can persist "cancelled" immediately and only then block on the
        (minutes-long) confirmation.

        By *stack_id*, the stack this launch created, when it kept one; by name for a
        launch that keeps no id (``LaunchJob.may_delete_unattended`` refuses an app's
        host without one before this runs).
        """
        ec2.destroy(tag, profile, region, wait=False, stack_id=stack_id)
        return bool(ec2.wait_for_delete(tag, profile, region, **ec2.by_id(stack_id)))
