"""Durable, non-interactive launch jobs for the cloud launcher in the dashboard.

The CLI wizard (:mod:`cloud.wizard`) is stdin-interactive and streams progress to
the terminal. The dashboard needs the *same* provisioning flow as a **background
job** whose progress — including the device-code sign-in prompt — is structured
state persisted to disk. That lets the UI render it, lets the user navigate away
and come back, and lets it survive a gateway restart (the on-disk state is the
source of truth).

This module owns three things and deliberately NOTHING else (no HTTP — that is
``handlers_cloud.py`` in the next stage — and no ``ui.*`` terminal printing):

* the job state model — :class:`LaunchJob`, :class:`LaunchStep`,
  :class:`SigninPrompt`, and the status/step-state constants, defined in
  :mod:`cloud.launch_job_model` and served from this module;
* :class:`LaunchJobStore`, a disk-backed store (one JSON file per job, atomic
  writes, ``KIROCREW_HOME``-aware via ``config_dir()``);
* :func:`run_launch`, the orchestrator that drives the tested ``cloud/`` engine
  through the steps and persists state after every transition.

The engine is injected (:class:`LaunchEngine`) so the orchestration is unit
tested against a fake — no AWS calls in tests.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, List, Literal, Mapping, Optional, Protocol

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.cloud import iam, instance_types, launch_api_key, sizes
from kiro_crew.cloud.launch_failure_log import clip_words, failure_log_text, scrub_home

# The job's state model lives in ``launch_job_model``; every name is served here too,
# so callers and tests keep this module's path.
from kiro_crew.cloud.launch_job_model import (  # noqa: F401 - re-exported
    _COMMIT_ID_RE,
    _STEP_LABELS,
    AWAITING_SIGNIN,
    CANCELLED,
    DONE,
    FAILED,
    LANE_NOTE,
    PENDING,
    RUNNING,
    STEP_ACTIVE,
    STEP_CONNECT,
    STEP_DONE,
    STEP_FAILED,
    STEP_IMPORT,
    STEP_PENDING,
    STEP_PREFLIGHT,
    STEP_PROVISION,
    STEP_SIGNIN,
    STEP_SKIPPED,
    TERMINAL,
    UNREADABLE_TARGET_ERROR,
    LaneState,
    LaunchJob,
    LaunchStep,
    SigninPrompt,
    _commits_field,
    _count_field,
    _names_field,
    _signin_mode,
    _time_field,
    default_steps,
    new_tag,
)

# The sign-in step's skip lives in ``launch_signin_skip``; every name is served here too.
from kiro_crew.cloud.launch_signin_skip import (  # noqa: F401 - re-exported
    _SKIPPED_SIGNIN,
    ABORT_UNCONFIRMED_NOTE,
    SIGNIN_SKIPPED_DETAIL,
    SKIP_ABORT_UNCONFIRMED_DETAIL,
    SigninSkip,
    _EitherSet,
    _SkippedSignin,
)
from kiro_crew.cloud.login_target import KiroLoginTarget
from kiro_crew.config.loader import config_dir
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

logger = logging.getLogger(__name__)

#: The handle of a sign-in step a restart found done: nothing is started again.
_SIGNED_IN_BEFORE = _SkippedSignin()


def _remove_it(job: "LaunchJob") -> str:
    """How to remove what a launch may have left: an app's host, or the owner's crew."""
    if job.launched_by:
        return (
            "Remove the host again from the app that launched it; if that keeps failing, "
            "the owner can delete it in the cloud account and then forget the record"
        )
    return "Delete it from your crews — or with the CLI — so it stops billing"


def _check_it(job: "LaunchJob") -> str:
    """Where to look for what a launch may have left."""
    if job.launched_by:
        return "Check the host in the app that launched it"
    return "Check your crews"


def _whole_text(exc: BaseException) -> str:
    """*exc*'s whole text: a provider error's own detail or stderr, which its message cuts."""
    for name in ("detail", "stderr"):
        value = getattr(exc, name, "")
        if isinstance(value, str) and value.strip():
            return value
    return str(exc)


def _note_tag_checked(job: "LaunchJob", store: "LaunchJobStore") -> None:
    """Write that *job*'s fresh tag was checked free, to disk, before its create call runs.

    A write that fails raises, so the create does not run, and leaves the tag unchecked.
    """
    job.tag_unchecked = False
    try:
        store.save(job, durable=True)
    except BaseException:
        job.tag_unchecked = True
        raise


#: Why an app's host with no stack id is not rolled back by itself.
NO_STACK_ID_ROLLBACK = (
    "Kiro Crew kept no stack id for this launch, so it does not delete the stack by itself"
)


#: Why an app's launch a restart stopped before its stack's id was kept does not go on.
NO_STACK_ID_RESUME = (
    "Kiro Crew restarted during this setup before it kept the stack's id, so it does not "
    "take a stack it finds by name for this launch."
)


def _note_stack_id(job: "LaunchJob", store: "LaunchJobStore", stack_id: str) -> None:
    """Write the id of the stack *job*'s create call made, to disk, as soon as it is read.

    A failed write of an id keeps it in memory for the next save. Clearing it ("", the
    stack it named was deleted for a retry) must reach the disk before the next create,
    so a failed write raises: the retry ends, and a restart never reads the deleted id.
    """
    job.stack_id = stack_id
    try:
        store.save(job, durable=True)
    except Exception as exc:  # noqa: BLE001 - the next save of the job writes it
        if not stack_id:
            raise
        logger.warning("could not write the stack id of launch %s: %s", job.id, exc)


def _stack_kw(method: Callable[..., object], job: "LaunchJob") -> dict:
    """``stack_id=`` for an engine *method* that takes it, when *job* kept one."""
    return (
        {"stack_id": job.stack_id} if job.stack_id and _accepts_keyword(method, "stack_id") else {}
    )


def _teardown(engine: "LaunchEngine", job: "LaunchJob") -> bool:
    """The engine's rollback delete for *job*, by the stack id it kept when it has one.

    An app's host without one is not deleted (``LaunchJob.may_delete_unattended``): a
    launch that provably created nothing has nothing to delete, and any other raises,
    so the rollback reports it kept and the host stays counted for the owner.
    """
    if not job.may_delete_unattended:
        if job.created_nothing:
            return True
        raise RuntimeError(NO_STACK_ID_ROLLBACK)
    kw = {**_stack_kw(engine.teardown, job), **_lane_kw(engine, job)}
    confirmed = bool(engine.teardown(tag=job.tag, profile=job.profile, region=job.region, **kw))
    if confirmed:
        _discard_source(engine, job)
    return confirmed


def _discard_source(engine: "LaunchEngine", job: "LaunchJob") -> None:
    """Delete what a launch uploaded for *job*, once its rollback confirmed the delete.

    For an engine with an optional ``discard_source(tag, profile, region) -> str``; what
    it could not delete is kept on the job (``source_left``).
    """
    discard = getattr(engine, "discard_source", None)
    if discard is not None and job.tag:
        left = discard(tag=job.tag, profile=job.profile, region=job.region)
        job.source_left = left or job.source_left


def _drop_unchecked_tag(job: "LaunchJob") -> None:
    """Forget *job*'s tag when its check never passed: no create ran, and the name may be
    another launch's, so nothing may roll back, resume or remove by it."""
    if job.tag_unchecked and job.tag:
        job.tag = ""
        job.created_nothing = True


def stopped_before_tag_check(job: "LaunchJob") -> bool:
    """Whether *job* was stopped mid-provision before its fresh tag was checked free."""
    return job.tag_unchecked and job.step(STEP_PROVISION).state == STEP_ACTIVE


def _settle_unchecked(job: "LaunchJob") -> None:
    """End *job*, stopped before its tag check: no create ran, and the tag may be another
    launch's, so it keeps no tag and nothing rolls back, resumes or removes by it."""
    job.tag = ""
    job.created_nothing = True
    job.signin = None
    job.step(STEP_PROVISION).state = STEP_FAILED
    job.status = CANCELLED if job.cancel_requested else FAILED
    job.error = (
        "Kiro Crew stopped before this launch checked its name, so nothing was created. "
        "Launch again."
    )


def _keep_detail(job: "LaunchJob", text: str) -> None:
    """Add *text* in full to the job's Details, after what is there."""
    text = scrub_home(text.strip())
    if text and text not in job.error_detail:
        job.error_detail = f"{job.error_detail}\n{text}".strip()


def _resource_noun(job: "LaunchJob") -> str:
    """What a launch created, for the user-facing rollback and reap messages.

    The built-in lane creates a CloudFormation stack and the messages have always
    said so; a provisioner from the ``remote_provisioners`` seam creates whatever
    it creates (a DevSpace, a task), and calling that an "EC2 stack" would send the
    user to the wrong console to clean it up.
    """
    return "EC2 stack" if job.provider_id == BUILTIN_PROVISIONER_ID else "instance"


class LaunchCancelled(Exception):
    """Raised internally when a cancel is requested between steps, or inside the
    sign-in wait (the one step that polls the cancel flag). Provisioning does NOT
    observe it mid-flight: a cancel during it is acted on when ``provision`` returns
    or raises (the EC2 engine ends its deploy on the cancel, so that is at once) —
    and the stack it created is then rolled back rather than abandoned."""


class RegistrationUnavailable(Exception):
    """An engine's ``register`` could not add the crew, and the launch stands anyway.

    The narrow case where a failed connect step must NOT fail the launch: the
    compute exists, it is billing, and the only thing missing is the registry row.
    An engine raises this when it can say that positively — the crew list can be
    repaired from Settings, the running crew cannot be recovered from a red card
    that reports the launch itself as failed.

    Distinct from every other exception a register may raise, which stays fatal.
    ``RealLaunchEngine.register`` raises a plain ``RuntimeError`` on purpose: for
    the EC2 lane a missing row means an instance the user was told about and
    cannot see, so that one fails the launch. The difference is not which lane it
    is, it is whether the engine knows the launch is sound; this type is how an
    engine says so, and an engine that raises anything else has not said it.
    """


