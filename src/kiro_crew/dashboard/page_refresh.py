"""A Bot page's refresh scripts: the script crons that keep its outside data current.

A page reads outside data (CI, tickets) from ``custom.latest.<type>``, which a script
cron bound to the Bot writes with ``ctx.crew_log_append`` and no model turn. A refresh
job is one such cron the gateway owns for the page, keyed by
:func:`managed_key` (``dashboard-refresh:<slug>:<type>``) and bound to the Bot
(``member_id``).

The scripts live in the page's package (its ``refresh`` list,
``artifact_store.dashboard_refresh``), so they are versioned with the page.
:func:`sync` makes the cron store match the APPLIED version: each entry's source is
written to its own file, named by the hash of its source
(``crons/dashboard-refresh/<slug>/<sha256>.py``), and one job per entry
runs that file every ``every_min`` minutes. A new or changed script is
added OFF and runs only once the owner turns it on (the Schedule page): a Bot-written
script runs on the gateway host, so a person approves it, as ``cron_add`` asks. The
``crons/`` folder stays writable by agents, so that yes holds only for the bytes the
name hashes: :func:`script_refusal` refuses a run whose file does not match its
name, at fire time and again at claim time (``mcp_cron_vet.vet_job_at_fire_time``),
for a scheduled run and a Heartbeat alike, and the launcher runs only
the bytes it checked against :func:`expected_digest` (``cron_script_verified``). Apply, rollback and a template adopt
call it, so a saved draft runs nothing, a rollback runs the older version's script,
and a page that leaves the Bot leaves no job behind.

:func:`run_page_refresh` runs a Bot's refresh jobs now, on each Heartbeat
(``goal_reminder.fire``), so the page is current with no model turn.
Only the page's own refresh jobs run; another script cron bound to the Bot keeps its
own schedule, so a poll the user wrote is never run twice.

Nothing here writes a field or knows who shows one. A refresh lands in the Bot's crew
log, and its fold publishes on the crew-log bus; the open Dashboard tab
(``member_dashboard_fields.LivePage`` over ``dashboard_feed.DashboardFeed``) is one
subscriber of that bus. Another place that shows the page subscribes the same way,
through its own ``DashboardFeed(on_change=...)``, with no change here.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import weakref
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The installer key prefix of a page refresh job.
MANAGED_PREFIX: Final[str] = "dashboard-refresh:"
#: The folder under ``<data home>/crons`` that holds the applied versions' scripts.
SCRIPTS_DIR: Final[str] = "dashboard-refresh"
#: Who removes a refresh job, for the cron store's audit.
_ACTOR: Final[str] = "dashboard"
_SOURCE: Final[str] = "dashboard_refresh_sync"


def managed_key(slug: str, type_name: str) -> str:
    """The installer key of Bot *slug*'s refresh job for ``custom`` type *type_name*."""
    return f"{MANAGED_PREFIX}{slug}:{type_name}"


def parse_managed_key(managed: Any) -> tuple[str, str] | None:
    """``(slug, type)`` of a page refresh job's installer key, or ``None``.

    The cron store is agent-writable, so a key is checked whole before a job counts as
    a page's own: the prefix, then exactly one ``:``, a slug ``members.validate_slug``
    accepts and a type in the custom-record grammar with no ``__``
    (``refresh_type_syntax_ok``). Syntax only, never today's redactor: a policy change
    must not turn an installed job into an ordinary cron (it is refused instead, see
    :func:`run_refusal`). Anything else under the prefix names no Bot and no folder, so
    no sync or delete touches it, and every run of it is refused.
    """
    from kiro_crew.artifact_store.dashboard_refresh import refresh_type_syntax_ok
    from kiro_crew.members import validate_slug

    if not isinstance(managed, str) or not managed.startswith(MANAGED_PREFIX):
        return None
    slug, sep, type_name = managed[len(MANAGED_PREFIX) :].partition(":")
    if not sep or not refresh_type_syntax_ok(type_name):
        return None
    try:
        validate_slug(slug)
    except ValueError:
        return None
    return slug, type_name


def under_prefix(job: Any) -> bool:
    """Whether *job* carries the page refresh prefix: then it is a refresh job, run
    only through :func:`run_refusal`'s checks and the launcher's digest pin, whether
    or not its key parses."""
    managed = getattr(job, "managed_by", "")
    return isinstance(managed, str) and managed.startswith(MANAGED_PREFIX)


def job_owner(job: Any) -> tuple[str, str] | None:
    """``(slug, type)`` when *job* is a page refresh job, else ``None``.

    The one ownership test every caller uses: a job counts as a page's only when its
    whole key parses (:func:`parse_managed_key`). A key that merely starts with the
    prefix is another installer's job, never removed and never given a page job's
    treatment."""
    return parse_managed_key(getattr(job, "managed_by", ""))


def job_type(job: Any) -> str:
    """The ``custom`` type a page refresh job feeds, ``""`` for any other job."""
    return (job_owner(job) or ("", ""))[1]


def is_refresh_job(job: Any, slug: str) -> bool:
    """Whether *job* is an enabled refresh job of Bot *slug*.

    Matched by its installer key alone: the slug is in the key, and the job's stored
    ``member_id`` is the cron store's own resolved id for the Bot, not its name.
    """
    owner = job_owner(job)
    return (
        owner is not None
        and owner[0] == slug
        and bool(getattr(job, "script", ""))
        and getattr(job, "enabled", False) is True
    )


