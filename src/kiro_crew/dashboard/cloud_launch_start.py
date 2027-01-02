"""The launch, cancel and destroy work the cloud routes and an app's ``ctx.hosts`` share.

``POST /api/cloud/launch``, ``POST /api/cloud/launch/{id}/cancel`` and
``DELETE /api/cloud/{tag}`` (``dashboard/handlers_cloud.py``) are the owner's. An app that
holds the hosts grant reaches the same three acts through ``ctx.hosts``
(``apps/hosts_sdk.py``). Both callers run the bodies here, so there is one launch lock, one
"one launch at a time" check, one job store and one teardown, and the seam adds no AWS
logic of its own.

The helpers these bodies call (the store, the lock, the engine, the worker, the teardown
watch) stay in ``handlers_cloud`` and are looked up on that module at each call, so a test
that patches one there patches it for both callers.

Nothing here checks who is asking: each caller runs its own gate first (the owner gate on
the routes, the grant and the limits on the seam).
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.cloud import launch_api_key
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud.login_target import KiroLoginTarget
from kiro_crew.dashboard.cloud_launch_controls import _cancels
from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID
from kiro_crew.validation import ValidationError

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

#: The words of the refusal when a launch job file cannot be read.
UNREADABLE_RECORD = (
    "A crew setup record could not be read, and a setup may still be running. Remove the "
    "launch job file {name}.json before you start another."
)
#: The words of the refusal when another launch is still running.
ALREADY_RUNNING = "a crew setup is already running; cancel it before starting another"


class LaunchRefused(Exception):
    """The launch was refused before a job existed; nothing was started.

    ``code`` and ``status`` are what the route answers. ``active`` is the running job for
    ``launch_already_running``. ``audit_error`` and ``audit_request_id`` are what the
    route's denial row records.
    """

    def __init__(
        self,
        code: str,
        message: str,
        status: int = 400,
        *,
        active: Optional[lj.LaunchJob] = None,
        audit_error: str = "",
        audit_request_id: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.active = active
        self.audit_error = audit_error or message
        self.audit_request_id = audit_request_id


def _hc() -> Any:
    from kiro_crew.dashboard import handlers_cloud

    return handlers_cloud


async def start_launch(state: "DashboardState", **launch: Any) -> lj.LaunchJob:
    """Run :func:`_start_launch` to its end even when the caller is cancelled.

    An app's call can time out, and a route's client can go away, while the job is being
    created: cancelled there, the create would still land and no worker would start, so
    the job would refuse every later launch as running. The keyword arguments are
    :func:`_start_launch`'s. Raises :class:`LaunchRefused` with nothing created.
    """
    task = asyncio.ensure_future(_start_launch(state, **launch))
    # A caller that was cancelled never reads the refusal; take it here instead.
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    return await asyncio.shield(task)


async def _start_launch(
    state: "DashboardState",
    *,
    provider_id: str,
    step_labels: Any,
    profile: str,
    region: str,
    size_key: str,
    login_target: Optional[KiroLoginTarget] = None,
    subnet_id: str = "",
    skip_signin: bool = False,
    instance_type: str = "",
    confirm_recipient: str = "",
    launched_by: str = "",
    app_install: str = "",
    expires_at: float = 0.0,
    label: str = "",
    admit: Optional[Callable[[Sequence[lj.LaunchJob]], Awaitable[None]]] = None,
    signin_mode: str = launch_api_key.SIGNIN_DEVICE_CODE,
    memory_selection: tuple[str, str] | None = None,
) -> lj.LaunchJob:
    """Create the launch job and start its worker, one launch at a time.

    The check, the create and the worker start are held under one lock because the check
    itself awaits: two calls arriving together would otherwise both pass it and provision
    two billed machines the caller cannot undo. *admit*, when given, is awaited with the
    jobs read in the same hold and raises :class:`LaunchRefused` to refuse; the seam's limits run there
    so no other launch lands between its count and the create.

    With *signin_mode* ``api_key`` (and the sign-in not skipped) the launch is refused
    with ``no_saved_key`` when this computer's ``.env`` holds no usable ``KIRO_API_KEY``,
    and with ``api_key_sign_in_unsupported`` when the lane's engine cannot hand a key over.

    Raises :class:`LaunchRefused` with nothing created.
    """
    hc = _hc()
    async with hc._launch_lock(state):
        store = await hc._astore(state)
        # One read of each job file answers both checks: two scans would let a
        # worker's save() land between them, so a running job could be missed by both.
        existing, unreadable = await hc._in_executor(store.snapshot)
        if unreadable:
            # A record the list skips may be a launch still running: refuse, as
            # a launch already running is refused, rather than risk a second one.
            raise LaunchRefused(
                "launch_record_unreadable",
                UNREADABLE_RECORD.format(name=unreadable[0]),
                409,
                audit_error="unreadable job",
                audit_request_id=unreadable[0],
            )
        active = next((j for j in existing if not j.terminal), None)
        if active is not None:
            raise LaunchRefused(
                "launch_already_running",
                ALREADY_RUNNING,
                409,
                active=active,
                audit_error="already running",
                audit_request_id=active.id,
            )
        if admit is not None:
            await admit(existing)
        # Resolve the engine BEFORE the job exists: an id the provider lists but
        # cannot back must not leave a PENDING job file that a restart then reaps
        # as "interrupted" for a launch that never started. Off the loop: the Fargate
        # id reads cloud.json through the seam.
        try:
            engine = await hc._in_executor(
                functools.partial(hc._engine, state, provider_id, confirm_recipient)
            )
        except KeyError:
            raise LaunchRefused(
                "unknown_provisioner",
                f"provisioner {provider_id!r} has no launch engine",
                audit_error=f"no engine for {provider_id!r}",
            ) from None
        except hc.LaunchUnavailable as exc:
            # 400, not 500: the id exists and the request is well formed, but the
            # deployment or the host stops this launch and the message says what to change.
            raise LaunchRefused(exc.code, str(exc), audit_error=f"{exc.code}: {exc}") from exc
        if signin_mode == launch_api_key.SIGNIN_API_KEY and not skip_signin:
            await _check_api_key_sign_in(engine)
        if memory_selection and not callable(getattr(engine, "import_memory", None)):
            raise LaunchRefused(
                "memory_import_unsupported",
                "This provisioner cannot import memory during setup.",
                audit_error="memory import unsupported",
            )
        try:
            # create() does mkdir + a temp-write + os.replace; off the event loop.
            job = await hc._in_executor(
                functools.partial(
                    store.create,
                    profile=profile,
                    region=region,
                    size_key=size_key,
                    provider_id=provider_id,
                    step_labels=dict(step_labels or ()),
                    login_target=login_target,
                    subnet_id=subnet_id,
                    skip_signin=skip_signin,
                    instance_type=instance_type,
                    launched_by=launched_by,
                    app_install=app_install,
                    expires_at=expires_at,
                    label=label,
                    signin_mode=signin_mode,
                    memory_selection=memory_selection,
                )
            )
        except KeyError as e:  # unknown size
            raise LaunchRefused(
                "invalid_launch_request", str(e).strip("'\""), audit_error=str(e)
            ) from None
        try:
            hc._start_worker(state, job, engine)
        except RuntimeError as exc:
            # Nothing was asked of the cloud yet. Left PENDING, the job would refuse
            # every later launch as running, with no worker to end it.
            await hc._in_executor(store.update, job.id, _no_worker)
            raise LaunchRefused(
                "launch_worker_unavailable",
                "could not start the launch worker; try again",
                503,
                audit_error=f"thread start failed: {exc}",
            ) from None
    return job


def _no_worker(job: lj.LaunchJob) -> None:
    """Settle a job whose worker could not start: failed, and it made nothing."""
    job.status = lj.FAILED
    job.created_nothing = True
    job.error = "could not start the launch worker; try again"


def lane_takes_api_key(state: "DashboardState", provider_id: str) -> bool:
    """Whether an ``api_key`` launch on *provider_id* passes the lane check. Blocking.

    The same engine resolve and the same predicate :func:`start_launch` applies, so the
    answer ``ctx.hosts.providers()`` publishes cannot disagree with the launch. A lane
    whose engine cannot be built answers ``False``: its launch is refused earlier, with
    its own code.
    """
    try:
        engine = _hc()._engine(state, provider_id)
    except Exception:  # noqa: BLE001 - KeyError, LaunchUnavailable: no hand-over here
        return False
    return launch_api_key.engine_takes_api_key(engine)


async def _check_api_key_sign_in(engine: Any) -> None:
    """Refuse an ``api_key`` launch this lane or this computer cannot carry out."""
    if not launch_api_key.engine_takes_api_key(engine):
        raise LaunchRefused(
            launch_api_key.UNSUPPORTED,
            launch_api_key.UNSUPPORTED_TEXT,
            audit_error=launch_api_key.UNSUPPORTED,
        )
    if not await _hc()._in_executor(launch_api_key.has_saved_key):
        raise LaunchRefused(
            launch_api_key.NO_SAVED_KEY,
            launch_api_key.NO_SAVED_KEY_TEXT,
            409,
            audit_error=launch_api_key.NO_SAVED_KEY,
        )


async def cancel_launch(state: "DashboardState", job: lj.LaunchJob) -> lj.LaunchJob:
    """Cancel *job*'s launch and return the job as it is on disk afterwards.

    Under the launch lock: the restart route registers its cancel event and persists
    RUNNING under this same lock, so a cancel cannot slip between those two writes, find
    no event, and terminalize a job whose worker is about to start.
    """
    hc = _hc()
    store = await hc._astore(state)
    async with hc._launch_lock(state):
        ev = _cancels(state).get(job.id)
        if ev is not None:
            # On the file before the answer: a restart before the worker acts on the
            # event would otherwise resume the launch with the cancel gone.
            await hc._in_executor(store.keep_request, job.id, "cancel_requested")
            ev.set()
        else:
            # No worker in this process owns a job the file still calls active, so
            # setting an event would cancel nothing. Terminalize it here instead,
            # after a fresh read: a worker finishing across the await saves its result
            # and THEN pops its event, and writing the stale copy would overwrite a
            # completed launch with `cancelled` and drop the instance id it recorded.
            fresh = await hc._in_executor(store.get, job.id) or job
            if not fresh.terminal:
                for step in fresh.steps:
                    if step.state == lj.STEP_ACTIVE:
                        step.state = lj.STEP_FAILED
                fresh.status = lj.CANCELLED
                fresh.signin = None
                fresh.error = "Cancelled — no setup was running for this job on this gateway."
                await hc._in_executor(store.save, fresh)
    return await hc._in_executor(store.get, job.id) or job


def _built_in_jobs(
    jobs: Sequence[lj.LaunchJob], tag: str, profile: str, region: str
) -> list[lj.LaunchJob]:
    """The built-in lane's jobs for *tag* in the asked place; an empty *profile* or
    *region* matches any, as the lanes with their own teardown treat them."""
    return [
        j
        for j in jobs
        if j.tag == tag
        and j.provider_id == BUILTIN_PROVISIONER_ID
        and (not profile or j.profile == profile)
        and (not region or j.region == region)
    ]


def _rebuilt_since(stack_id: str, now: Optional[dict]) -> bool:
    """Whether *now*, the stack the name resolves to, is a later one than *stack_id* in
    the same account and Region. A crew deleted and launched again under its tag by the
    CLI writes no job, so the older job's id names a stack that is gone."""
    live = str((now or {}).get("StackId") or "")
    return bool(live) and live != stack_id and live.split(":")[:5] == stack_id.split(":")[:5]