# ── Disk-backed store ────────────────────────────────────────────────────────
_JOB_ID_OK = frozenset("abcdef0123456789-")
# Job ids are generated as exactly this many hex chars; the store validates the
# exact length so a caller-supplied over-long id can't reach the filesystem.
_JOB_ID_LEN = 12


def _new_job_id() -> str:
    return uuid.uuid4().hex[:_JOB_ID_LEN]


class LaunchJobStore:
    """One JSON file per job under ``<config_dir>/run/cloud-launch-jobs/``.

    Under ``run/`` deliberately: that tree is on the sensitive-path floor
    (``security._SENSITIVE_HOME_DIRS``), so agent file tools cannot read it. A job
    that is AWAITING_SIGNIN persists the device-login URL and code — a credential
    that, from a plain ``config_dir()`` subtree, a prompt-injected same-UID agent
    could read and use to complete the sign-in. The gateway's own writers (this
    store) open the path directly and do NOT route through that gate, so persistence
    still works.

    Atomic writes (temp + ``os.replace``) so a crash mid-write never corrupts a
    job. A fresh ``LaunchJobStore`` reading the same root sees all persisted
    jobs — that is the durability the "navigate away / restart" requirement
    needs. ``root`` is injectable for tests.
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        if root is not None:
            self._root = root
        else:
            # config_dir() is called (not imported) late, so a KIROCREW_HOME
            # override — per-test isolation, a non-default home — is honoured.
            # Under run/ (a sensitive-path-floor tree) because a job awaiting
            # sign-in holds the device-login URL+code; see the class docstring.
            self._root = config_dir() / "run" / "cloud-launch-jobs"
        self._lock = threading.RLock()
        # Job ids a worker in THIS process is driving. Ownership is what makes
        # reap_orphans() safe: without it, constructing a second store would
        # terminalize launches that are still running here.
        self._owned: set = set()
        # job id -> the ``*_requested`` flags keep_request recorded for it.
        self._requests: dict = {}
        # job id -> when keep_removal_request recorded that its host was asked to go.
        self._removals: dict[str, float] = {}
        # job id -> when its host was confirmed gone, as a save here wrote it.
        self._removed: dict[str, float] = {}

    @property
    def root(self) -> Path:
        return self._root

    def _path(self, job_id: str) -> Path:
        # Job ids are our own fixed-length hex uuids; validate the EXACT shape so a
        # caller-supplied id (the {id} path param on launch GET/cancel/signin) can
        # neither escape the store dir NOR blow the filename-length limit. Without the
        # length bound a charset-valid but over-long id (e.g. 300 hex chars) reaches
        # Path.exists() and raises ENAMETOOLONG — an HTTP 500 instead of a clean 404
        # (get() maps this ValueError to None → the handler's not-found path).
        if (
            not job_id
            or len(job_id) != _JOB_ID_LEN
            or any(c not in _JOB_ID_OK for c in job_id.lower())
        ):
            raise ValueError(f"invalid job id {job_id!r}")
        return self._root / f"{job_id}.json"

    def create(
        self,
        *,
        profile: str,
        region: str,
        size_key: str,
        provider_id: str = BUILTIN_PROVISIONER_ID,
        step_labels: Optional[Mapping[str, str]] = None,
        login_target: Optional[KiroLoginTarget] = None,
        subnet_id: str = "",
        skip_signin: bool = False,
        instance_type: str = "",
        memory_selection: tuple[str, str] | None = None,
        launched_by: str = "",
        app_install: str = "",
        expires_at: float = 0.0,
        label: str = "",
        signin_mode: str = launch_api_key.SIGNIN_DEVICE_CODE,
        attach: Optional[Mapping[str, object]] = None,
    ) -> LaunchJob:
        """Build + persist a fresh PENDING job.

        With *attach*, the record of a machine that is attached and not launched: DONE, in
        no region, and complete in its first write.

        The size key is validated up front ONLY for the built-in EC2 provisioner:
        ``sizes.py`` is the EC2 instance-type ladder, and another provisioner's
        ``size_key`` is that provisioner's own shape vocabulary (a DevSpace
        instance type, a Fargate cpu/memory pair), which its engine validates in
        ``provision``. Rejecting it here against the EC2 table would refuse every
        non-EC2 launch.

        ``login_target`` is the Kiro identity the crew signs in as; ``None`` is
        the default (Builder ID) target, exactly the pre-field behaviour.

        A custom ``instance_type`` is the size the launch uses, so the job records
        ``size_key`` as ``instance_types.CUSTOM_TIER_KEY`` rather than the tier the
        form happened to have selected.
        """
        if instance_type:
            size_key = instance_types.CUSTOM_TIER_KEY
        elif provider_id == BUILTIN_PROVISIONER_ID:
            sizes.get_tier(size_key)  # raises KeyError with the valid set if unknown
        job = LaunchJob(
            id=_new_job_id(),
            profile=profile,
            region=region if attach else region or _default_region(),
            size_key=size_key,
            provider_id=provider_id,
            status=DONE if attach else PENDING,
            attach=dict(attach or {}),
            steps=default_steps(step_labels),
            login_target=login_target or KiroLoginTarget(),
            subnet_id=subnet_id,
            signin_skipped=skip_signin,
            instance_type=instance_type,
            launched_by=launched_by,
            app_install=app_install,
            expires_at=expires_at,
            label=label,
            # The built-in EC2 engine checks a fresh tag before its create.
            tag_unchecked=provider_id == BUILTIN_PROVISIONER_ID,
            signin_mode=_signin_mode(signin_mode),
        )
        if memory_selection is not None:
            job.memory_selection = memory_selection
            job.steps.append(LaunchStep(STEP_IMPORT, "Import memory into the new Crew"))
        # Claim ownership BEFORE the file exists. `reap_orphans` spares only jobs this
        # process owns, and it runs off the event loop: a reap already in flight can
        # list the job dir at any moment. Adopting in the worker instead leaves a
        # window between this save() and that adopt() where a concurrent reap sees a
        # non-terminal, unowned job and terminalizes a launch that is about to start —
        # which also clears the "already running" guard, so the user retries and pays
        # for a second stack.
        self.adopt(job.id)
        self.save(job)
        # A new launch replaces the card of an earlier failed one on its lane, so a
        # failed record there that left nothing behind has no reader left: drop it
        # rather than keep one per failure. Only this lane's: the caller was checked
        # for it alone. Records that may still name a machine or a crew stay, and a
        # record that cannot be removed now waits for the next launch. An app's
        # record is the app's to read (``ctx.hosts``): only the sweep retires it, a day
        # after it was removed.
        for old in self.list():
            if (
                old.id != job.id
                and old.provider_id == provider_id
                and old.left_nothing
                and not old.launched_by
                and not launched_by
            ):
                try:
                    self.delete(old.id)
                except OSError as exc:
                    logger.warning("could not remove failed launch record %s: %s", old.id, exc)
        return job

    def save(self, job: LaunchJob, *, durable: bool = False) -> None:
        """Write *job*'s file; *durable* syncs it to disk before returning."""
        with self._lock:
            for flag in self._requests.get(job.id, ()):
                setattr(job, flag, True)
            # A worker saves its own copy, which can be older than a removal: neither the
            # ask nor the confirmation is lost to it.
            job.removed_at = job.removed_at or self._removed.get(job.id, 0.0)
            asked = self._removals.get(job.id, 0.0)
            job.removal_requested_at = job.removal_requested_at or asked or job.removed_at
            if job.removed_at:
                self._removed[job.id] = job.removed_at
                self._removals.pop(job.id, None)
            job.updated_at = time.time()
            # A parked job holds the device-code prompt (verification URL + user
            # code) until the human approves it. Under the default umask 022 that
            # would land as 0644 and any other local account could read the code
            # and redeem the sign-in, so the file is written 0600 and the
            # directory is owner-only.
            mkdirs_owner_only(self._root)
            if platform_compat.IS_POSIX:
                # mode= only applies when mkdir creates the directory, so tighten
                # an existing one too (a store written by an earlier build is
                # 0755). POSIX-only: Windows ignores these bits, and the cloud
                # routes are POSIX-only anyway (see handlers_cloud._guard).
                #
                # The scanner's rule calls 0o700 "widely permissive" and suggests
                # 0o644, which is backwards for a DIRECTORY holding a short-lived
                # credential: 0o644 would drop owner-execute (making it
                # untraversable) and add world-read. 0o700 IS the restrictive mode,
                # which is why the finding is suppressed on the line below.
                try:
                    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501
                    os.chmod(self._root, 0o700)
                except OSError:  # e.g. not the owner — the 0600 file mode still holds
                    pass
            atomic_write(
                self._path(job.id),
                json.dumps(job.to_dict(), indent=2),
                mode=0o600,
                fsync=durable,
            )
            if durable:
                # The rename lives in the directory: sync it too, so a power loss cannot
                # bring the previous record back. A failed sync raises.
                fsync_dir(self._root)

    def get(self, job_id: str) -> Optional[LaunchJob]:
        try:
            path = self._path(job_id)
        except ValueError:
            return None
        return self._read(path)[0]

    def _read(self, path: Path) -> "tuple[Optional[LaunchJob], bool]":
        """The job in *path*, and whether the file exists but holds no readable job.

        Unreadable covers every way an existing file yields no job: a read that
        keeps failing, bytes that are not UTF-8, bad JSON (a file cut short),
        JSON that is not an object, and an object with a field of the wrong type.
        Each leaves the record's status unknown, so
        it may be a launch still running. A file that is gone is absent, not
        unreadable. Temp files from :func:`atomic_write` end in ``.tmp``, so a
        save in progress never shows here as a cut-short ``.json``.

        One read answers both, so a caller that needs the jobs and the unreadable
        records sees the same bytes for each file rather than two scans a
        concurrent save() can land between.
        """
        # Retry a transient read failure. A concurrent save() replaces this file via
        # os.replace; on Windows a read that collides with the in-progress replace
        # raises a sharing violation (an OSError), and without this list() would then
        # silently DROP an in-flight job — e.g. listing crews while a launch worker is
        # persisting its progress. POSIX replace is atomic and reads never error, so
        # this loop only ever fires on Windows. Bounded, then give up.
        raw = None
        for attempt in range(5):
            if not path.exists():
                return None, False
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                break
            except OSError as e:
                if attempt == 4:
                    logger.warning("Failed to read launch job %s: %s", path, e)
                    return None, True
                time.sleep(0.02 * (attempt + 1))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                # Skip the job, and say so: the record's status is now unknown.
                logger.warning("Failed to parse launch job %s: %s", path, e)
                return None, True
        if not isinstance(raw, dict):
            logger.warning("Launch job %s is not a JSON object", path)
            return None, True
        try:
            return LaunchJob.from_dict(raw), False
        except (TypeError, ValueError, AttributeError, OverflowError) as e:
            # A field of the wrong JSON type (a null timestamp, a step that is not an
            # object) leaves the status unknown just as bad JSON does, so it is reported
            # the same way rather than raising out of every list() and snapshot().
            logger.warning("Launch job %s has a field of the wrong type: %s", path, e)
            return None, True

    def snapshot(self) -> "tuple[list, List[str]]":
        """Every readable job, newest first, and the ids of job files that cannot be read.

        Both come from ONE read of each file. A decision that needs both -- launch
        admission, the lane of a crew -- must take them from here: two separate
        scans let a worker's save() rewrite a file between them, so a running job
        could be skipped by one and missed by the other.
        """
        if not self._root.exists():
            return [], []
        jobs: list = []
        unreadable: List[str] = []
        for p in self._root.glob("*.json"):
            job, cannot_read = self._read(p)
            if job is not None:
                jobs.append(job)
            elif cannot_read:
                unreadable.append(p.stem)
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs, sorted(unreadable)

    def list(self) -> list:
        return self.snapshot()[0]

    def unreadable_ids(self) -> List[str]:
        """Ids of job files that exist but hold no readable job, which :meth:`list` skips.

        Launch admission refuses while one exists: such a record may be a launch
        still in progress, and :meth:`list` cannot show its status. A caller that
        also needs the jobs takes both from :meth:`snapshot`.
        """
        return self.snapshot()[1]

    def adopt(self, job_id: str) -> None:
        """Record that a worker in *this* process is driving ``job_id``.

        :meth:`reap_orphans` uses this to tell "running, and someone is on it"
        apart from "the file says running but its worker died with the process".
        """
        with self._lock:
            self._owned.add(job_id)

    def disown(self, job_id: str) -> None:
        """Undo :meth:`adopt` for a worker that never started."""
        with self._lock:
            self._owned.discard(job_id)

    def update(
        self, job_id: str, change: Callable[["LaunchJob"], None], *, durable: bool = False
    ) -> Optional["LaunchJob"]:
        """Apply *change* to the job's file under the store's writer lock; ``None`` when absent.

        The read, the change and the save hold one lock, so a worker's save cannot land
        between them and be overwritten by a copy read before it. *durable* is
        :meth:`save`'s: the change is on disk before this returns.
        """
        with self._lock:
            try:
                job, unreadable = self._read(self._path(job_id))
            except ValueError:
                return None
            if unreadable:
                # Not a record someone deleted: a change it cannot read is not applied.
                raise OSError(f"launch job {job_id} cannot be read")
            if job is None:
                return None
            change(job)
            self.save(job, durable=durable)
            return job

    def save_signin(self, job: LaunchJob) -> None:
        """Save a sign-in worker's copy of *job*, with the pods the file names now.

        A pod's ``down`` can end while the sign-in runs, after the worker took its copy.
        """
        with self._lock:
            now, unreadable = self._read(self._path(job.id))
            if unreadable:
                raise OSError(f"launch job {job.id} cannot be read")
            if now is not None:
                job.app_pods, job.app_pod_tips = now.app_pods, now.app_pod_tips
            self.save(job)

    def keep_request(
        self, job_id: str, flag: Literal["cancel_requested", "skip_requested"]
    ) -> None:
        """Write *flag* to the job's file.

        The worker driving the job saves its own copy, which lacks the flag, after
        every step and progress line, so :meth:`save` sets it again on every later
        write from this process; a restart after any of them still finds it.
        """
        with self._lock:
            self._requests.setdefault(job_id, set()).add(flag)
            job = self.get(job_id)
            if job is not None:
                self.save(job)

    def keep_removal_request(self, job_id: str, at: float) -> Optional["LaunchJob"]:
        """Write that the job's host was asked to go at *at*, unless an earlier ask is
        written; return the job, ``None`` when absent.

        As with :meth:`keep_request`, a running launch's worker saves its own copy, which
        lacks the field, so :meth:`save` writes it again on every later save from this
        process. It is apart from ``cancel_requested``: the owner's cancel may stop only a
        sign-in retry, and the host it signs in to stays. Raises ``OSError`` when the file
        exists but cannot be read, which is not a record the owner forgot.
        """
        with self._lock:
            added = job_id not in self._removals
            self._removals.setdefault(job_id, at)
            try:
                job, unreadable = self._read(self._path(job_id))
            except ValueError:
                job, unreadable = None, False
            if unreadable:
                if added:
                    self._removals.pop(job_id, None)
                raise OSError(f"launch job {job_id} cannot be read")
            saved = False
            try:
                if job is not None:
                    self.save(job)
                    saved = True
            finally:
                # An ask the file does not hold was never made: no later save may write it.
                if added and not saved:
                    self._removals.pop(job_id, None)
            return job

    def interrupted_launches(self) -> List[LaunchJob]:
        """Unowned, unfinished jobs a restart stopped after provisioning began.

        Each may have left a stack that is still being created, or one that finished and
        bills without a crew row, so a worker can pick the launch back up instead of
        :meth:`reap_orphans` failing it. A job whose crew connected is not one of them.
        """
        return [
            job
            for job in self.list()
            if job.id not in self._owned
            and not job.terminal
            and job.step(STEP_PROVISION).state != STEP_PENDING
            and job.step(STEP_CONNECT).state != STEP_DONE
        ]

    def reap_orphans(self) -> List[str]:
        """Terminalize non-terminal jobs that no worker in this process owns.

        A launch runs on a daemon thread, so a gateway restart takes the worker
        with it while the on-disk job stays ``running`` forever: the UI shows a
        progress card that can never advance, and a cancel would find no thread
        to signal. Marking those jobs failed on load is what keeps the persisted
        state honest — the stack itself may well have finished in AWS, so the
        message points at the crew list rather than claiming nothing happened.
        The dashboard first resumes each of :meth:`interrupted_launches` whose
        engine can (a worker then owns it), so this never sees those.

        A cancelled job whose provision step is still ``active`` lost its rollback
        to a restart, so that step is failed with a "may still be billing" error.

        Call once per process, after the store is constructed. Returns the ids
        reaped, for logging.
        """
        reaped: List[str] = []
        for job in self.list():
            if job.id in self._owned:
                continue
            if stopped_before_tag_check(job):
                _settle_unchecked(job)
                self.save(job)
                reaped.append(job.id)
                continue
            if job.status == CANCELLED and job.step(STEP_PROVISION).state == STEP_ACTIVE:
                job.step(STEP_PROVISION).state = STEP_FAILED
                prior = f"{job.error} " if job.error else ""
                job.error = (
                    f"{prior}Interrupted — Kiro Crew restarted while removing the "
                    f"{_resource_noun(job)} {job.tag}. {_check_it(job)} — it may still "
                    "be running and billing."
                )
                self.save(job)
                reaped.append(job.id)
                continue
            if job.terminal:
                continue
            if (step := job.import_step) and step.state != STEP_DONE:
                step.state = STEP_FAILED
                step.detail = (
                    "Setup was interrupted. Memory import on the new Crew was not confirmed."
                )
                # As the interrupted branch below: no step of a failed job stays
                # active, and the sign-in the restart ended is not offered again.
                for other in job.steps:
                    if other.state == STEP_ACTIVE:
                        other.state = STEP_FAILED
                job.signin = None
                job.status = FAILED
                job.error = step.detail + (
                    f" Check the stack {job.tag} before launching again." if job.tag else ""
                )
                self.save(job)
                reaped.append(job.id)
                continue
            if job.step(STEP_CONNECT).state == STEP_DONE:
                # Only a sign-in RETRY (:func:`run_signin_retry`) is non-terminal
                # after the connect step: the crew is created and registered, so
                # "the stack may still exist, check before retrying" would be wrong
                # and failing the whole job would hide a working crew behind a red
                # card. Park it back at done, unsigned, so the crew keeps its
                # "Sign in" action.
                signin_step = job.step(STEP_SIGNIN)
                if signin_step.state == STEP_FAILED:
                    # A VERIFIED refusal (the box holds a session for a different
                    # identity) was recorded on the step, and ``run_launch`` saves
                    # the connect step before it sets FAILED -- a restart in that
                    # window lands here. Parking DONE would hide the one failure
                    # whose recovery is an explicit logout, behind a generic
                    # "interrupted". Keep it failed, with its own words. A key
                    # hand-over that did not land is no refusal: ``run_launch`` ends
                    # that one DONE with the step's words, and so does this.
                    key = job.signin_mode == launch_api_key.SIGNIN_API_KEY
                    job.status = DONE if key else FAILED
                    job.error = clip_words(signin_step.detail, 400) or job.error
                    self.save(job)
                    reaped.append(job.id)
                    continue
                for step in job.steps:
                    if step.state == STEP_ACTIVE:
                        step.state = STEP_SKIPPED
                job.status = DONE
                # The device code is KEPT: the remote login is `nohup`'d and outlives a
                # gateway restart, so its code is still live. The card then offers
                # "I approved it -- check now" or "Start over with a new code". A
                # confirmed sign-in has no code; ``run_launch`` clears it earlier.
                #
                # Only mark unconfirmed a sign-in never confirmed: a restart between
                # ``run_launch`` saving the connect step and the terminal status reaches
                # here with signin_detected True, and a working crew must not be badged
                # "Needs sign-in".
                job.error = (
                    ""
                    if job.signin_detected or job.signin_skipped
                    else (
                        "Interrupted — Kiro Crew restarted while the Kiro sign-in was "
                        "running. If you already approved the code, check now; "
                        "otherwise get a new one from the crew."
                    )
                )
                self.save(job)
                reaped.append(job.id)
                continue
            for step in job.steps:
                if step.state == STEP_ACTIVE:
                    step.state = STEP_FAILED
            job.status = FAILED
            job.error = (
                "Interrupted — Kiro Crew restarted while this setup was running. "
                f"The {_resource_noun(job)} may still exist. {_check_it(job)} before retrying."
            )
            job.signin = None
            self.save(job)
            reaped.append(job.id)
        if reaped:
            logger.warning("Terminalized %d orphaned launch job(s): %s", len(reaped), reaped)
        return reaped

    def delete(self, job_id: str) -> bool:
        try:
            path = self._path(job_id)
        except ValueError:
            return False
        # Under the writer lock, so an ``update`` or a kept request that read the job
        # before cannot write it back after it is gone.
        with self._lock:
            try:
                path.unlink()
                gone = True
            except FileNotFoundError:
                gone = False
            # The file is gone: nothing in memory names it again. A failed unlink raised
            # above and keeps them all.
            for held in (self._removals, self._removed, self._requests):
                held.pop(job_id, None)
            self._owned.discard(job_id)
            return gone