async def run_page_refresh(
    crons: Any,
    slug: str,
    member: str,
    *,
    store_raises: bool = False,
    refusals: list[str] | None = None,
) -> int:
    """Start each refresh job of Bot *slug* now; returns how many started.

    *crons* is the gateway's cron service (``state.crons``), ``None`` when there is
    none. A job with a run in flight is left to that run (``trigger_run`` answers
    False). TOTAL: a heartbeat never fails because a refresh could not start.
    *store_raises*: a busy or unreadable store raises (``CronStoreBusy``,
    ``CronStoreUnreadable``) instead, for a caller that names that cause (the press).
    *refusals*: each job's refusal, the gates' own text, is appended to it, so a caller
    that started nothing can say why (the press).
    """
    if crons is None:
        return 0
    try:
        # Strict (:func:`strict_jobs`): a busy, unreadable or moved-away store starts
        # nothing from a stale cache. ``is_refresh_job`` keeps the enabled ones.
        jobs = await strict_jobs(crons)
    except Exception as exc:
        from kiro_crew.cron_service.store import CronStoreBusy, CronStoreUnreadable

        if store_raises and isinstance(exc, (CronStoreBusy, CronStoreUnreadable)):
            raise
        logger.warning("page refresh for %s: the cron list could not be read", slug, exc_info=True)
        return 0
    started = 0
    changed: list[Any] = []
    for job in jobs:
        if not is_refresh_job(job, slug):
            continue
        try:
            refusal = await asyncio.to_thread(run_refusal, job)
        except Exception:
            logger.warning(
                "page refresh for %s: job %s was not checked", slug, job.id, exc_info=True
            )
            if refusals is not None:
                refusals.append(NOT_STARTED_UNKNOWN)
            continue
        if refusal and refusals is not None:
            refusals.append(str(refusal))
        if refusal == TAMPERED_ERROR:
            # Told now, from the read that decided it, once per file for the pass: not
            # left to a tick a restart's repair may come before.
            changed.append(job)
            continue
        if refusal:
            # The fire-time gate refuses it too; skipped here so it starts no run, and its
            # scheduled tick writes the row.
            logger.warning("page refresh for %s: job %s is refused: %s", slug, job.id, refusal)
            continue
        try:
            if crons.trigger_run(job.id):
                started += 1
            elif refusals is not None and _not_running(crons, job.id):
                # Not started, and no run of it is in flight (a restart holds new
                # claims): not "already running".
                refusals.append(NOT_STARTED_UNKNOWN)
        except Exception:
            logger.warning("page refresh for %s: job %s did not start", slug, job.id, exc_info=True)
            if refusals is not None:
                refusals.append(NOT_STARTED_UNKNOWN)
    await report_changed(crons, changed, decided=True)
    return started


#: In ``run_page_refresh(refusals=)``: a job that did not start for no reason a gate
#: gave (its check raised, or a start was refused with no run in flight).
NOT_STARTED_UNKNOWN: Final[str] = ""


def _not_running(crons: Any, job_id: str) -> bool:
    """Whether *crons* knows *job_id* has no run in flight. ``False`` when it cannot say."""
    running_since = getattr(crons, "running_since", None)
    if running_since is None:
        return False
    try:
        return running_since(job_id) is None
    except Exception:
        return False


def _scripts_root() -> Path:
    """``<data home>/crons/dashboard-refresh``, the folder every Bot's scripts sit in."""
    from kiro_crew.config.paths import config_dir

    return config_dir() / "crons" / SCRIPTS_DIR


#: A slug ``validate_slug`` accepts, for reading the root back through :func:`scripts_dir`.
_ANY_SLUG: Final[str] = "any"


def scripts_dir(slug: str) -> Path:
    """The folder of Bot *slug*'s applied refresh scripts, directly under the root.

    Raises ``ValueError`` for a slug ``members.validate_slug`` refuses (an absolute
    path, ``..``, a separator): no caller can name a folder outside the root with it.
    """
    from kiro_crew.members import validate_slug

    validate_slug(slug)
    folder = _scripts_root() / slug
    if folder.parent != _scripts_root() or folder.name != slug:
        raise ValueError(f"refresh scripts folder {slug!r} is not directly under the root")
    return folder


def script_path(slug: str, script: str) -> Path:
    """The file an entry with source *script* is written to: ``<sha256>.py``.

    Named by the source's own hash, not the page version or the type: a new page
    version that keeps a script unchanged keeps its file, so its job (with its id, run
    history and any pause) is kept too, and a changed script gets a new file. Two
    entries with one source share one file, whose bytes they both hash to.
    """
    digest = hashlib.sha256(script.encode("utf-8")).hexdigest()
    return scripts_dir(slug) / f"{digest}.py"


#: The data home as a job's script spec spells it (``cron_script_paths._data_home_spec``).
_HOME_SPELLING: Final[str] = "~/.kiro/crew/crons"


def script_spec(slug: str, script: str) -> str:
    """The job's ``script`` spec for an entry with source *script*.

    Spelled from the data home's documented name, not its absolute path, so it fits
    the cron store's 200-character cap however long the data home's path is (the
    longest slug, a 64-hex digest and the name stay under 180).
    """
    name = script_path(slug, script).name
    return f"{_HOME_SPELLING}/{SCRIPTS_DIR}/{slug}/{name}:refresh"


def _spec_file(spec: str) -> Path:
    """The file a job's script spec names, with the data home's spelling resolved."""
    module = spec.rsplit(":", 1)[0]
    if module.startswith(_HOME_SPELLING + "/"):
        return scripts_dir(_ANY_SLUG).parent.parent / module[len(_HOME_SPELLING) + 1 :]
    return Path(module)


def script_intact(spec: str) -> bool:
    """Whether the file a job spec (``<path>:refresh``) names holds the bytes its name
    hashes. ``False`` for a missing, unreadable or oversized file. Blocking IO.

    This is the early refusal; the launcher checks the digest again on the bytes it
    reads and runs only those (``cron_script_verified``), so a swap after this check
    runs nothing it did not verify.
    """
    return _file_state(spec)[0] == "intact"


def _file_state(spec: str) -> tuple[str, bytes | None]:
    """``(state, bytes)`` of the file a job spec names, read once: ``"intact"`` (the
    bytes its name hashes), ``"changed"`` (other bytes, or over the cap no approved
    script reaches), or ``"missing"`` (gone or unreadable: no change). Blocking IO."""
    from kiro_crew.artifact_store.dashboard_refresh import MAX_SCRIPT_BYTES
    from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink

    try:
        # A link put at the name is a change whatever it points at: the approved
        # file is a regular file. A leaf that cannot be inspected is missing.
        if _spec_file(spec).is_symlink():
            return "changed", None
    except OSError:
        return "missing", None
    try:
        # The guarded reader: no link at the name, a regular file, bounded, and the
        # opened file must be inside crons/ (a stored spec can name anything).
        body = safe_read_file_bytes_nolink(
            str(_spec_file(spec)),
            str(scripts_dir(_ANY_SLUG).parent.parent),
            max_bytes=MAX_SCRIPT_BYTES,
        )
    except FileTooLargeError:
        return "changed", None
    except Exception:
        body = None
    if body is None:
        return "missing", None
    want = _spec_file(spec).stem.rpartition("_")[2]
    return ("intact" if hashlib.sha256(body).hexdigest() == want else "changed"), body