def _keep_source_left(state: "DashboardState", jobs: Sequence[lj.LaunchJob]):
    """A callback that writes an undeleted archive's sentence on *jobs* (``source_left``).

    A crew launched from a terminal has no job, so its sentence goes to the bell."""

    def keep(sentence: str) -> None:
        if not jobs:
            state.notify("update", "Source archive left in S3", sentence, channel="system.agent")
            return
        store = getattr(state, "cloud_launch_store", None)
        if store is None:
            return
        for job in jobs:
            try:
                store.update(job.id, lambda j: setattr(j, "source_left", sentence))
            except OSError as exc:
                _hc().logger.warning("Could not record a source left on %s: %s", job.id, exc)

    return keep


#: The ``refresh`` frame kind that tells an open Remote Crew panel to re-read its launches
#: and crews: a finished launch is polled by nothing.
CLOUD_LAUNCHES_KIND = "cloud_launches"


def announce_launch_change(state: "DashboardState") -> None:
    """Tell every open panel a launch record changed. On the event loop; kind only, no data."""
    if push := getattr(state, "push_refresh", None):
        push(CLOUD_LAUNCHES_KIND)


def destroy_crew(
    state: "DashboardState",
    jobs: Sequence[lj.LaunchJob],
    tag: str,
    profile: str,
    region: str,
    lane: str,
    *,
    sync_teardown: bool = False,
    stack_id: str = "",
) -> dict:
    """Delete the crew carrying *tag* on *lane*. Blocking: callers run it off the loop.

    *jobs* is one snapshot of the job store, read by the caller; *lane* is the lane that
    created the crew, from that snapshot, never from a caller. On a lane with its own
    teardown the crew's job is found by *tag* and *lane*, and is torn down in its own
    profile and region; an empty *profile* or *region* takes the job's, and one that differs
    raises ``ValidationError`` with nothing deleted. The answer then names the job's
    ``profile`` and ``region``. On the built-in lane a
    *stack_id* makes the lookup, the delete and the wait after it name that one stack,
    never one rebuilt under the same name, nor one in another account a re-pointed
    profile now names. An app's host passes its own; with none passed (the owner's
    delete) it is the id kept by the one launch job for *tag* in the asked place, and
    the answer then names that job's ``profile`` and ``region``. A crew with no such id
    is deleted by name. A crew whose name now resolves to a later stack in the same
    account and Region (:func:`_rebuilt_since`) is deleted by that stack's id.

    A stack found already gone is cleaned up before this returns; else the cleanup
    waits off the caller's thread for the delete to confirm.
    """
    hc = _hc()
    if lane != BUILTIN_PROVISIONER_ID:
        # A lane that owns its own teardown. The engine is the only thing that knows
        # what this crew is made of, and it removes the compute, the enrolment and the
        # crew's secret in one call.
        engine = hc._engine(state, lane)
        # The job is the crew's identity: a request that leaves the place out deletes the
        # job's own, and one that names another place deletes nothing.
        job = next((j for j in jobs if (j.tag, j.provider_id) == (tag, lane)), None)
        if job is not None:
            for field, asked, own in (
                ("profile", profile, job.profile),
                ("region", region, job.region),
            ):
                if asked and asked != own:
                    raise ValidationError(
                        field, f"the crew {tag} was launched with {field} {own!r}, not {asked!r}"
                    )
        ok = bool(
            lj._teardown_job(engine, job)
            if job is not None
            else engine.teardown(tag=tag, profile=profile, region=region)
        )
        # The registry row still has to go, exactly as the built-in path's watcher does
        # it, and the id comes from the job rather than the caller.
        # The crew's own job, never another lane's that carries the same tag.
        registered = job.instance_id if job is not None else ""
        if ok and registered:
            hc.connect_mod.unregister_instance(registered)
        out: dict = {"ok": ok, "cleanup": "done" if ok else "skipped", "provisioner_id": lane}
        if job is not None:
            # The place the teardown ran in, for the caller's record of the delete.
            out.update(profile=job.profile, region=job.region)
        return out
    # The instance id drives the registry cleanup below, and `unregister_instance`
    # matches it against EVERY registered box (by ssm_target, ssh_host or id) with no
    # cross-check against this tag. Accepting it from the caller would let a mismatched
    # value silently remove a *different*, still-living crew's registration. The server
    # derives it: from the stack itself, BEFORE the delete, because the outputs are
    # unreadable once the stack is gone.
    owned = None
    if not stack_id:
        found_jobs = _built_in_jobs(jobs, tag, profile, region)
        if len(found_jobs) == 1:
            owned = found_jobs[0]
            if owned.stack_id:
                profile, region = profile or owned.profile, region or owned.region
                # A lookup that fails ends the delete here: going on by the job's id would
                # read a live rebuilt crew as already gone.
                now = hc.ec2.find_stack(tag, profile, region)
                if _rebuilt_since(owned.stack_id, now):
                    # The job is of an earlier crew. The stack just found is the one to
                    # delete, by its own id.
                    owned, stack_id = None, str(now["StackId"])
                else:
                    stack_id = owned.stack_id
    by_id = hc.ec2.by_id(stack_id)
    iid = ""
    status = ""
    try:
        found = hc.ec2.describe(tag, profile, region, **by_id)
        iid, status = str(found.get("instance_id") or ""), str(found.get("stack_status") or "")
    except Exception as e:  # noqa: BLE001 - describe shells out; any failure skips it
        # Deliberately NOT falling back to a caller-supplied id: an empty id skips the
        # unregister, leaving a stale registry row the user can see and remove.
        hc.logger.warning("Could not resolve the instance id for %s: %s", tag, e)
    if not iid:
        # `describe` cannot answer once the stack is gone, which is exactly the retry
        # case after a teardown was cut short. The launch job that created this tag
        # persists its instance id: server-owned state, never caller input.
        # Only the job that owns this crew: by id the one that created that stack, else
        # the one job for the tag in the asked place. Another job may carry the tag.
        if stack_id:
            iid = next(
                (
                    j.instance_id
                    for j in jobs
                    if j.tag == tag and j.instance_id and j.stack_id == stack_id
                ),
                "",
            )
        elif owned is not None:
            iid = owned.instance_id
    # Issue the delete and return; do not block on DELETE_COMPLETE (minutes).
    out = hc.ec2.destroy(tag, profile, region, wait=False, **by_id)
    # The registry entry and the uploaded source go only once the delete confirms: a
    # stack that later reaches DELETE_FAILED would leave a live crew whose registration
    # and source archive were already thrown away.
    keep: dict = {}
    mine = [
        j
        for j in _built_in_jobs(jobs, tag, profile, region)
        if not stack_id or j.stack_id == stack_id
    ]
    source_left = _keep_source_left(state, mine)
    if stack_id:
        # The archive's key is the tag, and this delete names one stack. While that stack
        # is there no other can carry the tag, so the archive is this host's: it goes now.
        # After the wait it could be the one of a crew rebuilt under the tag. For an app's
        # host, a stack that was gone or already going keeps it for the same reason. The
        # host has read it: an app's host is torn down only once its launch ended. The
        # owner's own delete also takes the archive of a stack found gone, once the name
        # is seen to hold no other.
        keep = {"delete_source": False}
        gone = bool(out.get("already_absent"))
        if owned is None:
            discard = bool(status) and not status.startswith("DELETE_") and not gone
        else:
            discard = not gone or _name_is_free(tag, profile, region)
        if discard:
            left = hc._delete_uploaded_source(tag, profile, region)
            if left:
                source_left(left)
    else:
        keep = {"on_source_left": source_left}
    # A stack already gone has nothing to wait for: its registry row goes before the
    # caller records the host removed, so a restart cannot keep the row.
    inline = sync_teardown or bool(out.get("already_absent"))
    hc._start_teardown_watch(tag, profile, region, iid, sync=inline, **by_id, **keep)
    out["cleanup"] = "pending"
    out.update(profile=profile, region=region)
    return out


def _name_is_free(tag: str, profile: str, region: str) -> bool:
    """Whether no stack holds *tag*'s name now; ``False`` when AWS cannot say."""
    hc = _hc()
    try:
        return hc.ec2.find_stack(tag, profile, region) is None
    except Exception as exc:  # noqa: BLE001 - keep the archive
        hc.logger.warning("Could not check the name %s after a delete: %s", tag, exc)
        return False


__all__ = [
    "ALREADY_RUNNING",
    "UNREADABLE_RECORD",
    "LaunchRefused",
    "cancel_launch",
    "destroy_crew",
    "start_launch",
]