# ── Engine injection ─────────────────────────────────────────────────────────
class SigninHandle(Protocol):
    """A started device-code sign-in (mirrors ``login.start_device_login``)."""

    already_logged_in: bool
    url: str
    code: str
    ports: list
    #: A VERIFIED refusal (e.g. the instance already holds a session for a
    #: different identity than the pinned target); empty when the sign-in
    #: started normally. Read with ``getattr`` so older handles still conform.
    error: str

    def wait(self, cancel: threading.Event) -> bool: ...
    def close(self) -> None: ...

    def abort(self) -> bool:
        """Stop the remote login outright, for a CANCELLED sign-in only.

        Distinct from :meth:`close`, which every path calls and which deliberately
        leaves an unconfirmed login polling so a preserved code stays finishable.

        REQUIRED, and each lane answers for itself. A lane that drives a real
        remote login returns whether it is CONFIRMED stopped. A lane with no login
        to stop (``FargateSigninHandle``: no browser, no device-code poller, no
        session) returns ``True`` and says why in its docstring. Nothing is
        inferred from a missing method: a handle that forgets to implement this
        raises into :func:`_abort_signin`, which records "not confirmed stopped"
        -- the safe answer -- rather than treating absence as a clean cancel.
        """
        ...


class LaunchEngine(Protocol):
    """The AWS-touching operations a launch needs, injected for testability."""

    def preflight(self, profile: str, region: str) -> None: ...
    def provision(self, *, tag: str, size_key: str, profile: str, region: str) -> str: ...

    def begin_signin(
        self,
        *,
        instance_id: str,
        profile: str,
        region: str,
        login_target: "KiroLoginTarget | None" = None,
    ) -> SigninHandle: ...
    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None: ...
    def teardown(self, *, tag: str, profile: str, region: str) -> bool: ...