def script_changed(job: Any) -> bool:
    """Whether a refresh job's file is there and holds other bytes than its name hashes:
    a change. A missing or unreadable file is not one. Blocking IO."""
    return job_owner(job) is not None and _file_state(str(job.script))[0] == "changed"


async def report_changed(crons: Any, jobs: list[Any], *, decided: bool = False) -> set[str]:
    """Tell the owner that an approved refresh script changed, once per file: the
    enabled jobs on a changed file get the fire-time denial written under the store
    lock, and the alert goes out after it (``CronService.report_changed_script_async``).
    Nothing is dispatched. Called before any repair. *decided*: the caller's own read
    found each job changed. Returns the files whose denial could not be written: the
    caller does not repair those, so the evidence stays for the next finder."""
    by_file: dict[str, list[str]] = {}
    for job in jobs:
        if getattr(job, "enabled", False) is True and (
            decided or await asyncio.to_thread(script_changed, job)
        ):
            by_file.setdefault(str(job.script), []).append(job.id)
    failed: set[str] = set()
    for spec, job_ids in by_file.items():
        try:
            await crons.report_changed_script_async(job_ids, TAMPERED_ERROR)
        except Exception:
            logger.warning("page refresh: a changed script was not reported", exc_info=True)
            failed.add(spec)
    return failed


def turn_on_refusal(job: Any) -> str | None:
    """Why a refresh job may not be turned on, else ``None`` (and ``None`` for every
    other job): what no turn-on could make runnable, the key, today's policy on its
    type and body, and a file that does not hold its bytes. Blocking IO."""
    if not under_prefix(job):
        return None
    owner = job_owner(job)
    if owner is None:
        return MALFORMED_KEY_ERROR
    from kiro_crew.artifact_store.dashboard_refresh import refresh_type_ok

    if not refresh_type_ok(owner[1]):
        return MASKED_TYPE_ERROR
    return script_refusal(job)


#: The deny reason a run of a changed refresh script fails with.
TAMPERED_ERROR: Final[str] = (
    "Error: this Dashboard refresh script changed on disk after it was written, so it "
    "will not run. Ask the Bot to apply its page again to restore it, then turn it on "
    "again in Schedule."
)


#: The deny reason a run of a refresh job that is off fails with.
OFF_ERROR: Final[str] = (
    "Error: this Dashboard refresh script is off; the owner turns it on in Schedule"
)


class RefreshSkip(str):
    """A fire-time answer that is a SKIP, not a refusal: the run had nowhere to record.

    Typed so the gates tell it from a refusal by its class, never by its text: a
    skipped run keeps its previous outcome, writes no failure row, alerts no one and
    audits no denial (``cron_exec``). A refusal (a changed script, a job that is off,
    a page that does not run it, a policy) stays a plain ``str`` and a denial."""


def settle_skip(job: Any, reason: object) -> bool:
    """Settle *job*'s run as SKIPPED when a gate's answer is a :class:`RefreshSkip`
    (told by type, never by text): the previous outcome stands (``run_skipped``), no
    failure row or alert, no denial audited, and the run's own row says why. Any other
    answer returns ``False``, for the caller's deny path."""
    if not isinstance(reason, RefreshSkip):
        return False
    job.clear_carried_result()
    job.run_skipped = True
    job.set_run_result(str(reason))
    return True


#: The skip reason while a refresh has nowhere to record. A skip, not a failure: the
#: fire-time gate's refusals feed no auto-pause, so switching back on resumes the job.
NOT_RECORDING_SKIP: Final[str] = (
    "Skipped: {what} is off, so this Dashboard refresh has nowhere to record. It runs "
    "again on its schedule once it is on"
)


def _bot_paused_now(slug: str) -> bool:
    """:func:`bot_paused`, for a worker thread: the pause file is read synchronously
    (``crew_pause.load``). ``False`` when the Bot has no binding. Blocking IO."""
    from kiro_crew import crew_pause
    from kiro_crew import members as members_mod

    try:
        binding = members_mod.read_dm_binding(slug)
    except (OSError, members_mod.MemberSlugError):
        return False
    slot = binding.get("slot_key", "") if isinstance(binding, dict) else ""
    if not slot:
        return False
    crew_pause.load()
    return bool(crew_pause.root_paused(slot))


def _no_such_bot(slug: str) -> bool:
    """Whether a roster read whole and complete claims no crew for *slug*. ``False``
    when the roster cannot show that (unreadable or incomplete): then the page check
    decides. Blocking IO."""
    from kiro_crew import member_roster

    read = member_roster.roster_slugs()
    if read is None:
        return False
    slugs, complete = read
    return complete and slug not in slugs


async def bot_paused(slug: str) -> bool:
    """Whether Bot *slug*'s thread is paused (``crew_pause``): the scheduler then skips
    every run of its own jobs, refresh jobs included. ``False`` when it has no binding."""
    from kiro_crew import crew_pause
    from kiro_crew import members as members_mod

    try:
        binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
    except (OSError, members_mod.MemberSlugError):
        return False
    slot = binding.get("slot_key", "") if isinstance(binding, dict) else ""
    if not slot:
        return False
    await crew_pause.ensure_loaded()
    return bool(crew_pause.root_paused(slot))


