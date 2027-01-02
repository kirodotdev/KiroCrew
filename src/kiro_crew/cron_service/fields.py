"""What a valid cron job is, and what a valid change to one is.

The persistence chokepoint for every create surface (dashboard, MCP, CLI, apps
SDK, onboarding import): :func:`build_job` validates the fields and constructs
the job BEFORE any store I/O, and :func:`apply_job_update` validates a partial
update against the freshly reloaded job and only then assigns, so a refused
change never leaves a half-applied job for a later save to persist. Both run
their string fields through one table (:data:`_CRON_STRING_FIELD_CAPS`), whose
caps match the REST/MCP boundary schemas.

The store transaction around them -- lock, reload, save -- is the service's.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from typing import Any

from kiro_crew import cron_script
from kiro_crew.cron_service import approval_modes as job_modes
from kiro_crew.cron_service.execution import _SUBPROC_CLEANUP_ALLOWANCE_SECS
from kiro_crew.cron_service.identity import agent_sequence_dispatches
from kiro_crew.cron_service.model import (
    _ALERT_AFTER_DEFAULT,
    _AUTO_PAUSE_THRESHOLD,
    APP_SCHEDULE_HOOK,
    HOOK_JOB_DEFAULT_TIMEOUT_SECS,
    HOOK_JOB_MAX_TIMEOUT_SECS,
    CronJob,
    CronSchedule,
    validate_alert_after_failures,
    validate_auto_pause_after_failures,
    validate_on_tab_close,
)
from kiro_crew.cron_service.schedule import (
    LOCAL_TIMEZONE,
    is_local_timezone,
    is_valid_skip_date,
    is_valid_timezone,
    pin_random_cron_fields,
    runs_more_than_once_a_day,
    validate_cron_expr,
)
from kiro_crew.cron_service.store import _is_representable_number, job_record
from kiro_crew.cron_service.zone_default_migration import release_legacy_zone
from kiro_crew.validation import CHANNEL_MAX_LEN, MAX_CRON_MESSAGE, MAX_SHORT_STRING

_MIN_INTERVAL_SECS = 60
#: What a loop job's target begins with (``scheduling.loops``): its interval may be edited
#: down to the quiet time it is armed with (``scheduling.idle.SOONEST_SECS``).
LOOP_TARGET_PREFIX = "wakes-loop:"
#: The longest ``every`` interval, 30 days: the MCP ``cron_add`` and ``cron_update``
#: schemas' ``max_val`` for ``every`` (``validation_parts/cron_schemas.py``).
_MAX_INTERVAL_SECS = 86400 * 30
_EVERY_PAST_CEILING = (
    "An interval can be at most 30 days. For a longer gap, use a cron expression, "
    "such as 0 9 1 */2 * for 9:00 on the 1st of every second month."
)


def refuse_every_past_ceiling(every_secs: float | None) -> None:
    """Refuse a new ``every`` interval above :data:`_MAX_INTERVAL_SECS`.

    The doors a person uses call it: ``kirocrew cron add`` and ``cron update``
    (``--every``), ``POST /api/crons`` and the dashboard's update route. The MCP
    tools have the same bound in their schemas. The store itself (``add_job``,
    :func:`apply_job_update`) does not, so an app, the Crew API and an import
    keep the intervals they were given.
    """
    # A value that is not a finite number is left to build_job's own refusal.
    if (
        every_secs is not None
        and _is_representable_number(every_secs)
        and every_secs > _MAX_INTERVAL_SECS
    ):
        raise ValueError(_EVERY_PAST_CEILING)


_PROJECT_PATH_AGENT_ONLY = (
    "project_path applies only to agent (message) jobs: a --script or "
    "--command job runs no agent session, so it has no project rules to load."
)


def resolve_project_path(raw: str) -> str:
    """Validate a job's ``project_path`` and return its resolved form.

    ``""`` stays ``""`` (no project directory: today's cwd). Anything else goes
    through the chat folder's own project-directory validator
    (``_validate_project_dir``: absolute or ``~``, ``realpath``, no
    ``canonical_path_refusal``, an existing directory), so the two fences cannot
    drift. A UNC-shaped path is refused after it, and on Windows also before
    it, so a share is never probed; elsewhere a raw ``//`` names no host.
    Raises ``ValueError`` naming the rule. Called on
    every write AND at every fire, so a directory that was removed, or that a
    symlink now points somewhere sensitive, fails the run loudly instead of
    running it with no project rules.
    """
    from kiro_crew.dashboard.chat_folders_paths import _validate_project_dir
    from kiro_crew.hooks import is_unc_shape

    if not raw:
        return ""
    if not isinstance(raw, str):
        raise ValueError("project_path must be a string")
    if os.name == "nt" and is_unc_shape(raw):
        raise ValueError("project_path must be a local directory, not a network share")
    resolved, err = _validate_project_dir(raw)
    if err:
        raise ValueError(f"project_path: {err}")
    if is_unc_shape(resolved):
        raise ValueError("project_path must be a local directory, not a network share")
    return resolved


def cron_session_cwd(job: CronJob, resolved_cwd: str | None) -> str | None:
    """The cwd a fire of *job* runs its agent session in.

    A job with no ``project_path`` keeps *resolved_cwd* (the bound agent's
    workspace, or ``None`` for the per-session scratch directory), so every
    job written before the field existed fires exactly as it did. A job with
    one runs there: the project directory outranks the agent's workspace,
    because it is the more specific, per-job choice. The path is re-checked
    here; a directory that cannot be used raises ``RuntimeError`` so
    the run fails visibly rather than running without the project's rules.
    Blocking (``realpath``/``isdir``): call it off the event loop.
    """
    # The store coerces a non-string to "" on load (``_guard_str``); the same
    # reading here keeps a job object from any other source on today's cwd.
    project_path = getattr(job, "project_path", "")
    if not isinstance(project_path, str) or not project_path:
        return resolved_cwd
    try:
        return resolve_project_path(project_path)
    except ValueError as exc:
        refusal = RuntimeError(
            f"Cron '{job.name}': project_path {job.project_path!r} can no longer be "
            f"used ({exc}), so the run did not start. Fix the directory, or clear it "
            f"with `kirocrew cron update {job.id} --project-path=`."
        )
        # Not weather: the transient-retry ladder must count it a failure.
        refusal.transient = False  # type: ignore[attr-defined]
        raise refusal from exc


# Shown verbatim under the Schedule form's Save button, so it names the rule
# and the next step rather than only the refusal. A switch is named by the
# form's label, with the field the CLI and the tools take in parentheses.
_CHAT_FOLDER_NEEDS_PERSISTENT = (
    "Filing runs into a chat folder needs a chat tab to file: a job on a fresh "
    "session each run has one only when it starts each run in a new chat. Clear "
    'the chat folder, turn off "Fresh session each run" (persistent_session true), '
    'or turn on "Start each run in a new chat" (new_chat_per_run).'
)

_NEW_CHAT_PER_RUN_NEEDS_STATELESS = (
    '"Start each run in a new chat" (new_chat_per_run) needs a fresh session '
    'per run: turn on "Fresh session each run" (persistent_session false), or '
    "turn the new chat per run off."
)

# Each run keeps a tab, and every tab counts against the dashboard's live-tab
# ceiling, so the switch is held to jobs that run at most once a day.
_NEW_CHAT_PER_RUN_TOO_OFTEN = (
    '"Start each run in a new chat" (new_chat_per_run) is for jobs that run at '
    "most once a day: every run keeps a chat tab. Use a schedule with at least "
    "24 hours between runs, or turn it off. For a job that runs more often, "
    '"Fresh session each run" (persistent_session false) gives each run a '
    "fresh session without a chat tab."
)

_NOTIFY_ONLY_MESSAGE_ONLY = (
    "A reminder (notify_only) delivers its message as written: it cannot also "
    "run a script, a command or several agents."
)
# ``silent`` leaves notifying to the agent's own ``send_message``; a reminder runs
# no agent, so a silent one would reach nobody while its run reads as a success.
_NOTIFY_ONLY_NOT_SILENT = (
    "A reminder (notify_only) is delivered as written, and silent turns that "
    "delivery off: it has no agent turn to notify instead. Leave silent off, or "
    "make it a message job without notify_only and let the agent decide when to "
    "notify."
)
_NEW_CHAT_PER_RUN_AGENT_ONLY = (
    "A new chat per run applies to a single-agent (message) job: a script, "
    "command or multi-agent job never opens a chat tab."
)

_APP_JOB_RENAME_REFUSED = (
    "This schedule belongs to an app, which names it: renaming it would cut it off "
    "from the chats it opened. Change the name in the app instead."
)

# Table-driven string-field caps for the persistence chokepoint. Every
# caller-supplied string field persisted by _build_job/_update_job_locked
# is listed here with its cap matching the REST/MCP boundary schemas
# (CRON_ADD_SCHEMA / cron_update ToolSchema in validation_parts/cron_schemas.py). A helper
# iterates this table so adding a field requires ONE edit, not two.
_CRON_STRING_FIELD_CAPS: tuple[tuple[str, int], ...] = (
    ("name", MAX_SHORT_STRING),
    ("message", MAX_CRON_MESSAGE),
    ("channel", CHANNEL_MAX_LEN),
    ("thread_ts", 30),
    ("channel_type", MAX_SHORT_STRING),
    ("target_id", MAX_SHORT_STRING),
    ("agent_id", MAX_SHORT_STRING),
    ("member_id", MAX_SHORT_STRING),
    ("created_by", MAX_SHORT_STRING),
    ("source_preset", MAX_SHORT_STRING),
    ("source_template_prompt", MAX_CRON_MESSAGE),
    ("folder_id", MAX_SHORT_STRING),
    ("chat_folder_id", MAX_SHORT_STRING),
    ("target_session_key", MAX_SHORT_STRING),
    # CLI-only today (no CRON_ADD_SCHEMA entry), so the general ID cap applies.
    ("project_path", MAX_SHORT_STRING),
    ("header", MAX_SHORT_STRING),
    ("session_key", MAX_SHORT_STRING),
    ("model", MAX_SHORT_STRING),
    ("command", 5000),
    ("script", 200),
    # A hook job's hook name (``APP_SCHEDULE_HOOK``); ``check_hook_job`` holds the value.
    ("hook", MAX_SHORT_STRING),
    ("timezone", 50),
    # Written by the app bridge alone (a sha256 hex digest); listed so the
    # create and update gates type-check it like every other persisted string.
    ("app_manifest_digest", MAX_SHORT_STRING),
    # Secret-grant fields have no boundary FieldSpec: the pins are sha256 hex
    # digests computed server-side by the grant endpoint / cron_secret_request
    # tool (grant validity is enforced by pin equality at fire time, not by
    # this length gate). Per the no-schema convention they use the general ID cap.
    ("secret_env_pin", MAX_SHORT_STRING),
    ("secret_env_pending_pin", MAX_SHORT_STRING),
    ("secret_env_resurfaced_pin", MAX_SHORT_STRING),
    # The owner's deny-rule allow route mints this digest; validity is the pin check.
    ("deny_rule_allows_pin", MAX_SHORT_STRING),
    # A Crew API schedule's ``conv_`` and ``resp_`` ids (``crew_api_schedules``), written
    # by the gateway alone; no boundary FieldSpec, so the general ID cap applies.
    ("crew_api_conversation", MAX_SHORT_STRING),
    ("crew_api_response", MAX_SHORT_STRING),
    ("crew_api_status", MAX_SHORT_STRING),
)

#: A character a job's ``name`` may not carry: every ``Cc`` control character but
#: TAB, plus the two Unicode line/paragraph separators Python does not end a line
#: at. The name is interpolated with ``%s`` into dozens of gateway log lines
#: (``cron_exec``, ``cron_fire``, ``cron_failure``, ``cron_delivery`` and the
#: rest), so one line break in it splits a single log line in two and the
#: continuation reads as an unlabelled message. Checked beside the caps table on
#: purpose: this is the one gate EVERY create and update surface runs -- MCP
#: tool, REST, CLI, apps SDK, onboarding import -- which is also why the name's
#: cap lives here (``test/test_cron_name_cap.py``). TAB is kept: it draws on one
#: line, the same Cc-but-tab rule ``change_card_catalog_kinds`` applies to the
#: text a card draws. ``message`` deliberately gets no such rule: it is a
#: multi-line prompt and is meant to carry line breaks.
#: The shape of an id ``build_job`` makes (``uuid4().hex[:8]``), the only one it reuses.
_KEPT_JOB_ID_RE = re.compile(r"[0-9a-f]{8}")
_NAME_LINE_BREAK_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]")


# The shape of an installer's provenance key (CronJob.managed_by). Deliberately
# not in _CRON_STRING_FIELD_CAPS: that table also gates apply_job_update, and
# the key is create-only. ASCII, starting with an alphanumeric, so it is never
# confusable with a flag, never carries whitespace or a control character, and
# always compares on bytes the way the installer that recomputes it expects.
MANAGED_BY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")


def validate_managed_by(key: str) -> str:
    """Return *key* when it is a usable installer key, else raise ``ValueError``."""
    if not isinstance(key, str) or not MANAGED_BY_RE.fullmatch(key):
        raise ValueError(
            "managed-by key must be 1-200 ASCII characters from A-Z a-z 0-9 . _ : / @ + - "
            "and start with a letter or digit"
        )
    return key


def check_delivery_pin(channel: str | None, channel_type: str, target_id: str) -> None:
    """Refuse a job left with two pinned destinations, or half of the channel pair.

    ``channel_type`` and ``target_id`` name one destination together, as in
    ``send_message``; ``channel`` names a Slack one. Both at once would leave
    delivery to guess which one the user meant. A ``thread_ts`` is not judged:
    it names a thread only inside ``channel``, and nothing on the Schedule page
    can clear one left by a job made in a Slack thread.
    """
    if bool(channel_type) != bool(target_id):
        raise ValueError("channel_type and target_id are set together")
    if channel_type and channel:
        raise ValueError(
            "a job delivers to one destination: a Slack channel, or "
            "channel_type and target_id, not both"
        )


def _validate_cron_string_fields(
    values: dict[str, object],
    *,
    required: frozenset[str] = frozenset(),
) -> None:
    """Type+length gate for every caller-supplied string field, plus ``name``'s shape.

    Iterates _CRON_STRING_FIELD_CAPS. For each field:
    - If in *required*: always validates (rejects non-str or over-cap).
    - Otherwise: ``None`` and ``""`` mean "not set" and are skipped; any
      other value — including falsy non-strings like ``[]`` or ``0``, which
      a bare truthiness test would silently admit — must be a string within
      the cap.

    ``name`` is then held to one more rule it needs and no other field has:
    it must be a single line (:data:`_NAME_LINE_BREAK_RE`), because that is
    the field the gateway's log lines interpolate.
    """
    for field_name, cap in _CRON_STRING_FIELD_CAPS:
        val = values.get(field_name)
        if field_name in required:
            if not isinstance(val, str):
                raise ValueError(f"{field_name} must be a string")
            if len(val) > cap:
                raise ValueError(f"{field_name} exceeds max length {cap}")
        else:
            if val is None or val == "":
                continue
            if not isinstance(val, str):
                raise ValueError(f"{field_name} must be a string")
            if len(val) > cap:
                raise ValueError(f"{field_name} exceeds max length {cap}")
    # Beside the loop rather than in it: only ``name`` carries a shape rule, and
    # reading it out of the same dict keeps the table a table of caps. Absent
    # from ``values`` (an update that does not touch the name) means nothing to
    # check, and a name the caps already rejected never gets here.
    name = values.get("name")
    if isinstance(name, str) and _NAME_LINE_BREAK_RE.search(name):
        raise ValueError(
            "name must be on one line: it carries a line break or control "
            "character, which would split the gateway log line that names the "
            "job; remove it"
        )


def _check_timeout_secs_range(timeout_secs: int) -> None:
    if not 1 <= timeout_secs <= 86400:
        raise ValueError(f"timeout_secs must be within 1..86400, got {timeout_secs}")


def _check_timeout_range(timeout: int) -> None:
    if not 0 <= timeout <= 86400:
        raise ValueError(f"timeout must be within 0..86400, got {timeout}")


def whole_seconds(field_name: str, value: Any) -> int:
    """``int(value)``, or ``ValueError`` naming *field_name* when it cannot be read.

    OverflowError too: ``int(float("inf"))`` raises it, and it is not a
    ``ValueError``, so an infinite timeout would otherwise escape the documented
    refusal as a different exception type.
    """
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError) as e:
        raise ValueError(f"Invalid {field_name}: {value!r}") from e


def validate_create_timeouts(
    timeout: int, timeout_secs: int, *, command: str = "", script: str = ""
) -> None:
    """Refuse a create-time ``timeout``/``timeout_secs`` pair :func:`build_job` would refuse.

    The one owner of the create-time rule: :func:`build_job` calls it, and so
    does app-manifest validation, so an ``app.json`` cron is held to exactly the
    check its job will meet at registration. ``0`` means the default for both.
    ``timeout`` must be within 0..86400 and ``timeout_secs`` within 1..86400
    (the same ranges :func:`apply_job_update` applies). On a command or script
    job ``timeout_secs`` must also cover the subprocess timeout (``timeout``,
    else 30s for a script and 300s for a command) plus the cleanup allowance;
    an omitted ``timeout_secs`` is held to that as the default budget the job
    will run under, as :func:`apply_job_update` holds a stored one.
    Raises ``ValueError``.
    """
    if timeout:
        _check_timeout_range(whole_seconds("timeout", timeout))
    if timeout_secs:
        _check_timeout_secs_range(whole_seconds("timeout_secs", timeout_secs))
    if command or script:
        # ``0`` is the default budget, which a run is held to all the same.
        from kiro_crew import cron as seams  # the facade holds the patched names

        check_wake_budget_covers(
            int(timeout_secs) if timeout_secs else seams._JOB_TIMEOUT_SECS,
            int(timeout) if timeout else 0,
            script=bool(script),
        )


def check_wake_budget_covers(timeout_secs: int, timeout: int, *, script: bool) -> None:
    """Refuse a command/script job whose wake budget cannot cover its subprocess.

    *timeout_secs* is the budget the job runs under and *timeout* its subprocess
    bound (``0`` is the per-kind default: 30s for a script, 300s for a command).
    The one spelling of the rule for create, update and the CLI. Raises
    ``ValueError``.
    """
    need = (timeout or (30 if script else 300)) + _SUBPROC_CLEANUP_ALLOWANCE_SECS
    if timeout_secs < need:
        raise ValueError(
            "timeout_secs (wake budget) must cover the command/script "
            f"subprocess timeout plus cleanup: need >= {need}, got {timeout_secs}. "
            "A shorter wake budget cancels only the executor future — "
            "the subprocess keeps running while the next wake launches "
            "a duplicate."
        )


#: Refusals for a hook job (``CronJob.hook``), shared by every create and update path.
HOOK_JOB_APP_ONLY = (
    "A job that calls an app's on_schedule hook is made by that app, for itself: "
    "through ctx.cron or a crons entry in its app.json."
)
HOOK_JOB_UNKNOWN_HOOK = f'hook must be "{APP_SCHEDULE_HOOK}"'
#: The fields a hook job cannot carry: it runs its app's hook, not an agent, a
#: command or a script, so these would read as settings that do nothing.
HOOK_JOB_REFUSED_FIELDS = (
    "message",
    "agent",
    "agent_sequence",
    "command",
    "script",
    "env",
    "persistent_session",
    "approval_mode",
    "timeout",
)


def hook_job_field_refusal(field_name: str) -> str:
    """The refusal for *field_name* set on a hook job."""
    return f"a hook job cannot set {field_name!r}: it runs its app's {APP_SCHEDULE_HOOK} hook"


def check_hook_timeout_secs(timeout_secs: int) -> int:
    """A hook job's ``timeout_secs`` (``0`` is the default, 60); ``ValueError`` outside 1..600."""
    value = whole_seconds("timeout_secs", timeout_secs) if timeout_secs else 0
    if not value:
        return HOOK_JOB_DEFAULT_TIMEOUT_SECS
    if not 1 <= value <= HOOK_JOB_MAX_TIMEOUT_SECS:
        raise ValueError(
            f"timeout_secs of a hook job must be within 1..{HOOK_JOB_MAX_TIMEOUT_SECS}, "
            f"got {value}"
        )
    return value


def check_hook_job(
    hook: str,
    *,
    created_by: str,
    set_fields: dict[str, Any],
    timeout_secs: int,
) -> int:
    """Refuse a hook job a create path may not make; its ``timeout_secs`` when it may.

    *set_fields* maps each of :data:`HOOK_JOB_REFUSED_FIELDS` to whether the create set
    it. Only an app makes a hook job, for itself (``created_by`` is ``app:<name>``,
    stamped by the host), and only ``on_schedule``. Raises ``ValueError``.
    """
    if not str(created_by or "").startswith("app:") or created_by == "app:":
        raise ValueError(HOOK_JOB_APP_ONLY)
    if hook != APP_SCHEDULE_HOOK:
        raise ValueError(HOOK_JOB_UNKNOWN_HOOK)
    for field_name in HOOK_JOB_REFUSED_FIELDS:
        if set_fields.get(field_name):
            raise ValueError(hook_job_field_refusal(field_name))
    return check_hook_timeout_secs(timeout_secs)


def _stored_timezone(timezone: str) -> str:
    """The spelling a validated *timezone* is stored in: ``local`` in one case, else as given."""
    return LOCAL_TIMEZONE if timezone and is_local_timezone(timezone) else timezone


def build_job(
    name: str,
    message: str,
    every_secs: int | None = None,
    at_ts: float | None = None,
    cron_expr: str | None = None,
    channel: str | None = None,
    thread_ts: str | None = None,
    delete_after_run: bool = False,
    created_by: str = "",
    approval_mode: str = "",
    enabled: bool = True,
    agent_id: str = "",
    member_id: str = "",
    model: str = "",
    silent: bool = False,
    header: str | None = None,
    timezone: str = "",
    skip_dates: list[str] | None = None,
    strict_schedule: bool = False,
    wait_for_host_sign_in: bool = True,
    hide_in_chat: bool = False,
    new_chat_per_run: bool = False,
    notify_only: bool = False,
    on_tab_close: str = "resume",
    folder_id: str = "",
    chat_folder_id: str = "",
    target_session_key: str = "",
    project_path: str = "",
    command: str = "",
    script: str = "",
    agent_sequence: list[str] | None = None,
    env: dict[str, str] | None = None,
    persistent_session: bool = True,
    session_key: str = "",
    minimal_context: bool = False,
    timeout: int = 0,
    timeout_secs: int = 0,
    app_manifest_digest: str = "",
    auto_pause_after_failures: int | None = None,
    alert_after_failures: int | None = None,
    hook: str = "",
    job_id: str = "",
    run_generation: int = 0,
) -> CronJob:
    """Validate inputs and construct the :class:`CronJob` (no I/O, no lock).

    *job_id* reuses an id the caller held before (an app job a disable removed);
    anything but eight lowercase hex digits gets a new id. *run_generation* starts
    such a job above every run of the job it replaces, so a run of the removed job
    that merges late is fenced off the new one (``run_merge._merge_job_result``).
    The store gives a new id when another job holds this one
    (``job_writes._persist_add_if_absent_locked``).

    Shared by :meth:`add_job` and :meth:`add_job_async` so both perform
    identical validation on the event loop before any disk work. Raises
    ``ValueError`` on an invalid schedule or approval mode.

    ``timeout_secs`` is the per-wake execution budget (the
    ``_wait_awake`` deadline in ``_execute_with_timeout``); ``0`` means
    the ``_JOB_TIMEOUT_SECS`` default. Distinct from ``timeout``, which
    bounds only script/command subprocesses.

    ``auto_pause_after_failures`` is how many consecutive failed runs pause the
    job; ``None`` means the ``_AUTO_PAUSE_THRESHOLD`` default and ``0`` means the
    job never auto-pauses. ``alert_after_failures`` is how many consecutive
    failed runs it takes before the failure message is delivered; ``None`` means
    the ``_ALERT_AFTER_DEFAULT`` of 1.

    Every optional field is set here so the job is persisted fully-formed
    in one locked transaction; a later unlocked ``_save`` could clobber a
    concurrent create's job.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    approval_mode = job_modes.normalize(approval_mode)
    refuse_policy_denied_auto(approval_mode)
    # Writer mirror of _job_from_record's representable-number type-shape
    # check: the reader may skip a record with a non-representable
    # schedule numeric (NaN/Infinity/bignum) precisely BECAUSE no write
    # path can persist one -- this chokepoint covers every create surface
    # (CLI, MCP cron_add, dashboard POST, apps SDK, and both
    # onboarding-import branches, which route here via add_job /
    # add_job_if_absent), so reader and writer stay exactly aligned and
    # the reader-side skip provably drops no writer-produced record.
    for _numeric_label, _numeric_arg in (("every_secs", every_secs), ("at_ts", at_ts)):
        if _numeric_arg is not None and not _is_representable_number(_numeric_arg):
            raise ValueError(f"{_numeric_label} must be a representable finite number")
    # Table-driven type+length gate for every persisted string field.
    # Runs at the persistence owner so EVERY create path (MCP, apps SDK,
    # dashboard, CLI) shares one check. name and message are required
    # (validated even when empty); all other fields use the falsy-skip
    # pattern (None/"" = "not set").
    _validate_cron_string_fields(
        {
            "name": name,
            "message": message,
            "channel": channel,
            "thread_ts": thread_ts,
            "agent_id": agent_id,
            "member_id": member_id,
            "created_by": created_by,
            "folder_id": folder_id,
            "chat_folder_id": chat_folder_id,
            "target_session_key": target_session_key,
            "project_path": project_path,
            "header": header,
            "session_key": session_key,
            "model": model,
            "command": command,
            "script": script,
            "hook": hook,
            "timezone": timezone,
            "app_manifest_digest": app_manifest_digest,
        },
        required=frozenset({"name", "message"}),
    )
    # A tab to file: the job's one tab, or each run's own (new_chat_per_run).
    if chat_folder_id and not persistent_session and not new_chat_per_run:
        raise ValueError(_CHAT_FOLDER_NEEDS_PERSISTENT)
    if new_chat_per_run and persistent_session:
        raise ValueError(_NEW_CHAT_PER_RUN_NEEDS_STATELESS)
    on_tab_close = validate_on_tab_close(on_tab_close)
    if new_chat_per_run and (command or script or agent_sequence_dispatches(agent_sequence or [])):
        raise ValueError(_NEW_CHAT_PER_RUN_AGENT_ONLY)
    if project_path and (command or script):
        raise ValueError(_PROJECT_PATH_AGENT_ONLY)
    if notify_only and (command or script or agent_sequence_dispatches(agent_sequence or [])):
        raise ValueError(_NOTIFY_ONLY_MESSAGE_ONLY)
    if notify_only and silent:
        raise ValueError(_NOTIFY_ONLY_NOT_SILENT)
    if hook:
        # The rest of the create checks still run: a hook job has a schedule, a
        # name, a zone and failure limits like any other.
        timeout_secs = check_hook_job(
            hook,
            created_by=created_by,
            set_fields={
                "message": message,
                "agent": agent_id or member_id,
                "agent_sequence": agent_sequence,
                "command": command,
                "script": script,
                "env": env,
                "persistent_session": not persistent_session,
                "approval_mode": approval_mode,
                "timeout": timeout,
            },
            timeout_secs=timeout_secs,
        )
        if notify_only or new_chat_per_run or project_path or delete_after_run or at_ts:
            raise ValueError("a hook job runs on a repeating schedule (every or cron_expr)")
    project_path = resolve_project_path(project_path)
    validate_create_timeouts(timeout, timeout_secs, command=command, script=script)
    _auto_pause = (
        _AUTO_PAUSE_THRESHOLD
        if auto_pause_after_failures is None
        else validate_auto_pause_after_failures(auto_pause_after_failures)
    )
    _alert_after = (
        _ALERT_AFTER_DEFAULT
        if alert_after_failures is None
        else validate_alert_after_failures(alert_after_failures)
    )
    if timezone and not is_valid_timezone(timezone):
        raise ValueError(f"Invalid timezone: {timezone!r}")
    timezone = _stored_timezone(timezone)
    skip_dates = skip_dates or []
    for _d in skip_dates:
        if not is_valid_skip_date(_d):
            raise ValueError(f"Invalid skip_date: {_d!r} (expected YYYY-MM-DD)")
    if not (isinstance(job_id, str) and _KEPT_JOB_ID_RE.fullmatch(job_id)):
        job_id = uuid.uuid4().hex[:8]
    if cron_expr:
        if not validate_cron_expr(cron_expr):
            raise ValueError(f"Invalid cron expression: {cron_expr}")
        schedule = CronSchedule(kind="cron", cron_expr=pin_random_cron_fields(cron_expr, job_id))
    elif every_secs:
        schedule = CronSchedule(kind="every", every_secs=max(every_secs, _MIN_INTERVAL_SECS))
    elif at_ts:
        schedule = CronSchedule(kind="at", at_ts=at_ts)
    else:
        raise ValueError("Must provide every_secs, at_ts, or cron_expr")
    if new_chat_per_run and runs_more_than_once_a_day(schedule):
        raise ValueError(_NEW_CHAT_PER_RUN_TOO_OFTEN)

    return CronJob(
        id=job_id,
        name=name,
        message=message,
        schedule=schedule,
        channel=channel,
        thread_ts=thread_ts,
        enabled=enabled,
        user_paused=not enabled,
        user_pause_requested=not enabled,
        created_ts=time.time(),
        delete_after_run=delete_after_run,
        created_by=created_by,
        approval_mode=approval_mode,
        agent_id=agent_id,
        member_id=member_id,
        model=str(model or "").strip(),
        silent=silent,
        header=header,
        timezone=timezone,
        skip_dates=skip_dates,
        strict_schedule=strict_schedule,
        wait_for_host_sign_in=wait_for_host_sign_in is not False,
        hide_in_chat=hide_in_chat,
        new_chat_per_run=bool(new_chat_per_run),
        notify_only=bool(notify_only),
        on_tab_close=on_tab_close,
        folder_id=folder_id,
        chat_folder_id=chat_folder_id,
        target_session_key=target_session_key,
        project_path=project_path,
        command=command,
        script=script,
        agent_sequence=list(agent_sequence) if agent_sequence else [],
        env=dict(env) if env else {},
        persistent_session=persistent_session,
        session_key=session_key,
        minimal_context=minimal_context,
        timeout=timeout,
        timeout_secs=int(timeout_secs) if timeout_secs else seams._JOB_TIMEOUT_SECS,
        app_manifest_digest=app_manifest_digest or "",
        auto_pause_after_failures=_auto_pause,
        alert_after_failures=_alert_after,
        hook=hook,
        run_generation=run_generation if type(run_generation) is int and run_generation > 0 else 0,
    )


#: What an update may change of a routine: what it is called, where it is listed, a note, and
#: the owner's own switch, whether it asks (:data:`_ROUTINE_MODES`).
_ROUTINE_KEEPS = ("name", "folder_id", "last_error", "approval_mode")
#: What the owner's own edit on the Schedule page may change besides, and leave it their routine:
#: what it does and when. The rest would change who acts, where it runs or what asks.
_ROUTINE_OWNERS = (
    "message",
    "schedule",
    "delete_after_run",
    "timezone",
    "skip_dates",
    "timeout_secs",
    "strict_schedule",
    "wait_for_host_sign_in",
    "auto_pause_after_failures",
    "alert_after_failures",
)
#: Its chat is on Normal or, for the run, on the routine's Trust.
_ROUTINE_MODES = (job_modes.NORMAL, job_modes.TRUST)
_ROUTINE_MODE_REFUSED = "A routine that works in apps can be on Normal or on Trust."


def _asked_for(job: CronJob) -> dict[str, Any]:
    """What the person asked the panel for, as *job* is stored: all but :data:`_ROUTINE_KEEPS`."""
    return {key: value for key, value in job_record(job).items() if key not in _ROUTINE_KEEPS}


def _still_theirs(job: CronJob, asked_for: dict[str, Any], *, by_owner: bool) -> bool:
    """Whether the routine *job*, which was *asked_for*, is what the person asked for after an
    update: nothing of it changed, or the owner's own hand changed what is theirs to change."""
    now = _asked_for(job)
    changed = {key for key in now.keys() | asked_for.keys() if now.get(key) != asked_for.get(key)}
    return not changed or (by_owner and changed.issubset(_ROUTINE_OWNERS))


def edited_since(run: CronJob, listed: CronJob) -> bool:
    """Whether the routine that *run* fired is another one by now, as *listed*: somebody changed
    what the owner can change of it, or it is none any more."""
    owners = {*_ROUTINE_OWNERS, *_ROUTINE_KEEPS} - {"last_error"}  # which the run writes too
    return not listed.works_in_apps or any(getattr(run, n) != getattr(listed, n) for n in owners)


def take_owner_edits(job: CronJob, listed: CronJob | None) -> bool:
    """A routine's run *job* that has not begun does what the owner's edits since, in *listed*,
    say: the words, the mode and what the run is held to. Its time is its own. Whether there were any.
    """
    if listed is None or not listed.works_in_apps:
        return False
    held_to = "timeout_secs", "wait_for_host_sign_in", "alert_after_failures"
    edits = {name: getattr(listed, name) for name in ("name", "message", "approval_mode", *held_to)}
    changed = any(getattr(job, name) != value for name, value in edits.items())
    for name, value in edits.items():
        setattr(job, name, value)
    return changed


def apply_job_update(
    job: CronJob,
    kwargs: dict[str, Any],
    chat_folder_out: dict[str, str] | None,
    resolved_project_path: str | None = None,
    *,
    by_owner: bool = False,
) -> None:
    """Validate the update ``kwargs`` against ``job``, then apply it. A loop job's interval
    minimum is the quiet time it is armed with; every other job's is 60 s.

    Every check runs before the first assignment, so a rejected update raises
    ``ValueError`` with ``job`` untouched. ``chat_folder_out`` is the caller's
    transition sink (see :meth:`CronService._update_job_locked`): filled with the
    prior ``chat_folder_id`` only when this update actually changes it.
    ``resolved_project_path`` is ``resolve_project_path(kwargs["project_path"])``
    as the caller ran it before taking the store lock, so the filesystem probe
    stays outside that lock; ``None`` resolves it here. *by_owner*: the owner made the
    change with their own hand, on the Schedule page.
    """
    # An app's job is named by its app (``app.json``), and the chats it opens record
    # that name (``identity.app_cron_creator``), so a rename would cut it off from them.
    new_name = kwargs.get("name")
    if new_name and new_name != job.name and str(job.created_by or "").startswith("app:"):
        raise ValueError(_APP_JOB_RENAME_REFUSED)
    # Validate approval_mode if provided
    if "approval_mode" in kwargs:
        kwargs["approval_mode"] = job_modes.normalize(kwargs["approval_mode"])
        if job.works_in_apps and kwargs["approval_mode"] not in _ROUTINE_MODES:
            raise ValueError(_ROUTINE_MODE_REFUSED)
        if job.approval_mode != kwargs["approval_mode"]:
            # Refuse only a NEW grant: an edit that resends the stored value must
            # still save; the fire path already runs it as asking.
            refuse_policy_denied_auto(kwargs["approval_mode"])
    # Validate before any mutations
    # Table-driven type+length gate for every updatable string
    # field. Falsy values are intentional no-ops (the assignment
    # section below skips them too).
    _validate_cron_string_fields(
        {f: kwargs[f] for f, _ in _CRON_STRING_FIELD_CAPS if f in kwargs},
    )
    # The flags this update leaves, read through the same coercion the
    # assignment below applies, so every guard judges the stored values.
    # Re-persisting a job turns its new chat per run off below.
    _persistent = bool(kwargs.get("persistent_session", job.persistent_session))
    _per_run = (
        bool(kwargs["new_chat_per_run"])
        if "new_chat_per_run" in kwargs
        else job.new_chat_per_run and not _persistent
    )
    # Cross-field: a job has a tab to file when it keeps one session or
    # starts each run in a new chat, so a request that itself names a
    # folder for a job this update leaves plain stateless is refused.
    # Leaving a filed job plain stateless without naming the folder is
    # NOT refused: CLI ``cron update`` exposes ``persistent_session``
    # without ``chat_folder_id``, so a refusal there would be a dead
    # end; the assignment below clears the folder instead and reports
    # it through the transition sink.
    if (kwargs.get("chat_folder_id") or "") and not (_persistent or _per_run):
        raise ValueError(_CHAT_FOLDER_NEEDS_PERSISTENT)
    # A per-run tab needs a per-run session. Refused only when this request
    # names the switch on; re-persisting a per-run job turns it off below.
    if bool(kwargs.get("new_chat_per_run")) and _persistent:
        raise ValueError(_NEW_CHAT_PER_RUN_NEEDS_STATELESS)
    if bool(kwargs.get("new_chat_per_run")) and (
        job.command or job.script or agent_sequence_dispatches(job.agent_sequence)
    ):
        raise ValueError(_NEW_CHAT_PER_RUN_AGENT_ONLY)
    if bool(kwargs.get("silent")) and job.notify_only is True:
        raise ValueError(_NOTIFY_ONLY_NOT_SILENT)
    if "on_tab_close" in kwargs:
        validate_on_tab_close(kwargs["on_tab_close"])
    if (
        "cron_expr" in kwargs
        and kwargs["cron_expr"]
        and "every_secs" in kwargs
        and kwargs["every_secs"]
    ):
        raise ValueError("Cannot specify both cron_expr and every_secs")
    if "cron_expr" in kwargs and kwargs["cron_expr"]:
        if not validate_cron_expr(kwargs["cron_expr"]):
            raise ValueError(f"Invalid cron expression: {kwargs['cron_expr']}")
    if "every_secs" in kwargs and kwargs["every_secs"]:
        try:
            # OverflowError: int(float("inf")) -- not a ValueError,
            # so it must be caught here or it escapes the update.
            val = int(kwargs["every_secs"])
        except (ValueError, TypeError, OverflowError) as e:
            raise ValueError(f"Invalid interval: {kwargs['every_secs']}") from e
        if not _is_representable_number(val):
            # int() accepts a bignum that no consumer can hold
            # (int-float arithmetic raises OverflowError on the
            # timer-arming path) -- same writer mirror as
            # _build_job, one predicate.
            raise ValueError(f"Invalid interval: {kwargs['every_secs']}")
        floor = _MIN_INTERVAL_SECS
        if str(job.target_session_key or "").startswith(LOOP_TARGET_PREFIX):
            from kiro_crew.scheduling.idle import SOONEST_SECS

            floor = SOONEST_SECS
        if val < floor:
            raise ValueError(f"Interval must be >= {floor}s, got {val}")
    # The once-a-day floor, judged on the schedule and switch this update
    # leaves; only a request that names either one is checked.
    _schedule = job.schedule
    if kwargs.get("cron_expr"):
        _schedule = CronSchedule(
            kind="cron", cron_expr=pin_random_cron_fields(kwargs["cron_expr"], job.id)
        )
    elif kwargs.get("every_secs"):
        _schedule = CronSchedule(kind="every", every_secs=int(kwargs["every_secs"]))
    if (
        _per_run
        and ("new_chat_per_run" in kwargs or _schedule is not job.schedule)
        and runs_more_than_once_a_day(_schedule)
    ):
        raise ValueError(_NEW_CHAT_PER_RUN_TOO_OFTEN)
    # Calendar-validity of timezone / skip_dates, validated at the
    # persistence owner so EVERY caller (MCP cron_add/cron_update,
    # dashboard, CLI) is covered by one check rather than each
    # write path re-implementing it. The schema regex only checks
    # the YYYY-MM-DD shape, not that the date exists -- so
    # a February 30 skip date would otherwise persist silently
    # and the skip would never match at fire time.
    if "timezone" in kwargs and kwargs["timezone"]:
        if not is_valid_timezone(kwargs["timezone"]):
            raise ValueError(f"Invalid timezone: {kwargs['timezone']!r}")
    if "skip_dates" in kwargs and kwargs["skip_dates"]:
        for _d in kwargs["skip_dates"]:
            if not is_valid_skip_date(_d):
                raise ValueError(f"Invalid skip_date: {_d!r} (expected YYYY-MM-DD)")
    # Per-wake budget and subprocess timeout: validated HERE, in
    # the pre-mutation section with every other check, so a
    # rejected update cannot leave earlier field mutations (name,
    # message, ...) stranded on the in-memory job for a later
    # save to persist. Assignments happen below with the rest.
    _tsecs: int | None = None
    if "timeout_secs" in kwargs and kwargs["timeout_secs"] is not None:
        _tsecs = whole_seconds("timeout_secs", kwargs["timeout_secs"])
        _check_timeout_secs_range(_tsecs)
    _auto_pause: int | None = None
    if "auto_pause_after_failures" in kwargs and kwargs["auto_pause_after_failures"] is not None:
        _auto_pause = validate_auto_pause_after_failures(kwargs["auto_pause_after_failures"])
    _alert_after: int | None = None
    if "alert_after_failures" in kwargs and kwargs["alert_after_failures"] is not None:
        _alert_after = validate_alert_after_failures(kwargs["alert_after_failures"])
    if "hook" in kwargs and kwargs["hook"] != job.hook:
        raise ValueError("a job's hook is set when it is made and cannot change")
    if job.hook:
        _check_hook_job_update(kwargs, _tsecs)
    # Script/command subprocess timeout. MCP cron_update passes this
    # field, so a branch has to consume it here — otherwise the
    # update is accepted and silently dropped.
    _tsub: int | None = None
    if "timeout" in kwargs and kwargs["timeout"] is not None:
        _tsub = whole_seconds("timeout", kwargs["timeout"])
        _check_timeout_range(_tsub)
    # Vault secret grant: validated with the other pre-mutation
    # checks so a rejected grant cannot strand earlier field
    # mutations. An empty dict revokes (clears the pin too); a
    # non-empty grant requires a script job and the code
    # pin computed by the grant endpoint. This kwarg is reachable
    # only from operator surfaces — mcp_cron never passes it.
    if "secret_env" in kwargs and kwargs["secret_env"] is not None:
        _se = kwargs["secret_env"]
        if not isinstance(_se, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in _se.items()
        ):
            raise ValueError("secret_env must be a str->str mapping")
        if _se:
            cron_script.validate_secret_env_grant(_se)
            if not job.script:
                raise ValueError(
                    "secret_env grants apply only to SCRIPT jobs. "
                    "An agent job's session would expose the plaintext "
                    "to the model; a command job's pin can cover only "
                    "the command TEXT — a command invoking an "
                    "agent-writable helper file would run changed "
                    "bytes under a still-valid pin."
                )
            if not kwargs.get("secret_env_pin"):
                raise ValueError("a non-empty secret_env requires secret_env_pin")
    # Pending grant REQUEST (agent-reachable via the MCP
    # cron_secret_request tool). Same validation as the active
    # grant — a request the operator could never approve is
    # refused at write time, not at approval time. Writing this
    # field never touches the active pair.
    if "secret_env_pending" in kwargs and kwargs["secret_env_pending"] is not None:
        _sp = kwargs["secret_env_pending"]
        if not isinstance(_sp, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in _sp.items()
        ):
            raise ValueError("secret_env_pending must be a str->str mapping")
        if _sp:
            cron_script.validate_secret_env_grant(_sp)
            if not job.script:
                raise ValueError("secret grants apply only to script jobs")
            if not kwargs.get("secret_env_pending_pin"):
                raise ValueError(
                    "a non-empty secret_env_pending requires " "secret_env_pending_pin"
                )
    # Cross-field: the wake budget must cover the subprocess bound
    # plus cleanup, evaluated on the POST-update effective values —
    # the wake deadline cancels only the executor future, so a
    # shorter budget leaves the subprocess running while later
    # wakes launch duplicates.
    if (job.command or job.script) and (_tsecs is not None or _tsub is not None):
        check_wake_budget_covers(
            _tsecs if _tsecs is not None else job.timeout_secs,
            int(_tsub if _tsub is not None else job.timeout or 0),
            script=bool(job.script),
        )
    # Resolved before the first assignment so a refused directory leaves the
    # job untouched. ``""`` clears it (back to today's cwd).
    _project_path: str | None = None
    if "project_path" in kwargs:
        _project_path = resolved_project_path
        if _project_path is None:
            _project_path = resolve_project_path(kwargs["project_path"] or "")
        if _project_path and (job.command or job.script):
            raise ValueError(_PROJECT_PATH_AGENT_ONLY)
    # Judged on the destination this update leaves, and only when it names one.
    if {"channel", "channel_type", "target_id"} & kwargs.keys():
        check_delivery_pin(
            kwargs.get("channel", job.channel),
            kwargs.get("channel_type", job.channel_type),
            kwargs.get("target_id", job.target_id),
        )
    # Resolved here, before the first assignment, because a member schedule
    # re-resolves its member's template and that can refuse: the job must be
    # left untouched when it does.
    recaptured = None
    if "agent_id" in kwargs:
        from kiro_crew.cron_service.identity import recapture_cron_template

        recaptured = recapture_cron_template(job, kwargs["agent_id"] or "")
    asked_for = _asked_for(job)
    if "name" in kwargs and kwargs["name"]:
        job.name = kwargs["name"]
    if "message" in kwargs and kwargs["message"]:
        job.message = kwargs["message"]
    if "agent_id" in kwargs:
        job.agent_id = kwargs["agent_id"] or ""
        if recaptured is not None:
            job.execution_context = recaptured
    destination = job.destination
    if "channel" in kwargs:
        channel = kwargs["channel"] or None
        if "thread_ts" not in kwargs and job.channel != channel:
            job.thread_ts = None
        job.channel = channel
    if "thread_ts" in kwargs:
        # With ``channel``, decides where a run's output lands. Falsy clears,
        # as for ``channel`` and mcp_cron's blank-to-None. A granted script
        # job re-threaded here fails its next run closed on purpose:
        # thread_ts is in the grant's delivery fingerprint
        # (cron_script.delivery_fingerprint) until the operator re-approves.
        job.thread_ts = kwargs["thread_ts"] or None
    if "channel_type" in kwargs:
        job.channel_type = kwargs["channel_type"] or ""
    if "target_id" in kwargs:
        # In the grant's delivery fingerprint too, like ``thread_ts``.
        job.target_id = kwargs["target_id"] or ""
    if job.destination != destination:
        # The last result and the last failure were posted somewhere else, so the new place
        # gets the next one even when it says the same.
        job.last_posted_hash, job.consecutive_dupes, job.last_posted_at = "", 0, 0.0
        job.last_failure_hash, job.last_failure_at = "", 0.0
    if "approval_mode" in kwargs:
        # Judged on the row under the store lock, so no earlier read can be stale.
        dropped = job.approval_mode if kwargs.get("approval_reset") else ""
        job.approval_mode = kwargs["approval_mode"] or ""
        from kiro_crew.cron_service.auto_vouch import (
            LEGACY_STRIPPED_NOTE,
            STRIPPED_NOTE,
            with_edited_note,
            without_edited_note,
        )

        # The owner turned a grant back on: the "auto was turned off" note is answered.
        if job_modes.is_grant(job.approval_mode) and job.last_error in (
            STRIPPED_NOTE,
            LEGACY_STRIPPED_NOTE,
        ):
            job.last_error = None
        if job_modes.is_grant(job.approval_mode):
            job.last_error = without_edited_note(job.last_error)
        elif job_modes.is_grant(dropped):
            job.last_error = with_edited_note(job_modes.normalize(dropped), job.last_error)
    if "silent" in kwargs:
        job.silent = bool(kwargs["silent"])
    if "header" in kwargs:
        # Not coerced: ``""`` (no caption) and ``None`` (the default) differ.
        job.header = kwargs["header"]
    if "skip_dates" in kwargs:
        job.skip_dates = kwargs["skip_dates"] or []
    if "timezone" in kwargs:
        job.timezone = _stored_timezone(kwargs["timezone"] or "")
        # Chosen with today's meaning of an empty zone, so no upgrade holds it on UTC.
        release_legacy_zone(job)
    if "strict_schedule" in kwargs:
        job.strict_schedule = bool(kwargs["strict_schedule"])
    if "wait_for_host_sign_in" in kwargs:
        job.wait_for_host_sign_in = kwargs["wait_for_host_sign_in"] is not False
    _was_persistent = job.persistent_session
    if "persistent_session" in kwargs:
        job.persistent_session = bool(kwargs["persistent_session"])
    if "minimal_context" in kwargs:
        job.minimal_context = bool(kwargs["minimal_context"])
    if "hide_in_chat" in kwargs:
        job.hide_in_chat = bool(kwargs["hide_in_chat"])
    if "new_chat_per_run" in kwargs:
        job.new_chat_per_run = bool(kwargs["new_chat_per_run"])
    elif job.persistent_session:
        # One shared session again: every run lands in the job's one tab.
        job.new_chat_per_run = False
    if "on_tab_close" in kwargs:
        job.on_tab_close = kwargs["on_tab_close"]
    if "folder_id" in kwargs:
        job.folder_id = kwargs["folder_id"] or ""
    if "chat_folder_id" in kwargs:
        # Reported only on a REAL change: the caller moves a chat tab on
        # the strength of this, and the dashboard form submits the field
        # on every save, so "unchanged" must not read as "cleared".
        #
        # An empty prior value IS reported: filing a job that was unfiled
        # is the transition that puts an existing tab into its folder,
        # and the save is the one moment where that placement is asked
        # for explicitly (the mint files only a tab that did not exist).
        _chat_folder_next = kwargs["chat_folder_id"] or ""
        if chat_folder_out is not None and job.chat_folder_id != _chat_folder_next:
            chat_folder_out["chat_folder_was"] = job.chat_folder_id
        job.chat_folder_id = _chat_folder_next
    elif job.chat_folder_id and (
        ("persistent_session" in kwargs and _was_persistent and not job.persistent_session)
        or (
            ("persistent_session" in kwargs or "new_chat_per_run" in kwargs)
            and not job.persistent_session
            and not job.new_chat_per_run
        )
    ):
        # Un-persisting takes the job-wide tab away, and turning a new chat
        # per run off leaves a stateless job no tab at all, so the folder
        # goes with it: cleared here and reported exactly as an explicit
        # clear is, so the caller moves the tab the same way. Un-persisting
        # clears it even when the same update turns a new chat per run on;
        # only a request that also names the folder keeps one.
        if chat_folder_out is not None:
            chat_folder_out["chat_folder_was"] = job.chat_folder_id
        job.chat_folder_id = ""
    if "model" in kwargs:
        job.model = str(kwargs["model"] or "").strip()
    if _project_path is not None:
        job.project_path = _project_path
    if "app_manifest_digest" in kwargs:
        # The app bridge's own record of the manifest entry it applied. No
        # operator surface (dashboard, MCP, CLI) forwards this key, so the
        # only caller is the bridge re-applying a changed ``app.json`` entry.
        job.app_manifest_digest = str(kwargs["app_manifest_digest"] or "")
    if "secret_env" in kwargs and kwargs["secret_env"] is not None:
        job.secret_env = dict(kwargs["secret_env"])
        # Pin travels with the grant; a revoke (empty map) clears it.
        job.secret_env_pin = str(kwargs.get("secret_env_pin") or "") if job.secret_env else ""
    if "secret_env_pending" in kwargs and kwargs["secret_env_pending"] is not None:
        job.secret_env_pending = dict(kwargs["secret_env_pending"])
        if job.secret_env_pending:
            job.secret_env_pending_pin = str(kwargs.get("secret_env_pending_pin") or "")
            job.secret_env_pending_ts = float(kwargs.get("secret_env_pending_ts") or 0.0)
        else:
            # Withdraw/deny clears the whole request record.
            job.secret_env_pending_pin = ""
            job.secret_env_pending_ts = 0.0
    if "secret_env_resurfaced_pin" in kwargs and kwargs["secret_env_resurfaced_pin"] is not None:
        job.secret_env_resurfaced_pin = str(kwargs["secret_env_resurfaced_pin"])
    if "deny_rule_allows" in kwargs and kwargs["deny_rule_allows"] is not None:
        # Only the owner's allow route writes these; the pin is minted there.
        job.deny_rule_allows = [str(r) for r in kwargs["deny_rule_allows"]]
        job.deny_rule_allows_pin = str(kwargs.get("deny_rule_allows_pin") or "")
    # Per-wake budget (the _wait_awake deadline in
    # _execute_with_timeout). Distinct from ``timeout``, which
    # bounds only script/command subprocesses. This is the only
    # writer that changes the field after creation: with no branch
    # here an existing job is stuck on its creation-time value, and
    # raising its budget means editing the store under _file_lock
    # by hand.
    if _tsecs is not None:
        job.timeout_secs = _tsecs
    if _tsub is not None:
        job.timeout = _tsub
    if _auto_pause is not None:
        # A new limit governs the NEXT failure; it does not lift a pause the
        # job is already in -- resuming stays the user's explicit action.
        job.auto_pause_after_failures = _auto_pause
    if _alert_after is not None:
        job.alert_after_failures = _alert_after

    # Schedule changes (already validated above). A recurring schedule is not
    # deleted after its first run, so a one-shot made recurring clears
    # ``delete_after_run``.
    if "cron_expr" in kwargs and kwargs["cron_expr"]:
        job.schedule = CronSchedule(
            kind="cron", cron_expr=pin_random_cron_fields(kwargs["cron_expr"], job.id)
        )
        job.delete_after_run = False
    elif "every_secs" in kwargs and kwargs["every_secs"]:
        job.schedule = CronSchedule(kind="every", every_secs=int(kwargs["every_secs"]))
        job.delete_after_run = False
    if job.works_in_apps and not _still_theirs(job, asked_for, by_owner=by_owner):
        from kiro_crew.cron_service.auto_vouch import without_edited_note

        job.end_routine()
        job.last_error = without_edited_note(job.last_error)  # said by ``routine_ended``


#: Update keywords a hook job refuses when they carry a value, by the field they set.
_HOOK_UPDATE_REFUSED = {
    "message": "message",
    "agent_id": "agent",
    "approval_mode": "approval_mode",
    "timeout": "timeout",
    "project_path": "project_path",
    "new_chat_per_run": "new_chat_per_run",
    # No update applies these to any job; a hook job says so instead of ignoring them.
    "env": "env",
    "command": "command",
    "script": "script",
    "agent_sequence": "agent_sequence",
}


def _check_hook_job_update(kwargs: dict[str, Any], tsecs: int | None) -> None:
    """Refuse an update that would give hook *job* a field it cannot carry, or a
    ``timeout_secs`` outside 1..600. Times, ``every``, the zone and the rest stay
    editable. Runs before the first assignment, like every check in the update."""
    for key, field_name in _HOOK_UPDATE_REFUSED.items():
        if kwargs.get(key):
            raise ValueError(hook_job_field_refusal(field_name))
    if kwargs.get("persistent_session") is False:
        raise ValueError(hook_job_field_refusal("persistent_session"))
    if tsecs is not None:
        check_hook_timeout_secs(tsecs)


def refuse_policy_denied_auto(approval_mode: str) -> None:
    """Refuse a job's grant when the ``permission_mode`` policy denies its session mode.

    ``auto`` approves every tool of the job's own session without asking, which is a
    session Trust; ``trust_reads`` approves its read-only calls, a session Reads
    (``approval_modes``). The fire path re-checks (:func:`effective_job_approval_mode`),
    so a job saved before the policy landed asks instead of auto-approving.

    The refusal is a governance decision, not input validation, so it is audited
    here, once, for every writer (CLI, apps SDK, dashboard, import). The audit is
    best-effort: the refusal outranks it, as in ``mcp_cron._log_cron_denial``.
    """
    if job_modes.is_grant(approval_mode) and not job_mode_permitted(approval_mode):
        msg = f"approval_mode {approval_mode!r} is disabled by your organization's policy"
        try:
            from kiro_crew import cron as seams  # the facade holds the patched names

            seams.sel.sel().log_api_access(
                caller="cron",
                operation="cron.approval_mode",
                outcome="denied",
                source="cron",
                resources=f"approval_mode={approval_mode}",
                error=msg,
            )
        except Exception:
            import logging

            logging.getLogger(__name__).debug("approval_mode denial audit failed", exc_info=True)
        raise ValueError(msg)


def cron_job_auto_permitted() -> bool:
    """Whether a job's ``approval_mode="auto"`` may auto-approve now. From memory."""
    return job_mode_permitted(job_modes.TRUST)


def job_mode_permitted(approval_mode: str) -> bool:
    """Whether the policy lets a job's stored grant *approval_mode* hold now. From memory."""
    from kiro_crew.approval_mode_policy import session_mode_permitted

    return session_mode_permitted(job_modes.session_mode(approval_mode))


def effective_job_approval_mode(approval_mode: str) -> str:
    """The mode a job fires with: its own, minus a grant the policy now denies,
    or one the host cannot check against its approval record (``auto_vouch``)."""
    from kiro_crew.cron_service.auto_vouch import auto_withheld

    if job_modes.is_grant(approval_mode) and (
        not job_mode_permitted(approval_mode) or auto_withheld()
    ):
        return ""
    return approval_mode


def job_session_approval_policy(approval_mode: str) -> str:
    """The run session's stored policy: ``"auto"`` for the job's Trust, else ``""``.

    A session's ``approval_policy`` knows only ``"auto"`` (its sub-agents inherit
    it), so a Reads job's session keeps ``""``.
    shortcut: a Reads job's spawn_run children ask for every call; carry Reads to
    children once a session's stored policy can name it.
    """
    return "auto" if effective_job_approval_mode(approval_mode) == job_modes.TRUST else ""


def settle_job_session_policy(sessions: Any, key: str, approval_mode: str) -> None:
    """Give the run session *key* the stored policy the job's mode means now.

    ``get_or_create`` writes a policy onto a retained session only when it is
    non-empty, so a persistent job switched off Trust would keep the ``"auto"`` an
    earlier fire stored, and children this run starts would inherit it. This
    clears it for any job not on Trust (``set_approval_policy`` also stamps the
    revocation a starting sub-agent reads); a Trust job's acquire already wrote it.
    """
    # Cleared unconditionally: the getter masks an "auto" the policy denies now,
    # which a compare would miss and a later policy would show again.
    if job_session_approval_policy(approval_mode) != job_modes.TRUST:
        sessions.set_approval_policy(key, job_modes.NORMAL)


def reads_job_holds(job: Any) -> bool:
    """Whether *job*'s Reads still holds for the call being asked about. From memory."""
    return effective_job_approval_mode(getattr(job, "approval_mode", "")) == job_modes.READS


def current_job(cron_svc: Any, job: Any) -> Any:
    """The scheduler's current record of *job*'s id, else None. From memory.

    A run keeps the job object it fired with, and an edit swaps a new object into
    the scheduler's snapshot, so a per-request grant check reads this record: a
    job switched off its mode, or removed, stops approving at its next call.
    """
    try:
        return cron_svc.get_job(job.id) if cron_svc is not None else None
    except Exception:  # noqa: BLE001 - an unreadable record grants nothing
        return None


def auto_job_approver(fallback: Any, holds: Any = None) -> Any:
    """The approver an ``auto`` job's turn runs with: approve while ``auto`` holds.

    The turn's ``AUTO_APPROVE`` policy is fixed when it starts, so a deny that lands
    mid-turn is honoured here, per request: the call goes to *fallback* (the cron's
    interactive approval) instead. *holds* answers whether ``auto`` still holds; by
    default the policy check, and for a Bot's grant also the Bot's live Profile
    (``owner_grant.fire_approval_mode``).
    """
    still = holds if holds is not None else cron_job_auto_permitted

    async def _approve(event: Any) -> bool:
        from kiro_crew.mate_held_rules import current_held
        from kiro_crew.person_ask import answered_by_mode, held_past_trust

        # A call under a Bot limit held for a person always goes to the person; a plan
        # approval and a first AWS use, held for nothing else, are approved as any other
        # call is.
        if still() and not held_past_trust(current_held()):
            answered_by_mode(event, "trust")
            return True
        return bool(await fallback(event))

    return _approve


#: How much of a call's title ``approval_wait_marker`` keeps for the timeout line.
_AWAITING_TITLE_CAP = 200


def cancelled_wait_raises(_request_id: str, _cause: str) -> None:
    """A cron ``on_host_decision``: records nothing, so a cancelled wait raises."""


def approval_wait_marker(job: CronJob, approver: Any) -> Any:
    """*approver*, with *job* naming the call its run waits on while the prompt is open.

    A deadline that ends the run during the wait reads ``job.awaiting_approval``
    (``_execute_with_timeout``), so the run is reported as timed out while that
    call waited for approval, not as a refused call. *approver* must raise a
    cancelled wait rather than answer ``False`` (``_interactive_approval``'s
    ``on_host_decision``); the deadline's cancellation leaves the mark for the handler
    to read. A run can go on with a card open, so more than one can be, and can close one
    itself: the mark is always a call whose card is open, the last asked for.
    """
    from kiro_crew.cron_service.held_fires import before_deadline

    waiting: dict[object, str] = {}

    def _over(ask: object) -> None:
        del waiting[ask]
        job.awaiting_approval = next(reversed(waiting.values()), "")

    async def _approve(event: Any) -> bool:
        from kiro_crew.cron_history import keep_ends
        from kiro_crew.messaging.renderer import display_safe

        title = str(getattr(event, "title", "") or "") or "a tool call"
        ask = object()
        waiting[ask] = keep_ends(display_safe(title), _AWAITING_TITLE_CAP)
        job.awaiting_approval = waiting[ask]
        try:
            approved = bool(await approver(event))
        except asyncio.CancelledError:
            if before_deadline():
                _over(ask)
            raise
        except Exception:
            _over(ask)
            raise
        _over(ask)
        return approved

    return _approve