def _begin_signin_with_target(engine: "LaunchEngine", job: "LaunchJob") -> SigninHandle:
    """Call ``engine.begin_signin`` with the job's login target, versioned.

    ``login_target`` is a NEW keyword on the engine contract. The built-in
    engine takes it; a downstream provisioner written against the older
    three-argument shape does not, and must keep working for the default
    (Builder ID) target it always implemented. But when the job carries a
    NON-default target and the engine cannot receive it, silently calling the
    old shape would sign the crew in as the wrong identity — the exact defect
    this field exists to close — so that combination fails loud instead.

    The compatibility decision is :func:`_check_signin_target_supported`, which
    the runner applies at PREFLIGHT — before anything is provisioned or billed.
    By the time this is called the combination is known to be valid, so the
    ``RuntimeError`` below is a programming-error guard, never a runtime path.
    """
    if target_is_unreadable(job):
        # The stored identity could not be parsed, so `job.login_target` is the
        # substituted DEFAULT (Builder ID). Signing in with it would authenticate
        # an org-portal crew against the wrong account and overwrite the original
        # bytes on the next save. The routes refuse before they get here; this is
        # the funnel both workers pass through, so it refuses too rather than
        # trusting every future caller to remember.
        raise RuntimeError(
            "refusing to start a Kiro sign-in: this job's identity target could not be read, "
            "so the sign-in would use the default account instead"
        )
    if _engine_accepts_login_target(engine):
        return engine.begin_signin(
            instance_id=job.instance_id,
            profile=job.profile,
            region=job.region,
            login_target=job.login_target,
        )
    if not job.login_target.is_default:
        raise RuntimeError(_target_unsupported_message(engine, job))
    return engine.begin_signin(instance_id=job.instance_id, profile=job.profile, region=job.region)


def _engine_accepts_login_target(engine: "LaunchEngine") -> bool:
    return _accepts_keyword(engine.begin_signin, "login_target")


def _accepts_keyword(method: Callable[..., object], name: str) -> bool:
    try:
        return name in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


def _show_detail(job: "LaunchJob", store: "LaunchJobStore", step: LaunchStep, text: str) -> None:
    step.detail = text
    store.save(job)


def _provision_detail_writers(
    job: "LaunchJob", store: "LaunchJobStore", step: LaunchStep
) -> "tuple[Callable[[str], None], Callable[[str], None]]":
    """The provision step's two detail writers: the network fallback and the sub-step.

    The step shows the fallback sentence, if any, and the current sub-step on its
    own line below it, so a sub-step never hides the network the launcher picked.
    The two arrive on different threads (``ec2.deploy`` and the engine's poller),
    hence the lock.
    """
    lines = {"fallback": "", "progress": ""}
    lock = threading.Lock()

    def write(key: str, text: str) -> None:
        with lock:
            lines[key] = text
            _show_detail(job, store, step, "\n".join(v for v in lines.values() if v))

    return functools.partial(write, "fallback"), functools.partial(write, "progress")


def _target_unsupported_message(engine: "LaunchEngine", job: "LaunchJob") -> str:
    return (
        f"provisioner {job.provider_id!r} cannot sign in as {job.login_target.describe()}: "
        "its LaunchEngine.begin_signin does not accept login_target. Launch with the "
        "default Builder ID identity, or use a provisioner that supports Identity Center."
    )


def _engine_login_target_refusal(engine: "LaunchEngine", target: "KiroLoginTarget") -> str:
    """The engine's own reason it cannot sign in as ``target``, or ``""``.

    Accepting the ``login_target`` keyword says an engine can RECEIVE a target,
    not that it can honour every one: a Fargate task is credentialed by the API
    key its container starts with and has no sign-in at all, so an Identity
    Center target has nothing to act on there. An engine that knows this about
    itself declares it through an optional ``login_target_refusal(target)``
    method returning a non-empty reason; the built-in EC2 engine, which honours
    every target, has none. Optional so that a downstream engine written before
    this hook keeps its keyword-based contract unchanged.
    """
    probe = getattr(engine, "login_target_refusal", None)
    if probe is None:
        return ""
    try:
        return str(probe(target) or "")
    except Exception:  # pragma: no cover - defensive; a broken probe must not hide the launch
        logger.warning(
            "login_target_refusal probe failed; treating target as accepted", exc_info=True
        )
        return ""


def _check_signin_target_supported(engine: "LaunchEngine", job: "LaunchJob") -> None:
    """Refuse, at preflight, a non-default target the engine cannot honour.

    Provisioning bills an instance the moment it succeeds; discovering only at
    the sign-in step that the engine cannot honour the requested identity would
    strand that instance — provisioned, running, unregistered, and outside
    every teardown arm (which fire only on a provision-step failure). Deciding
    here means the job fails before any resource exists.

    Two engine shapes fail here. One written against the three-keyword
    ``begin_signin`` cannot receive a target at all. One that receives the
    keyword but declares, through ``login_target_refusal``, that this target has
    nothing to act on (see :func:`_engine_login_target_refusal`) is refused with
    its own reason.
    """
    if job.login_target.is_default:
        return
    if not _engine_accepts_login_target(engine):
        raise RuntimeError(_target_unsupported_message(engine, job))
    reason = _engine_login_target_refusal(engine, job.login_target)
    if reason:
        raise RuntimeError(
            f"provisioner {job.provider_id!r} cannot sign in as "
            f"{job.login_target.describe()}: {reason}"
        )


def target_is_unreadable(job: "LaunchJob") -> bool:
    """Whether *job*'s stored identity could not be parsed by this release.

    Reads the ``target_unreadable`` flag :meth:`LaunchJob.from_dict` sets at parse
    time. The error text is a fallback for a job whose flag was lost across a
    boundary that only carries the persisted fields: the flag is authoritative,
    and the text alone was not enough, because :func:`run_signin_retry` clears
    ``job.error`` as routine state before the sign-in starts.
    """
    return bool(getattr(job, "target_unreadable", False)) or job.error.startswith(
        UNREADABLE_TARGET_ERROR
    )


def _mark_signin_skipped(job: "LaunchJob", step: LaunchStep, *, stopped: bool = True) -> None:
    """Record a skipped sign-in: skipped, not failed, and no code left on screen."""
    job.signin_skipped = True
    job.signin_detected = False
    job.signin = None
    step.state = STEP_SKIPPED
    step.detail = SIGNIN_SKIPPED_DETAIL + ("" if stopped else SKIP_ABORT_UNCONFIRMED_DETAIL)