def recording_off() -> str:
    """What stops a page refresh from recording now: ``"the Crew Dashboard"``, ``"the
    crew log"``, or ``""`` when both are on. Config and env reads: blocking."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.members import crew_panel_enabled

    if not crew_panel_enabled():
        return "the Crew Dashboard"
    if not crew_log_emit.enabled():
        return "the crew log"
    return ""


#: The record door's refusals that are an outage of the recording side, never the
#: script's doing: a switch off, no crew-log unit for the thread yet, the Bot's identity
#: unresolvable or not persisted (an older Bot whose run carries no member id), an
#: append that failed.
UNRECORDED_CODES: Final[frozenset[str]] = frozenset(
    {
        "crew_panel_disabled",
        "crew_log_off",
        "crew_log_unavailable",
        "member_identity_unavailable",
        "cron_not_member_bound",
        "append_failed",
        "gateway_unreachable",
    }
)
#: How a run that ended on such a refusal settles: a skip, not a failure.
UNRECORDED_SKIP: Final[str] = (
    "Skipped: this Dashboard refresh ran but its record could not be stored ({code}). "
    "It runs again on its schedule"
)
#: The terminal error of a script that ended on ``ctx.crew_log_append``'s refusal, as
#: the script runner reports it (``<type>: <message>``, ``cron_script_context``).
_REFUSED_APPEND = re.compile(
    r"RuntimeError: crew_log_append\(\) failed \((?P<code>[a-z_]+)\): .*", re.S
)


def unrecorded_reason(job: Any, error: str) -> str:
    """How a failed run of *job* that ended with *error* settles: the skip text when it
    is a page refresh job that ended on the record door's recording-side refusal, else
    ``""`` to count it as the failure it is. Read from the run's own terminal error, so
    a script that caught the refusal and then failed some other way still counts, and
    an ordinary script cron keeps every failure."""
    if job_owner(job) is None:
        return ""
    found = _REFUSED_APPEND.fullmatch(str(error or ""))
    if found is None or found["code"] not in UNRECORDED_CODES:
        return ""
    return UNRECORDED_SKIP.format(code=found["code"])


#: The deny reason a run fails with while the page in force cannot be read: nothing is
#: decided about its jobs (no sync removes one), so it waits for the page to be repaired.
UNREADABLE_PAGE_ERROR: Final[str] = (
    "Error: the Dashboard page in force cannot be read, so its refresh scripts do not "
    "run; apply the page again to repair it"
)


#: The deny reason a run of a refresh job the page in force does not declare fails with.
#: The deny reason for a refresh job whose file is gone or unreadable: no change, so no
#: changed-script alert, and a reason apart from ``TAMPERED_ERROR``, so its failure hash
#: never stands in for a later change.
MISSING_ERROR: Final[str] = (
    "Error: this Dashboard refresh script's file is missing, so it will not run. Ask the "
    "Bot to apply its page again to restore it."
)

#: The deny reason for a refresh script whose body today's policy refuses.
POLICY_SCRIPT_ERROR: Final[str] = (
    "Error: this Dashboard refresh script is refused by the current policy ({why}), so it "
    "will not run; ask the Bot to change it and apply the page again"
)

#: The deny reason for a command or message job under the refresh prefix.
NOT_A_SCRIPT_ERROR: Final[str] = (
    "Error: this job's key starts like a Dashboard refresh job's, but it is not a "
    "refresh script, so it will not run"
)

#: The deny reason for a job under the refresh prefix whose key names no page.
MALFORMED_KEY_ERROR: Final[str] = (
    "Error: this job's key starts like a Dashboard refresh job's but names no Bot page, "
    "so it will not run"
)

#: The deny reason for a refresh job whose type the current redactor would rewrite.
MASKED_TYPE_ERROR: Final[str] = (
    "Error: this Dashboard refresh script's type is refused by the current redaction "
    "policy, so it will not run; ask the Bot to rename it and apply the page again"
)

#: The launcher's refusal of a refresh job with no digest to verify its bytes against.
UNPINNED_ERROR: Final[str] = (
    "Error: this Dashboard refresh job has no digest to check its script against, so it "
    "will not run"
)

RETIRED_ERROR: Final[str] = (
    "Error: the Dashboard page in force does not run this refresh script; the next "
    "sync removes the job"
)


def run_refusal(job: Any) -> str | None:
    """Why a refresh job may not run now, else ``None`` (and ``None`` for every other
    job). Checked at every dispatch (``mcp_cron_vet.vet_job_at_fire_time``), so a
    "Run now" on a job still waiting for the owner, or one paused meanwhile, runs
    nothing, and neither does a job of a page not in force (one a failed sync
    left behind): the job runs only while the applied page declares its type with its
    script. Every job under the prefix is a refresh job: one whose key does not parse
    names no page, so it never runs. Blocking IO."""
    if not under_prefix(job):
        return None
    owner = job_owner(job)
    if owner is None:
        return MALFORMED_KEY_ERROR
    if getattr(job, "enabled", False) is not True:
        return OFF_ERROR
    slug, type_name = owner
    if _no_such_bot(slug):
        return MALFORMED_KEY_ERROR
    from kiro_crew.artifact_store.dashboard_refresh import refresh_type_ok

    if not refresh_type_ok(type_name):
        # Declarable when the page was applied; masked by today's redactor.
        return MASKED_TYPE_ERROR
    try:
        _version, entries = applied_refresh(slug)
    except PageUnreadable:
        return UNREADABLE_PAGE_ERROR
    if not any(
        e.get("type") == type_name and script_spec(slug, str(e.get("script") or "")) == job.script
        for e in entries
    ):
        return RETIRED_ERROR
    # Refusals before skips: a file changed after the owner's yes is refused and told
    # whatever else holds the run back.
    refused = script_refusal(job)
    if refused:
        return refused
    off = recording_off()
    if off:
        return RefreshSkip(NOT_RECORDING_SKIP.format(what=off))
    if _bot_paused_now(slug):
        # Paused after the gateway's own pause check (a run that waited for a
        # worker): the claim-time re-vet skips it, as the schedule would have.
        from kiro_crew import bot_pause

        return RefreshSkip(bot_pause.PAUSED_SKIP)
    return None


def expected_digest(job: Any) -> str:
    """The sha256 a refresh job's script must hash to (its file name's), else ``""``
    for every other job. The launcher runs only bytes that match it."""
    if job_owner(job) is None:
        return ""
    return Path(str(getattr(job, "script", "")).rsplit(":", 1)[0]).stem.rpartition("_")[2]


def script_refusal(job: Any) -> str | None:
    """Why a refresh job's script bytes may not run or turn on, else ``None`` (and
    ``None`` for every other job). ONE read of the file, and every check on that same
    buffer: the bytes its name hashes (``TAMPERED_ERROR`` for a file that is gone,
    unreadable or changed), then UTF-8, then today's policy, the cron body scan and the
    Schedule mask (``POLICY_SCRIPT_ERROR``, over ``dashboard_refresh.
    script_policy_refusal``, the save's own check). Policy on write, and again at run
    time: a body stored under an older policy, brought back by a rollback, Keep, a sync
    or a file written back, never runs or turns on once the policy refuses it. The
    launcher checks the bytes it sends again (``cron_script.run_script_sandboxed``).
    Blocking IO."""
    if job_owner(job) is None:
        return None
    from kiro_crew.artifact_store.dashboard_refresh import script_policy_refusal

    state, body = _file_state(str(getattr(job, "script", "")))
    if state == "missing":
        return MISSING_ERROR  # gone or unreadable: refused, but no change
    if state == "changed" or body is None:
        return TAMPERED_ERROR
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        return POLICY_SCRIPT_ERROR.format(why="it is not valid UTF-8")
    refused = script_policy_refusal(text)
    return POLICY_SCRIPT_ERROR.format(why=refused) if refused else None


#: The name of a file this module writes: ``<sha256>.py``. Only such names are
#: ever deleted, so a helper someone keeps in the folder stays.
_SCRIPT_NAME = re.compile(r"[0-9a-f]{64}\.py")


@contextlib.contextmanager
def _pinned_scripts_dir(slug: str, *, create: bool = False, parent: bool = False) -> Iterator[Any]:
    """Bot *slug*'s scripts folder, pinned from the data home down with no link on the
    way (``platform_compat.pinned_directory``), or ``None`` when it does not exist.

    ``crons/`` is writable by agents, and this runs in the gateway, outside their
    sandbox: a link planted at any folder on the way would point its writes and
    deletes at a folder the agent cannot touch itself. A link raises ``OSError``.
    The walk starts at the data home's real path: the data home itself may be a link
    the owner made (to another disk), and only the folders below it are agent-written.
    *parent* stops one folder short, for removing the Bot's folder itself.
    """
    from kiro_crew import platform_compat

    folder = scripts_dir(slug)
    with contextlib.ExitStack() as stack:
        current = stack.enter_context(
            platform_compat.pinned_directory(os.path.realpath(folder.parents[2]), links_only=True)
        )
        for name in folder.parts[-3:-1] if parent else folder.parts[-3:]:
            if create and not current.is_dir(name) and not current.is_link(name):
                # Another Bot's sync may make the shared folder first: then it is
                # opened below through the same no-follow child check.
                with contextlib.suppress(FileExistsError):
                    if platform_compat.IS_POSIX:
                        os.mkdir(name, 0o700, dir_fd=current.fileno())
                    else:  # no dir_fd: by path, while the parent's handle holds it still
                        os.mkdir(os.path.join(current.path, name), 0o700)
            if not create and not current.is_dir(name):
                if current.is_link(name):
                    raise OSError(f"{folder} has a link on its path")
                yield None
                return
            current = stack.enter_context(current.child(name))
        yield current


def _write_into(pin: Any, name: str, body: bytes) -> None:
    """Write *body* as *name* inside the pinned folder *pin*."""
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import atomic_write, atomic_write_at

    if platform_compat.IS_POSIX:
        atomic_write_at(pin.fileno(), name, body)
    else:  # no dir_fd on Windows: by path, while the handle holds the folder still
        atomic_write(Path(pin.path) / name, body)


def _drop(pin: Any, keep: set[str]) -> None:
    """Delete the script files in *pin* whose names *keep* does not hold."""
    for name in pin.names():
        if _SCRIPT_NAME.fullmatch(name) and name not in keep:
            pin.unlink(name)


def remove_scripts(slug: str) -> None:
    """Delete Bot *slug*'s applied-script files, the gateway's own copies. Blocking IO.

    A slug that does not name a folder directly under the root removes nothing.
    """
    try:
        scripts_dir(slug)
    except ValueError:
        logger.warning("page refresh: not removing scripts for invalid slug %r", slug)
        return
    try:
        with _pinned_scripts_dir(slug) as pin:
            if pin is None:
                return
            _drop(pin, set())
    except OSError:
        logger.warning("page refresh: %s's scripts folder was not removed", slug, exc_info=True)
        return
    with contextlib.suppress(OSError), _pinned_scripts_dir(slug, parent=True) as above:
        if above is not None:
            above.rmdir(slug)  # refused when something else was put there: left as is


def _record_is_linked(slug: str) -> bool:
    """Whether Bot *slug*'s page record is refused for a link on its way (which the
    store reads as no record), rather than absent. Blocking IO."""
    from kiro_crew.dashboard_templates import instance as instance_store
    from kiro_crew.dashboard_templates.instance_read import LinkedLevel

    try:
        instance_store._read_file(slug, instance_store._RECORD_FILE)
    except LinkedLevel:
        return True
    except OSError:
        return False
    return False


def applied_package(slug: str) -> tuple[int, dict[str, Any] | None]:
    """``(instance version, package)`` of the page in force for Bot *slug*.

    ``None`` for a page that pins no package (a template page). A pin that cannot be
    read or parsed raises :class:`PageUnreadable`: a sync must not read it as "no
    refresh scripts" and remove the jobs. Blocking file IO.
    """
    from kiro_crew.artifact_store.dashboard_package import parse_package
    from kiro_crew.dashboard_templates import instance as instance_store

    try:
        record = instance_store.read(slug)
    except (instance_store.InstanceError, OSError) as exc:
        # A record that cannot be read (damaged, or not an object) decides nothing.
        raise PageUnreadable(f"{slug}'s page record cannot be read: {exc}") from None
    if record.state == instance_store.STATE_EMPTY and _record_is_linked(slug):
        # The store answers a linked record "never adopted", for the page's readers;
        # here that would remove the jobs the owner turned on.
        raise PageUnreadable(f"{slug}'s page record is behind a link")
    if record.state == instance_store.STATE_ERROR:
        # A record of another schema, or with no version, is damaged, not empty: it must
        # not read as "no package" and remove the jobs the owner turned on.
        raise PageUnreadable(f"{slug}'s page record is damaged: {record.state_reason}")
    if getattr(record, "package_malformed", False):
        # Read as released for the frame, but damage here: a sync must not remove the
        # jobs the owner turned on because a pin was hand-edited.
        raise PageUnreadable(f"{slug}'s page record pins a package it cannot name")
    if not record.package_slug or not record.package_digest:
        return record.instance_version, None
    pinned = instance_store.pinned_package(record)
    if pinned is None:
        raise PageUnreadable(f"{slug}'s pinned page cannot be read")
    try:
        return record.instance_version, parse_package(pinned.content)
    except Exception as exc:
        raise PageUnreadable(f"{slug}'s pinned page does not parse: {exc}") from None


def source_labels(package: Mapping[str, Any] | None) -> dict[str, str]:
    """``{refresh type: label}``: the label of the field that binds ``custom.latest.<type>``.

    Only a field bound to the whole record (``latest.<type>`` or its ``.data``) names
    the source: one bound to a part of it (``latest.ci.data.failed``, "Failed") names
    that part, and would read on the bar as the source's state."""
    out: dict[str, str] = {}
    types = ((package or {}).get("model") or {}).get("types") or {}
    for name, spec in sorted(types.items()):
        source = spec.get("source") if isinstance(spec, Mapping) else None
        if not isinstance(source, Mapping) or source.get("fold") != "custom":
            continue
        parts = str(source.get("path") or "").split(".")
        whole = len(parts) == 2 or (len(parts) == 3 and parts[2] == "data")
        if whole and parts[0] == "latest" and parts[1] not in out:
            out[parts[1]] = str(spec.get("label") or name)
    return out


def applied_refresh(slug: str) -> tuple[int, list[dict[str, Any]]]:
    """``(instance version, refresh entries)`` of the page in force for Bot *slug*.

    ``(version, [])`` for a template page and a page with no ``refresh``: neither runs
    a script. A pin that cannot be read raises :class:`PageUnreadable`, so no caller
    reads it as "no scripts" and removes jobs. Blocking file IO.
    """
    version, package = applied_package(slug)
    if package is None:
        return version, []
    record_version = version
    entries = package.get("refresh") or []
    return record_version, [dict(e) for e in entries if isinstance(e, Mapping)]


def _swapped_specs(slug: str, entries: list[dict[str, Any]]) -> set[str]:
    """The specs of the entries whose file is gone or holds other bytes than its name
    hashes: the ones a write-back would restore. Blocking IO, read only."""
    out: set[str] = set()
    for entry in entries:
        path = script_path(slug, entry["script"])
        if not script_intact(f"{path}:refresh"):
            out.add(script_spec(slug, entry["script"]))
    return out


def _write_scripts(slug: str, entries: list[dict[str, Any]], repair: set[str]) -> None:
    """Write the source of each entry whose spec is in *repair* (gone or changed, from
    the ONE read :func:`_swapped_specs` made), so applying the page restores an edited
    script only after its job went off. A file that changes after that read is not
    written: the launcher refuses it, and the next apply repairs it. Blocking IO."""
    if not repair:
        return
    with _pinned_scripts_dir(slug, create=True) as pin:
        for entry in entries:
            path = script_path(slug, entry["script"])
            if script_spec(slug, entry["script"]) in repair:
                # Bytes, so no newline translation changes what the name hashes.
                _write_into(pin, path.name, entry["script"].encode("utf-8"))