def mark_signed_in(job: "LaunchJob", detail: str = "Signed in.") -> None:
    """Record a CONFIRMED sign-in consistently, wherever it was confirmed.

    Three paths confirm one: the retry's own wait, its already-signed-in answer,
    and the dashboard's re-probe of a preserved code. Setting ``signin_detected``
    alone leaves the rest of the job saying the opposite -- an "Interrupted"
    error from a restart, a connect step still reading "Sign in to Kiro on the
    crew after you connect." A card that says signed in and not signed in at
    once is the state this feature exists to remove, so the normalisation lives
    in one place.
    """
    job.signin_detected = True
    job.signin = None
    # Every error EXCEPT the one that says we could not read the identity. That
    # marker is what keeps the sign-in paths off this job (see
    # :func:`target_is_unreadable`); clearing it here would let the next caller
    # act on the substituted default target, which is the downgrade the marker
    # exists to prevent. A confirmed sign-in does not make the stored bytes
    # readable.
    if not target_is_unreadable(job):
        job.error = (
            job.import_step.detail
            if job.import_step and job.import_step.state == STEP_FAILED
            else ""
        )
    s = job.step(STEP_SIGNIN)
    s.state = STEP_DONE
    s.detail = detail
    c = job.step(STEP_CONNECT)
    if c.state == STEP_DONE:
        c.detail = connect_done_detail(job, signed=True)


def connect_done_detail(job: "LaunchJob", *, signed: bool) -> str:
    """The words under a done connect step: a Lightsail host joins no crew list (its lane
    runs no gateway), so it says the host answered its check; every other lane is in My
    Crews."""
    from kiro_crew.platform.defaults import LIGHTSAIL_PROVISIONER_ID

    if job.provider_id == LIGHTSAIL_PROVISIONER_ID:
        return "The host answered its check."
    if signed:
        return "Added to My Crews."
    return "Added to My Crews. Sign in to Kiro on the crew after you connect."


def _abort_signin(handle: SigninHandle, job: "Optional[LaunchJob]" = None) -> bool:
    """Stop a CANCELLED sign-in's remote login, when the handle can.

    Distinct from ``handle.close()``, which every path calls: an *unconfirmed*
    sign-in deliberately leaves its remote login polling, because that is what
    makes the preserved device code still finishable from the dashboard. Only a
    cancel means the opposite — that no later approval may land.

    Two outcomes, and the lane decides which -- never this function by inference:

    * ``abort()`` returns ``True`` — confirmed stopped, or (``FargateSigninHandle``)
      confirmed there was never a login to stop. Nothing recorded.
    * Anything else, including a raise or a missing method — NOT confirmed. Given
      *job*, records :data:`ABORT_UNCONFIRMED_NOTE` on ``job.error`` (only when
      nothing more urgent is already there), because a login that may still be
      polling is the one outcome an operator has to act on.

    Never raises: the caller is already unwinding a cancellation.
    """
    try:
        # Only True confirms. `None` is not evidence the login died, and a handle
        # that answers nothing has told us nothing. A handle with no `abort` at
        # all raises AttributeError here and is recorded as not confirmed: absence
        # of a stopper is not evidence the login stopped.
        stopped = handle.abort() is True
    except Exception:  # noqa: BLE001 - cleanup on the cancel path
        logger.warning("could not abort the sign-in after cancellation", exc_info=True)
        stopped = False
    if not stopped:
        logger.warning("the remote Kiro login was not confirmed stopped after cancellation")
        if job is not None and not job.error:
            job.error = ABORT_UNCONFIRMED_NOTE
    return stopped


def _rollback_cancelled_stack(
    job: "LaunchJob", store: "LaunchJobStore", engine: "LaunchEngine"
) -> None:
    """Delete the stack a cancelled launch had already created.

    Cancellation is only observed *between* steps, so a cancel during provisioning
    or the sign-in wait would otherwise leave a billing instance missing from the
    crew list. A cancel after the registration step is left to the engine's
    ``teardown``, which knows which resources it stopped.

    Ack, then confirm: the cancelled state is saved BEFORE the delete is awaited,
    and "removed" is written only once AWS confirms, so a delete that later reaches
    DELETE_FAILED is never reported as "Removed". The provision step stays
    ``active`` while the delete runs, so a reader of the saved job can tell the
    removal is still going; it ends ``done`` on a confirmed delete, else ``failed``.

    Best-effort and never raises: this runs while unwinding a cancellation.
    """
    step = job.step(STEP_PROVISION)
    step.state = STEP_ACTIVE
    step.detail = f"Removing {job.tag}…"
    store.save(job)
    # Anything already recorded (e.g. an unconfirmed abort of the remote login)
    # is kept as a prefix rather than overwritten.
    prior = f"{job.error} " if job.error else ""
    try:
        confirmed = _teardown(engine, job)
    except Exception as exc:  # noqa: BLE001 - reported on the job, never propagated
        step.state = STEP_FAILED
        job.error = (
            f"{prior}Cancelled, but the {_resource_noun(job)} {job.tag} could not be removed "
            f"automatically ({clip_words(str(exc), 200)}). {_remove_it(job)}."
        )
        _keep_detail(job, _whole_text(exc))
        logger.warning("Could not roll back stack %s after cancellation: %s", job.tag, exc)
        return
    if confirmed:
        step.state = STEP_DONE
        step.detail = f"Removed {job.tag} after cancellation."
        job.rolled_back = True
        if job.error == ABORT_UNCONFIRMED_NOTE:
            # The note warns that a login left polling could still sign the crew
            # in. The instance it would poll from is confirmed gone, so there is
            # no poller and nothing to check: keep the card from telling the user
            # to inspect a machine that is gone.
            job.error = ""
        return
    step.state = STEP_FAILED
    job.error = (
        f"{prior}Cancelled, and the delete of {_resource_noun(job)} {job.tag} was requested but "
        f"did NOT confirm (it may be DELETE_FAILED). {_check_it(job)} — it may still be "
        "running and billing."
    )
    logger.warning("Rollback of %s did not confirm deletion", job.tag)


#: What a lane's teardown may take from its ``LaneState``: each names this launch's own.
_LANE_KEYS = (
    "source_key",
    "ec2_id",
    "instance_arn",
    "activation_id",
    "node",
    "account",
    "create_started_at",
)


def _lane_kw(engine: "LaunchEngine", job: "LaunchJob") -> dict:
    """What a lane kept for its own teardown (``LaneState``), for an engine that takes it."""
    return {
        key: job.lane_state[key]
        for key in _LANE_KEYS
        if job.lane_state.get(key) and _accepts_keyword(engine.teardown, key)
    }


def _teardown_job(engine: "LaunchEngine", job: "LaunchJob") -> bool:
    """The owner's delete of *job*'s host, with what its lane kept for the teardown."""
    with _lane_policy(job):
        return engine.teardown(
            tag=job.tag, profile=job.profile, region=job.region, **_lane_kw(engine, job)
        )


def _lane_policy(job: "LaunchJob") -> "contextlib.AbstractContextManager[None]":
    """A denial inside a launch or teardown of *job* names its own lane's policy."""
    from kiro_crew.cloud import aws
    from kiro_crew.platform.defaults import LIGHTSAIL_PROVISIONER_ID

    if job.provider_id == LIGHTSAIL_PROVISIONER_ID:
        return aws.lane_policy("kirocrew cloud iam-policy --lane aws_lightsail")
    return contextlib.nullcontext()


def _engine_resource_exists(engine: "LaunchEngine", job: "LaunchJob") -> bool:
    """Whether the engine's resource for ``job.tag`` exists; ``True`` when it cannot say.

    An engine that can tell declares an optional ``resource_exists(tag, profile,
    region)``, so a rollback after a failure that created nothing does not report a
    removal. Absent or raising, the rollback keeps its "was removed" wording.
    """
    probe = getattr(engine, "resource_exists", None)
    if probe is None:
        return True
    try:
        return bool(
            probe(tag=job.tag, profile=job.profile, region=job.region, **_stack_kw(probe, job))
        )
    except Exception:  # noqa: BLE001 - a failed lookup keeps the default wording
        logger.info("resource_exists probe failed; keeping the removed wording", exc_info=True)
        return True


def _rollback_failed_provision(
    job: "LaunchJob", store: "LaunchJobStore", engine: "LaunchEngine"
) -> None:
    """Best-effort delete of a stack left behind by a failed provision step.

    ``ec2.deploy`` creates the CloudFormation stack and then blocks until it is
    healthy, so a transient failure *after* the stack exists (e.g. a post-create
    ``DescribeStacks`` error) raises out of provisioning and marks the job FAILED —
    but the instance is running and was never registered, so it bills invisibly,
    exactly like a cancelled launch would. Roll it back, mirroring
    :func:`_rollback_cancelled_stack`. The caller scopes this to a STEP_PROVISION
    failure only: a later-step failure means the crew IS created (register even
    names it for manual recovery), so it must not be torn down here.

    Best-effort and never raises; it augments the recorded failure message rather
    than replacing it, so the original error stays visible. Safe when no stack was
    created — deleting an absent stack is a no-op. When :func:`_engine_resource_exists`
    says absent, a confirmed delete is reported as "never created" and sets
    ``job.never_created``. The delete still runs: a lookup that reads an unrelated
    error as absent must not skip it.
    """
    base = job.error or "Setup failed."
    if not job.may_delete_unattended and job.created_nothing:
        # An app's host with no stack id is never deleted by name; this one provably
        # created nothing, so nothing is left to delete.
        job.error = f"{base} This launch created no stack, so nothing was deleted."
        job.never_created = job.rolled_back = True
        return
    existed = _engine_resource_exists(engine, job)
    try:
        confirmed = _teardown(engine, job)
    except Exception as exc:  # noqa: BLE001 - reported on the job, never propagated
        job.error = (
            f"{base} The {_resource_noun(job)} {job.tag} could not be removed automatically "
            f"({clip_words(str(exc), 150)}). {_remove_it(job)}."
        )
        _keep_detail(job, _whole_text(exc))
        logger.warning("Could not roll back stack %s after provision failure: %s", job.tag, exc)
        return
    if confirmed:
        outcome = (
            "was removed so it stops billing"
            if existed
            else "was never created, so it is not billing"
        )
        job.error = f"{base} The {_resource_noun(job)} {job.tag} {outcome}."
        job.never_created = not existed
        job.rolled_back = True
        return
    job.error = (
        f"{base} The delete of {_resource_noun(job)} {job.tag} was requested but did NOT confirm "
        f"(it may be DELETE_FAILED). {_check_it(job)} — it may still be running and billing."
    )
    logger.warning("Rollback of %s after provision failure did not confirm", job.tag)


def _default_region() -> str:
    """The region a launch uses when the caller named none.

    The operator's configured region first, then the AWS default the config
    itself falls back to. Resolved HERE rather than at each call site because
    every provisioner's preflight refuses an empty region -- the Fargate
    identity check reports it as ``region='' is not a region``, which reads as a
    malformed value rather than an absent one -- and a caller that simply has no
    region to send (the Settings form posting a body without the field) would
    otherwise fail at preflight instead of using the region the operator already
    configured.

    Guarded, because a launch must not fail on an unreadable config file: an
    unreadable one leaves the region empty and the preflight refusal stands,
    which is the same outcome as before and names the real problem.
    """
    try:
        from kiro_crew.cloud.config import CloudConfig

        return str(CloudConfig.load().region or "")
    except Exception:  # noqa: BLE001 - a bad config is the preflight's to report
        return ""


# ── Orchestrator ─────────────────────────────────────────────────────────────
def run_launch(
    job: LaunchJob,
    store: LaunchJobStore,
    engine: LaunchEngine,
    *,
    cancel: Optional[threading.Event] = None,
    skip_signin: Optional[threading.Event] = None,
) -> LaunchJob:
    """:func:`_run_launch` under the launch lane's policy command (:func:`_lane_policy`)."""
    with _lane_policy(job):
        return _run_launch(job, store, engine, cancel=cancel, skip_signin=skip_signin)