def _drop_unused_scripts(slug: str, entries: list[dict[str, Any]], held: set[str]) -> None:
    """Delete the script files no entry names, once their jobs are gone, except the
    *held* specs (a change whose denial is not written yet). Blocking IO."""
    keep = {script_path(slug, e["script"]).name for e in entries}
    keep |= {_spec_file(spec).name for spec in held}
    with _pinned_scripts_dir(slug) as pin:
        if pin is not None:
            _drop(pin, keep)


def _matches(job: Any, script: str, every_secs: int) -> bool:
    """Whether *job* already runs *script* every *every_secs*.

    Its ``enabled`` state is not part of the definition: a job the person paused, or
    the cron service auto-paused after repeated failures, stays paused with its run
    history. Its ``member_id`` is the store's resolved id, so it is not compared.
    """
    schedule = getattr(job, "schedule", None)
    return (
        getattr(job, "script", "") == script
        and getattr(schedule, "kind", "") == "every"
        and getattr(schedule, "every_secs", None) == every_secs
    )


async def strict_jobs(crons: Any) -> list[Any]:
    """Every cron job, enabled or not, read for a step that decides, writes or deletes.

    Strict: a busy or unreadable store raises before the caller counts a job or touches
    a file, rather than deciding from a cache another process changed. A store file that
    is gone while this service still holds jobs raises too: its next write would put
    those jobs back beside whatever the caller decided from an empty list.
    """
    jobs = await crons.list_jobs_async(include_disabled=True, strict=True)
    held = getattr(crons, "list_jobs", None)
    if not jobs and held is not None and held(include_disabled=True):
        from kiro_crew.cron_service.store import CronStoreUnreadable

        raise CronStoreUnreadable("the cron store file is gone while jobs are still held")
    return list(jobs)


async def refresh_jobs(crons: Any, slug: str, *, strict: bool = True) -> list[Any]:
    """Every refresh job of Bot *slug*, enabled or not: its key parses to *slug*.

    *strict* (:func:`strict_jobs`) for a step that decides, writes or deletes. A view
    passes ``False``: it reads the cache when the store is busy, so a save in progress
    does not make what it shows flicker."""
    if strict:
        jobs = await strict_jobs(crons)
    else:
        jobs = await crons.list_jobs_async(include_disabled=True)
    return [j for j in jobs if (job_owner(j) or ("",))[0] == slug]


#: One sync at a time per Bot. Each reads the version in force INSIDE the lock, so
#: of two transitions the later sync installs the newer version, whatever order the
#: two callers resumed in. Keyed by event loop (weakly), because an asyncio lock
#: belongs to one loop and a loop that ends takes its locks with it.
_SYNC_LOCKS: (
    "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, "
    "weakref.WeakValueDictionary[str, asyncio.Lock]]"
) = weakref.WeakKeyDictionary()


def _names_a_bot(slug: str, member: str) -> bool:
    """Whether *slug* (bound to *member*) is a Bot's page, which alone can carry refresh
    scripts: a chat bound to no Bot has no member and a ``session:<digest>`` page key."""
    from kiro_crew.dashboard_templates import instance as instance_store
    from kiro_crew.members import validate_slug

    if not member or instance_store.is_session_key(slug):
        return False
    try:
        validate_slug(slug)
    except ValueError:
        return False
    return True


def _lock(slug: str) -> asyncio.Lock:
    """Bot *slug*'s lock on this loop. Held weakly: holders and waiters keep it, so
    they share one, and an idle one goes with its last user."""
    locks = _SYNC_LOCKS.setdefault(asyncio.get_running_loop(), weakref.WeakValueDictionary())
    lock = locks.get(slug)
    if lock is None:
        lock = locks[slug] = asyncio.Lock()
    return lock


@contextlib.asynccontextmanager
async def transition(slug: str) -> Any:
    """Hold Bot *slug*'s sync lock across a page change AND its ``sync(held=True)``, so
    the reply's counts describe the version that caller committed: with the lock taken
    only for the sync, a later change committed between the two would be installed,
    and counted, under the earlier caller's reply.

    shortcut: in-process only; a change committed by another process between the two
    steps still lands in this reply. Upgrade if a second writer of pages appears.
    """
    async with _lock(slug):
        yield


async def sync(
    crons: Any, slug: str, member: str, label: str = "", *, held: bool = False
) -> dict[str, int]:
    """:func:`_sync` under Bot *slug*'s lock (*held*: the caller holds it through
    :func:`transition`). A page that names no Bot (a root session's own page) has no
    refresh scripts, so there is nothing to reconcile."""
    if not _names_a_bot(slug, member):
        return {"kept": 0, "added": 0, "removed": 0}
    if held:
        return await _sync(crons, slug, member, label)
    async with _lock(slug):
        return await _sync(crons, slug, member, label)


async def _sync(crons: Any, slug: str, member: str, label: str = "") -> dict[str, int]:
    """Make the cron store hold exactly the applied page's refresh jobs for Bot *slug*.

    One job per ``refresh`` entry of the version in force, running that entry's
    file every ``every_min`` minutes as *member*. A job that already matches is left
    as it is (run history included), and one whose interval alone changed is
    rescheduled in place; a changed script is removed and added again under
    the same key, the installer contract (``goal_reminder.sync_schedule``); a job no
    entry names is removed, and so is its file. Idempotent, so a restart or a second
    call adds nothing. Returns ``{"kept", "added", "removed"}``.
    """
    counts = {"kept": 0, "added": 0, "removed": 0}
    if crons is None:
        return counts
    _version, entries = await asyncio.to_thread(applied_refresh, slug)
    wanted = {
        e["type"]: (
            script_spec(slug, e["script"]),
            int(e["every_min"]) * 60,
        )
        for e in entries
    }
    jobs = await refresh_jobs(crons, slug)
    # An unreadable store lists as empty: that is a failure, not "no jobs", and going
    # on would drop files that jobs still in the store run.
    crons.raise_if_store_unreadable()
    # A file swapped for other bytes may have been approved while it held them, so its
    # job goes off BEFORE the package's bytes are written back: a sync that fails after
    # the write would otherwise leave an enabled job on bytes the owner never saw, and
    # a retry would find the file intact and skip the turn-off.
    swapped = await asyncio.to_thread(_swapped_specs, slug, entries)
    gone: set[str] = set()
    turned_off: set[str] = set()
    # Told BEFORE the approved bytes go back, once per file: after the write nothing
    # shows that the file was changed.
    # An outgoing job (one whose script the page does not name) is told too: removing it and its
    # file would leave no later finder the change.
    specs = {spec for spec, _secs in wanted.values()}
    unreported = await report_changed(
        crons,
        [j for j in jobs if getattr(j, "script", "") in swapped or j.script not in specs],
    )
    swapped -= unreported  # not repaired until its denial is written
    for job in jobs:
        # Any job on a file about to be written back, whatever its type: a page may
        # move a script to another type, and the old type's job runs the same file.
        if getattr(job, "script", "") in swapped:
            if getattr(job, "enabled", False):
                if await crons.enable_job_async(job.id, False):
                    turned_off.add(job.id)
                else:
                    gone.add(job.id)  # deleted meanwhile: added again below, off
    await asyncio.to_thread(_write_scripts, slug, entries, swapped)
    kept: set[str] = set()
    removed: list[str] = []
    try:
        for job in jobs:
            type_name = job_type(job)
            want = wanted.get(type_name)
            if (
                want is not None
                and type_name not in kept
                and job.id not in gone
                and getattr(job, "script", "") == want[0]
            ):
                if not _matches(job, *want):
                    # Same script, new interval: rescheduled in place, so the job keeps
                    # its id, run history and the owner's on/off state. A job deleted
                    # meanwhile is not kept: it is added again below.
                    if await crons.update_job_async(job.id, every_secs=want[1]) is None:
                        continue
                kept.add(type_name)
                counts["kept"] += 1
                if job.id in turned_off:
                    # Said in the reply like a new script: it waits for the owner
                    # again. Counted only when it stays: a job removed below is
                    # replaced by one the "added" count already says.
                    counts["turned_off"] = counts.get("turned_off", 0) + 1
                continue
            if job.script in unreported:
                # Its denial is not written: the job and its file stay as evidence for
                # the next finder, and its type's new job waits for that sync.
                kept.add(type_name)
                continue
            if await crons.remove_job_async(job.id, actor=_ACTOR, source=_SOURCE):
                counts["removed"] += 1
            # Its run is stopped either way: a job Schedule removed meanwhile may run.
            removed.append(job.id)
    finally:
        # A run of a retired job is stopped, as a Schedule delete stops it, so the old
        # script never runs beside its replacement. In a `finally`: a removed job's id
        # is gone from the store, so when a later update or removal in this loop fails,
        # no later sync could stop its run.
        await _end_runs(crons, removed)
    for type_name, (script, every_secs) in sorted(wanted.items()):
        if type_name in kept:
            continue
        await crons.add_managed_job_async(
            managed_key(slug, type_name),
            name=f"Dashboard refresh: {label or slug} {type_name}"[:200],
            message=(
                f"Refresh the {type_name} data on {label or slug}'s Dashboard page. "
                "Written by the Bot: turn it on here to let it run."
            ),
            every_secs=every_secs,
            script=script,
            member_id=member,
            silent=True,
            hide_in_chat=True,
            persistent_session=False,
            minimal_context=True,
            # OFF until the owner turns it on (the Schedule page, an owner-only
            # write): a script a Bot wrote runs on the gateway host, so a new or
            # changed one waits for a person, as a `cron_add` script waits for the
            # approval card. Stored off from its first write, so no Run now, Heartbeat
            # or schedule can run it before then. An unchanged script keeps its job,
            # and with it the owner's earlier yes.
            enabled=False,
        )
        counts["added"] += 1
    # Last, so a sync that fails above leaves every file a remaining job still runs.
    await asyncio.to_thread(_drop_unused_scripts, slug, entries, unreported)
    if unreported:
        # Every other job is reconciled; a changed file whose denial was not written
        # keeps its job and file, and the caller says the sync failed (start-up logs it).
        raise RuntimeError(
            "a changed refresh script could not be reported, so its job is kept until "
            "the next sync"
        )
    return counts