def _run_launch(
    job: LaunchJob,
    store: LaunchJobStore,
    engine: LaunchEngine,
    *,
    cancel: Optional[threading.Event] = None,
    skip_signin: Optional[threading.Event] = None,
) -> LaunchJob:
    """Drive ``job`` through the launch steps, persisting after each transition.

    Blocking (runs on a worker thread in production). Every state change is saved
    before returning, so a reader — or a restart — always sees the current step,
    and the device-code prompt is visible while the job is ``AWAITING_SIGNIN``.
    Never raises for an expected failure: a failed step sets ``status=FAILED``
    with the error recorded on that step; a cancel sets ``status=CANCELLED``.

    The sign-in step is skipped when ``job.signin_skipped`` was set at create
    time, when *skip_signin* is set while it runs (the remote login is then
    stopped), or when ``job.skip_requested`` holds a skip accepted before a
    restart; the step reads skipped, and the launch goes on to connect.
    """
    cancel = cancel or threading.Event()
    skip_signin = skip_signin or threading.Event()

    def _close_skip() -> None:
        if isinstance(skip_signin, SigninSkip):
            skip_signin.close()

    if job.terminal:
        _close_skip()
        return job
    # The engine checks a fresh tag before its create (the built-in EC2 one does).
    checks_tag = _accepts_keyword(engine.provision, "on_tag_checked")
    if checks_tag and stopped_before_tag_check(job):
        _settle_unchecked(job)
        store.save(job)
        _close_skip()
        return job
    # Accepted before a restart stopped the worker that was to act on them: a resumed
    # cancel rolls the stack back below, and a skip the sign-in step had not yet
    # answered starts no sign-in.
    if job.cancel_requested:
        cancel.set()
    if job.skip_requested and job.step(STEP_SIGNIN).state in (STEP_PENDING, STEP_ACTIVE):
        skip_signin.set()

    def _check_cancel() -> None:
        if cancel.is_set():
            raise LaunchCancelled()

    def _activate(key: str) -> LaunchStep:
        s = job.step(key)
        s.state = STEP_ACTIVE
        job.status = RUNNING
        store.save(job)
        return s

    if checks_tag and job.step(STEP_PROVISION).state == STEP_PENDING:
        job.tag_unchecked = True
    job.status = RUNNING
    if not job.tag:
        job.tag = new_tag()
    store.save(job)

    # Held at function scope for the cancel path below: the sign-in's own block
    # closes the handle, which deliberately leaves the remote login polling so an
    # unconfirmed code stays finishable. A CANCEL means the opposite.
    started: Optional[SigninHandle] = None

    try:
        # 1) Preflight — includes the identity/engine compatibility check, so a
        #    target the engine cannot honour fails HERE, before any resource is
        #    provisioned or billed (a sign-in-step refusal would strand it).
        #    A launch a restart stopped (``LaunchJobStore.interrupted_launches``)
        #    resumes after the steps it finished, here and in step 2.
        _check_cancel()
        if job.step(STEP_PREFLIGHT).state != STEP_DONE:
            s = _activate(STEP_PREFLIGHT)
            _check_signin_target_supported(engine, job)
            who = (
                {"launched_by": job.launched_by}
                if _accepts_keyword(engine.preflight, "launched_by")
                else {}
            )
            engine.preflight(job.profile, job.region, **who)
            s.state = STEP_DONE
            store.save(job)

        # 2) Provision (create instance + install; blocks until healthy)
        _check_cancel()
        s = job.step(STEP_PROVISION)
        if s.state != STEP_DONE:
            # Past PENDING, the stack this launch started may exist: an engine that
            # can waits for that one instead of creating a second.
            resume = getattr(engine, "resume_provision", None) if s.state != STEP_PENDING else None
            s = _activate(STEP_PROVISION)
            # Only the built-in EC2 engine takes a subnet or a custom instance type; the
            # handler refuses both elsewhere.
            extra: dict = {"subnet_id": job.subnet_id} if job.subnet_id else {}
            if job.memory_selection:
                extra["defer_first_crewmate"] = True
            if job.instance_type:
                extra["instance_type"] = job.instance_type
            show_fallback, show_progress = _provision_detail_writers(job, store, s)
            if _accepts_keyword(engine.provision, "on_network_fallback"):
                # A network the engine picked for the user is named on this step
                # before the stack is created, not after.
                extra["on_network_fallback"] = show_fallback
            if _accepts_keyword(engine.provision, "on_progress"):
                extra["on_progress"] = show_progress
            if _accepts_keyword(engine.provision, "cancelled"):
                # The engine may retry a refused launch in another zone, and wait
                # on a deploy; a cancel stops that retry, and the EC2 engine's wait.
                extra["cancelled"] = cancel.is_set
            if checks_tag:
                extra["on_tag_checked"] = lambda: _note_tag_checked(job, store)
            if _accepts_keyword(engine.provision, "on_stack_id"):
                # Kept the moment the create returns, so every later delete names it.
                extra["on_stack_id"] = lambda sid: _note_stack_id(job, store, sid)
            notes = LaneState(job, functools.partial(store.save, job, durable=True))
            if _accepts_keyword(engine.provision, "lane_state"):
                extra["lane_state"] = notes
            try:
                if resume is not None:
                    if not job.may_delete_unattended:
                        # A stack under the name may be one rebuilt while the gateway was
                        # down: an app must never be handed a machine it did not launch.
                        raise RuntimeError(NO_STACK_ID_RESUME)
                    keep = _stack_kw(resume, job)
                    job.instance_id = resume(
                        tag=job.tag,
                        profile=job.profile,
                        region=job.region,
                        on_progress=show_progress,
                        **keep,
                        **({"lane_state": notes} if _accepts_keyword(resume, "lane_state") else {}),
                        **(
                            {"cancelled": cancel.is_set}
                            if _accepts_keyword(resume, "cancelled")
                            else {}
                        ),
                    )
                else:
                    job.instance_id = engine.provision(
                        tag=job.tag,
                        size_key=job.size_key,
                        profile=job.profile,
                        region=job.region,
                        **extra,
                    )
            except Exception as exc:
                if getattr(exc, "created_nothing", False) is True:
                    # Proof that no create ran, kept on a cancel's path too.
                    job.created_nothing = True
                job.source_left = str(getattr(exc, "source_left", "") or job.source_left)
                if getattr(exc, "tag_unverified", False) is True:
                    # The tag may name another launch's stack: no rollback (a cancel's or a
                    # failure's), removal or lookup of this job may reach it by that name.
                    job.tag = ""
                if checks_tag:
                    _drop_unchecked_tag(job)
                # A provision that failed after the owner cancelled is a cancel: the
                # cancel path rolls the stack back and records CANCELLED, not FAILED.
                if cancel.is_set():
                    raise LaunchCancelled() from None
                raise
            note = str(job.lane_state.get(LANE_NOTE) or "")
            s.detail = job.instance_id + (f"\n{note}" if note else "")
            s.state = STEP_DONE
            store.save(job)

        # 3) Sign in to Kiro (device code exposed as state while awaiting)
        _check_cancel()
        # Done before a restart (a key handed over, a code approved): not repeated.
        signed_before = job.step(STEP_SIGNIN).state == STEP_DONE
        s = job.step(STEP_SIGNIN) if signed_before else _activate(STEP_SIGNIN)
        # Skipped before any login started: nothing is started on the box.
        skipped_early = not signed_before and (job.signin_skipped or skip_signin.is_set())
        if signed_before:
            _close_skip()
        elif not skipped_early and job.signin_mode == launch_api_key.SIGNIN_API_KEY:
            # The key goes to the host next: a skip is accepted until here and refused after.
            _close_skip()
            skipped_early = skip_signin.is_set()
        handle: SigninHandle
        if signed_before:
            handle = _SIGNED_IN_BEFORE
        elif skipped_early:
            handle = _SKIPPED_SIGNIN
        elif job.signin_mode == launch_api_key.SIGNIN_API_KEY:
            # No device code: the saved key goes to the host, and the step ends here. Not
            # to a stack this launch knows by name only (a resume after a restart that
            # came before the id was kept): it may be one rebuilt while the gateway was down.
            by_name = not job.stack_id and _accepts_keyword(engine.provision, "on_stack_id")
            refuse = launch_api_key.BY_NAME_DETAIL if by_name else ""
            handle = launch_api_key.ApiKeySignin(engine, job, refuse=refuse)
        else:
            handle = _begin_signin_with_target(engine, job)
        started = handle
        # A sign-in that was REFUSED (verified identity mismatch on a reused
        # instance) is recorded here and raised only after register(): failing
        # before registration would strand a provisioned, billing instance that
        # never appears in the crew list, and the recovery the message names
        # (``cloud logout`` on the instance) needs the crew to be visible.
        signin_error = str(getattr(handle, "error", "") or "")
        if signin_error or handle.already_logged_in or handle.url:
            # The box answered: a code a resumed launch kept from before the restart
            # is not the one to show.
            job.signin = None
        try:
            if signin_error or handle.already_logged_in or not handle.url:
                _close_skip()
            if handle is _SIGNED_IN_BEFORE:
                pass
            elif isinstance(handle, launch_api_key.ApiKeySignin):
                handle.record(job, s)
                store.save(job)
            elif handle is _SKIPPED_SIGNIN:
                # A resumed launch keeps the cleanup outcome its recorded skip carries.
                # A code kept from before the restart is a login no one stopped.
                stopped = SKIP_ABORT_UNCONFIRMED_DETAIL not in s.detail and job.signin is None
                _mark_signin_skipped(job, s, stopped=stopped)
                store.save(job)
            elif signin_error:
                job.signin_detected = False
                s.state = STEP_FAILED
                s.detail = signin_error
                store.save(job)
            elif handle.already_logged_in:
                job.signin_detected = True
                s.state = STEP_DONE
                s.detail = "Already signed in."
                store.save(job)
            elif skip_signin.is_set():
                # A skip can arrive while the login starts, before it has a URL.
                _mark_signin_skipped(job, s, stopped=_abort_signin(handle))
                store.save(job)
            elif handle.url:
                job.signin = SigninPrompt(
                    url=handle.url,
                    code=handle.code,
                    ports=list(handle.ports or []),
                    shown_at=time.time(),
                )
                job.status = AWAITING_SIGNIN
                store.save(job)  # UI now shows the URL + code
                signed = handle.wait(_EitherSet(cancel, skip_signin))
                # Close acceptance before the last read, so a request cannot be
                # accepted after the worker has decided to keep an unsigned code.
                _close_skip()
                _check_cancel()
                if not signed and skip_signin.is_set():
                    # Skipped while the code was showing. Stop the remote login
                    # like a cancel does, so a later approval of that code cannot
                    # sign the crew in behind the owner's back; the crew itself
                    # stays and goes on to connect.
                    _mark_signin_skipped(job, s, stopped=_abort_signin(handle))
                    job.status = RUNNING
                    store.save(job)
                else:
                    # Keep the prompt when the wait ran out: the code is still
                    # valid for a while, the user may be mid-approval, and the
                    # message below tells them to finish from the dashboard --
                    # which is only possible if the dashboard still has the URL
                    # and code to show. Clearing it here is what made "finish it
                    # from the dashboard" a dead end.
                    if signed:
                        job.signin = None
                    job.signin_detected = signed
                    job.status = RUNNING
                    s.state = STEP_DONE if signed else STEP_SKIPPED
                    s.detail = (
                        "Signed in."
                        if signed
                        else "Not signed in yet — finish it in the sign-in box below."
                    )
                    store.save(job)
            else:
                # No device-code URL (e.g. social-login) — do not block; surface it.
                job.signin_detected = False
                s.state = STEP_SKIPPED
                s.detail = "Sign in from the dashboard once it opens."
                store.save(job)
        finally:
            _close_skip()
            try:
                handle.close()
            except Exception:  # pragma: no cover - best effort
                logger.info("sign-in handle close failed (non-fatal)", exc_info=True)

        # 4) Register in the Instances hub so it appears under "My Crews"
        _check_cancel()
        s = _activate(STEP_CONNECT)
        registration_error = ""
        try:
            engine.register(
                instance_id=job.instance_id, tag=job.tag, profile=job.profile, region=job.region
            )
        except RegistrationUnavailable as exc:
            # The launch is sound and only the registry row is missing: record it on
            # the step and continue, since the compute is billing and failing the
            # LAUNCH would put a red card over a running crew. Other exceptions fail it.
            #
            # NOT saved here: ``reap_orphans`` reads a failed connect step with a
            # non-terminal status as an interrupted launch and marks it FAILED. Both
            # exits below save the step and the terminal status in ONE write.
            registration_error = str(exc)
            s.state = STEP_FAILED
            s.detail = clip_words(registration_error, 400)
        else:
            s.state = STEP_DONE
            # The step ran -- the instance is registered -- but a green check with no
            # words beside "Connect" reads as ready to use. Say what is still owed
            # when the sign-in did not confirm; the card's icon shows a waiting key in
            # that case and this is the sentence under it.
            s.detail = connect_done_detail(
                job, signed=bool(job.signin_detected or job.signin_skipped)
            )
            store.save(job)

        # The register step can BLOCK now: the Fargate engine polls DescribeTasks for
        # up to REGISTER_TARGET_TIMEOUT_SECONDS waiting for a runtime id, where the
        # EC2 engine returns at once. A cancel arriving inside that wait only sets the
        # event -- the route tears nothing down -- so without this check the launch
        # would fall straight through to DONE and the cancelled crew would keep
        # billing with its cancel silently dropped. Checked AFTER the step rather than
        # inside the poll, which is how ``run_launch`` treats a cancel during any
        # engine call: acted on when the call returns. Raising here reaches the
        # handler below, which aborts the sign-in and rolls the task back.
        _check_cancel()

        if signin_error:
            # Registered (visible, recoverable) but NOT done: the crew is running
            # under an identity the launch did not ask for, and only an explicit
            # logout on the instance fixes that. DONE here would report success.
            job.error = clip_words(signin_error, 400)
            job.status = FAILED
            store.save(job)
            return job

        if registration_error:
            # DONE, because the task launched -- which is what this status reports.
            # The reason is carried on ``job.error`` as well as on the step so it
            # reaches a reader who sees only the job: a launch that finished with
            # the crew absent from the list is the one outcome here that still
            # needs a human to do something.
            job.error = clip_words(registration_error, 400)
            if job.error != registration_error:
                _keep_detail(job, registration_error)
        elif job.signin_mode == launch_api_key.SIGNIN_API_KEY:
            # DONE as above: the host runs and is listed. Only the key did not land, and
            # the card's sign-in still works, so the reason rides on the job.
            signin = job.step(STEP_SIGNIN)
            if signin.state == STEP_FAILED:
                job.error = clip_words(signin.detail, 400)
                if job.error != signin.detail:
                    _keep_detail(job, signin.detail)

        if job.import_step:
            s = _activate(STEP_IMPORT)
            if not job.signin_detected or job.signin_skipped:
                raise RuntimeError(
                    "Memory was not imported: sign-in on the new Crew did not complete during setup."
                )
            if not job.memory_selection:
                raise RuntimeError(
                    "Memory import authorization expired. Check the new Crew before retrying."
                )
            source_id, owner_binding = job.memory_selection
            try:
                import_memory = getattr(engine, "import_memory")
                import_memory(
                    instance_id=job.instance_id,
                    tag=job.tag,
                    profile=job.profile,
                    region=job.region,
                    source_id=source_id,
                    owner_binding=owner_binding,
                )
            except Exception:
                # Provider output may contain private diagnostics; never copy it to the job.
                # A partial install is never repaired or resumed: the instance is new and disposable.
                raise RuntimeError(
                    "Could not confirm memory import on the new Crew. Its memory may be "
                    "incomplete. Delete this Crew and set up a new one."
                ) from None
            _check_cancel()
            s.state = STEP_DONE
            s.detail = "Memory is active on the new Crew."
        job.status = DONE
        store.save(job)
        return job

    except LaunchCancelled:
        _close_skip()
        # Stop the remote login BEFORE the step rewrite and BEFORE the rollback,
        # and regardless of whether the rollback will confirm. The teardown below
        # can end in DELETE_FAILED — a state this code reports rather than rules
        # out — and an instance that survives with a login still polling would
        # authenticate the crew minutes after the owner cancelled. Ordered first
        # because the rollback takes minutes and the browser tab is already open.
        if started is not None:
            _abort_signin(started, job)
        # Captured before the loop below rewrites the step states: anything past
        # PENDING means a CloudFormation stack may already exist for this tag.
        if checks_tag:
            _drop_unchecked_tag(job)
        stack_may_exist = bool(job.tag) and job.step(STEP_PROVISION).state != STEP_PENDING
        for s in job.steps:
            if s.state == STEP_ACTIVE:
                s.state = STEP_SKIPPED
        job.signin = None
        job.status = CANCELLED
        if stack_may_exist:
            _rollback_cancelled_stack(job, store, engine)
        store.save(job)
        return job
    except Exception as exc:  # noqa: BLE001 - recorded on the job, never propagated
        _close_skip()
        active = next((s for s in job.steps if s.state == STEP_ACTIVE), None)
        # A provider error with a plain cause (``aws.AWSError.summary``) shows that
        # sentence, ended so a rollback note can follow it, and keeps its raw text
        # whole beside it (the CLI's stderr and the stack events, both already
        # bounded by AWS); any other error keeps its head as before.
        summary = str(getattr(exc, "summary", "") or "")
        # The card shows these beside the kept log, so they get the same home-path scrub.
        job.error = scrub_home(f"{summary}." if summary else clip_words(str(exc), 400))
        job.error_detail = scrub_home(str(getattr(exc, "detail", "") or "")) if summary else ""
        whole = _whole_text(exc)
        if not summary and job.error != scrub_home(whole):
            _keep_detail(job, whole)
        # The first refusal that a grant lifts: the one ``error`` names may be a Deny statement.
        grantable = map(iam.grantable_action, getattr(exc, "denials", ()))
        job.missing_action = next(filter(None, grantable), "")
        if active is not None:
            active.state = STEP_FAILED
            active.detail = job.error
        if active is not None and active.key == STEP_PROVISION:
            job.failure_log = failure_log_text(getattr(exc, "failure_log", ""))
        job.status = FAILED
        # Proof that nothing was created: the create call never ran (the provision step
        # is still pending, so an earlier step failed), or the provision step raised an
        # exception that says its create call itself was refused (``created_nothing``,
        # set by ``ec2.deploy`` or a lane's engine). An accepted create that failed later
        # is never proof.
        provision_state = job.step(STEP_PROVISION).state
        if provision_state == STEP_PENDING or (
            provision_state == STEP_FAILED and getattr(exc, "created_nothing", False) is True
        ):
            job.created_nothing = True
        # A failure DURING provisioning can still have created the CloudFormation
        # stack (deploy creates it, then blocks — a transient post-create error
        # raises with the instance already running), leaving a billing stack that was
        # never registered and so never appears in the crew list. Roll it back, like
        # the cancel path. Scoped to a STEP_PROVISION failure: a later-step failure
        # means the crew IS created (register names it for recovery), so it stays.
        # A refused create (``created_nothing``) is rolled back too: the delete runs even
        # when nothing should be there, as the recorded decision "a failed cloud launch
        # says what it left in AWS" asks.
        if checks_tag:
            _drop_unchecked_tag(job)
        if job.step(STEP_PROVISION).state == STEP_FAILED and job.tag:
            _rollback_failed_provision(job, store, engine)
        store.save(job)
        logger.info("launch job %s failed: %s", job.id, exc)
        return job