async def _end_runs(crons: Any, removed: list[str]) -> None:
    """Stop the runs of the jobs in *removed* (already gone from the store)."""
    if removed:
        from kiro_crew.cron_service.removed_runs import end_removed_runs

        await end_removed_runs(crons, removed)


class PageUnreadable(RuntimeError):
    """The page in force pins a package that cannot be read: nothing is decided."""


def _roster() -> tuple[set[str], dict[str, str], bool]:
    """``(claimed, bots, sure)``: every slug a crew in the roster derives, the Bots
    whose page is synced (``{slug: crew name}``), and whether the roster can show a
    Bot gone. Blocking IO.

    The ROSTER decides which Bots exist (``member_roster.roster_slugs``, the base of
    the delete path's own check), not a DM binding: a Bot whose DM was never opened
    has no binding and still owns its page and jobs. A slug is synced only when
    EXACTLY ONE addressable crew derives it, the rule its page is served by
    (``members_access._member_names_for_slug``, ``dashboard_slug_ambiguous``): with two,
    a job would be made for whichever name came last. Such a slug stays claimed, so its
    jobs are kept. *sure* is ``False`` when the roster cannot be read as a whole, may
    miss a crew, or reads empty: then nothing is pruned.
    """
    from kiro_crew.dashboard.handlers.members import _member_name_is_addressable
    from kiro_crew.member_roster import roster_slugs

    roster = roster_slugs()
    if roster is None:
        return set(), {}, False
    owners, complete = roster
    bots: dict[str, str] = {}
    for slug, names in owners.items():
        addressable = [n for n in names if _member_name_is_addressable(n)]
        if len(addressable) == 1:
            bots[slug] = addressable[0]
    return set(owners), bots, complete and bool(owners)


async def sync_all(crons: Any) -> None:
    """:func:`sync` for every Bot, and removal of refresh jobs whose Bot is gone.

    Run once when the scheduler starts, so the store matches the pages in force
    whatever happened while the gateway was down. A Bot is gone only when a roster
    that was read whole holds no crew deriving its slug (:func:`_roster`). A roster
    that is unsure changes nothing at all: a crew it may have missed could share a
    slug a visible Bot's sync would act on, and every apply syncs its own Bot anyway.
    Each Bot's failure is logged and the rest go on.
    """
    if crons is None:
        return
    claimed, bots, sure = await asyncio.to_thread(_roster)
    if not sure:
        logger.warning("page refresh: the roster is unsure, so no refresh job is changed")
        return
    jobs = await strict_jobs(crons)
    # An unreadable store lists as empty; going on would decide from nothing.
    crons.raise_if_store_unreadable()
    stray: dict[str, list[Any]] = {}
    for job in jobs:
        parsed = parse_managed_key(getattr(job, "managed_by", ""))
        if parsed is None:
            continue  # not a page's job: a malformed key is left alone
        if parsed[0] not in claimed:
            stray.setdefault(parsed[0], []).append(job)
    await _remove_stray(crons, stray)
    for slug, member in bots.items():
        try:
            await sync(crons, slug, member, member)
        except Exception:
            logger.warning("page refresh: syncing %s's refresh jobs failed", slug, exc_info=True)


async def _remove_stray(crons: Any, stray: dict[str, list[Any]]) -> None:
    """Remove the jobs and files of the Bots in *stray*, each under the lock `sync`
    takes and decided again there: a Bot made since the snapshot keeps its jobs."""
    for slug, slug_jobs in stray.items():
        async with _lock(slug):
            claimed, _bots, sure = await asyncio.to_thread(_roster)
            if not sure or slug in claimed:
                continue
            removed: list[str] = []
            try:
                try:
                    for job in slug_jobs:
                        await crons.remove_job_async(job.id, actor=_ACTOR, source=_SOURCE)
                        removed.append(job.id)
                finally:
                    # The same rule as `_sync`: a removal that committed before a later
                    # one failed still has its run stopped.
                    await _end_runs(crons, removed)
            except Exception:
                # Its files stay for the jobs still in the store; a retired job is
                # refused at each fire, and the next start tries again.
                logger.warning(
                    "page refresh: removing %s's refresh jobs failed", slug, exc_info=True
                )
                continue
            await asyncio.to_thread(remove_scripts, slug)


#: The start-up syncs in flight, held so a task is not collected before it runs.
_SYNC_TASKS: set[asyncio.Task[None]] = set()


def schedule_sync_all(crons: Any) -> None:
    """Run :func:`sync_all` once in the background, off the scheduler's start path."""

    async def _run() -> None:
        try:
            await sync_all(crons)
        except Exception:
            logger.warning("page refresh: the start-up sync failed", exc_info=True)

    task = asyncio.get_running_loop().create_task(_run())
    _SYNC_TASKS.add(task)
    task.add_done_callback(_SYNC_TASKS.discard)