def run_signin_retry(
    job: LaunchJob,
    store: LaunchJobStore,
    engine: LaunchEngine,
    *,
    cancel: Optional[threading.Event] = None,
) -> LaunchJob:
    """Re-run ONLY the sign-in step on a launch whose crew exists but is unsigned.

    This is the dashboard's "Start sign-in" / "Start over with a new code" action. The
    launch itself finished (the instance is created and registered), so **no
    other step is touched and nothing is ever re-provisioned**; the job returns
    to ``DONE`` whatever happens here. What changes is ``signin`` (a fresh device
    code, or none) and ``signin_detected``. While the new code is pending the job
    is ``AWAITING_SIGNIN`` so the UI polls it live, exactly as during setup.

    The job's persisted ``login_target`` is reused, via the same
    :func:`_begin_signin_with_target` the launch uses: an Identity Center crew
    gets an Identity Center code, not the Builder ID prompt that stranded it in
    the first place.

    Never raises for an expected failure — a broken engine is recorded on the
    step — except for the programming error of calling it on a job that has no
    instance to sign in on (``ValueError``).
    """
    cancel = cancel or threading.Event()
    if not job.instance_id:
        raise ValueError("this launch has no instance to sign in on")
    s = job.step(STEP_SIGNIN)
    s.state = STEP_ACTIVE
    if target_is_unreadable(job):
        # Before any state is touched: this job's stored identity could not be
        # parsed, so `job.login_target` is the substituted default and a sign-in
        # would authenticate the crew as the wrong account. The routes refuse
        # first, and `_begin_signin_with_target` refuses last; refusing here as
        # well means the worker never clears `job.error` (the marker's text
        # fallback) on a job it is not allowed to drive.
        s.state = STEP_FAILED
        s.detail = "This crew's Kiro identity could not be read, so no sign-in was started."
        job.status = FAILED
        job.error = (
            f"{UNREADABLE_TARGET_ERROR}: refusing to sign in with the default identity. "
            "Use a release that can read it, or delete this crew and launch again."
        )
        store.save_signin(job)
        return job
    s.detail = ""
    job.error = ""
    # The previous code is KEPT until the box has replaced the login. Only
    # `begin_signin` (`start_device_login(replace_existing=True)`) kills the old
    # poller; until that call lands, the old code is still live on the instance.
    # Dropping the local record first would leave a live poller nothing tracks --
    # an approval of that stale code would then sign the crew in silently. The
    # card shows a spinner while this step is active, so the old code is not on
    # screen beside the new one.
    job.signin_detected = False
    # Asking to sign in now replaces an earlier choice to skip it.
    job.signin_skipped = False
    job.status = RUNNING
    store.save_signin(job)
    # Held separately from ``handle`` so the cancel path below can reach it
    # without making every use inside the try optional.
    started: Optional[SigninHandle] = None
    try:
        handle = _begin_signin_with_target(engine, job)
        started = handle
        # A VERIFIED refusal (the box holds a session for a DIFFERENT identity
        # than the target). Recorded as a failed step and a job error, exactly as
        # ``run_launch`` does — filing it as the benign "no device code" case
        # would report the retry as finished while the crew serves chats under
        # the wrong account.
        signin_error = str(getattr(handle, "error", "") or "")
        # A returned handle is NOT proof the box replaced the login: the real
        # engine swallows an SSM failure into an EMPTY handle (no code, not signed
        # in, no error), and in that case the remote `pkill` never ran and the old
        # poller is still live. Drop the old code only on evidence the box
        # answered -- a new code, an already-signed-in answer, or a verified
        # refusal. An empty handle keeps the old record, so the code stays tracked.
        box_answered = bool(signin_error or handle.already_logged_in or handle.url)
        if box_answered:
            job.signin = None
        try:
            if signin_error:
                s.state = STEP_FAILED
                s.detail = signin_error
                job.error = clip_words(signin_error, 400)
            elif handle.already_logged_in:
                mark_signed_in(job, "Already signed in.")
            elif handle.url:
                job.signin = SigninPrompt(
                    url=handle.url,
                    code=handle.code,
                    ports=list(handle.ports or []),
                    shown_at=time.time(),
                )
                job.status = AWAITING_SIGNIN
                store.save_signin(job)  # UI now shows the new URL + code
                signed = handle.wait(cancel)
                if cancel.is_set() and not signed:
                    raise LaunchCancelled()
                # `and not signed`: the wait's final poll is a seconds-wide SSM
                # round trip, so a click can land inside it. If that poll came back
                # SIGNED the box already holds the session -- there is no login left
                # to abort, and reporting CANCELLED would leave a signed-in crew
                # badged "Needs sign-in" with Connect held. The cancel is honoured
                # for every outcome where the sign-in did NOT complete.
                # Keep the prompt when the wait ran out: the code is still valid
                # for a while and the message below tells the user to finish it
                # from the dashboard, which needs the URL and code to still be there.
                job.signin_detected = signed
                if signed:
                    mark_signed_in(job)
                else:
                    s.state = STEP_SKIPPED
                    s.detail = "Not signed in yet — finish it in the sign-in box below."
            else:
                # No code, not signed in, no refusal: the box was not reached. The
                # previous code (if any) is still on the job and still live.
                if cancel.is_set():
                    # The owner cancelled while the box was being asked. Nothing new
                    # is known to run, but the OLD poller may still be: a cancel means
                    # no later approval may land, so the login on the box must be
                    # stopped, not merely left "still valid if you have it".
                    raise LaunchCancelled()
                s.state = STEP_SKIPPED
                s.detail = (
                    "Could not reach the instance to start the sign-in. "
                    "The previous code is still valid if you have it; otherwise try again."
                    if job.signin is not None
                    else "Sign in from the box below once it opens."
                )
        finally:
            try:
                handle.close()
            except Exception:  # pragma: no cover - best effort
                logger.info("sign-in handle close failed (non-fatal)", exc_info=True)
    except LaunchCancelled:
        if started is not None:
            # `begin_signin` returned: either a new login was started (the box
            # replaced the old one, so the new poller is the only one alive) or
            # the box did not answer (the OLD poller may still be alive). In both
            # cases the login on the box must be stopped -- dropping the code
            # locally is not cancelling, it is in a browser.
            stopped = _abort_signin(started, job)
            s.state = STEP_SKIPPED
            s.detail = "Sign-in cancelled." if stopped else ABORT_UNCONFIRMED_NOTE
            job.signin = None
        else:
            # Cancelled before the box was reached: nothing new was started, the
            # OLD poller is still live, and `job.signin` was never cleared (that
            # happens only once `begin_signin` returns) -- so the preserved code
            # stays tracked and re-probed exactly as before the retry.
            s.state = STEP_SKIPPED
            s.detail = "Sign-in cancelled."
    except Exception as exc:  # noqa: BLE001 - recorded on the job, never propagated
        # The crew exists and is registered, so a failure here must leave it
        # exactly as it was: DONE, visible, and still offering "Sign in". That
        # includes the preserved code: `job.signin` is cleared only after
        # `begin_signin` returns, so a failure before then leaves the record of a
        # poller that is still live on the box.
        s.state = STEP_SKIPPED
        s.detail = f"Could not start the Kiro sign-in: {clip_words(str(exc), 300)}"
        job.error = clip_words(str(exc), 400)
        logger.info("sign-in retry for launch job %s failed: %s", job.id, exc)
    if job.import_step and job.import_step.state != STEP_DONE:
        job.status = FAILED
        job.error = job.import_step.detail or "Memory was not imported during setup."
    else:
        job.status = DONE
    store.save_signin(job)
    return job
