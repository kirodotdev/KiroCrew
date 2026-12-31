"""``kirocrew cron``: list, add, update, remove, pause, resume, trigger, history, adopt, preview.

``_cron`` runs ``_cron_dispatch`` and turns an unreadable store into one error line.
``_cron_add`` vets a new job with the checks the ``cron_add`` tool runs and records
its denial or success in the security event log; ``_cron_preview`` dry-runs a script
job. ``_format_schedule`` renders a schedule, with the full date of an ``at`` job.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import logging
import os
import re
import sys
import time as _time
import traceback
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, NoReturn
from zoneinfo import ZoneInfo

from kiro_crew import model_registry
from kiro_crew.config import config_dir
from kiro_crew.cron import (
    _JOB_TIMEOUT_SECS,
    CronSchedule,
    CronService,
    CronStoreBusy,
    CronStoreUnreadable,
    format_schedule,
    get_local_tz,
    is_valid_timezone,
    lookup_cron_folder_id,
    parse_time_string,
    validate_managed_by,
)
from kiro_crew.cron_script import resolve_script_path
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_cron import _vet_cron_capability_governance, _vet_script_file, _vet_shell_command
from kiro_crew.platform import redact_log_via_context
from kiro_crew.port_resolution import resolve_client_port_ex
from kiro_crew.security import redact
from kiro_crew.sel import sel
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.cron import CronJob

from kiro_crew.validation import (
    _AGENT_NAME_RE,
    _MODEL_NAME_RE,
    CHANNEL_ID_RE,
    CHANNEL_MAX_LEN,
    CRON_ADD_SCHEMA,
    MAX_SHORT_STRING,
)

# CHANNEL_ID_RE in plain words, for a refusal a person reads.
_CHANNEL_ID_HINT = (
    "a Slack channel ID starts with C, D, G or W followed by capital letters or "
    "digits, like C0123ABC; in Slack, open the channel's details and copy the "
    "Channel ID at the bottom"
)


def _format_schedule(schedule: object, *, tz_name: str = "") -> str:
    """Human-readable schedule description (CLI shows full date for 'at' jobs).

    The zone reads as its IANA name (``Asia/Seoul``), as the Schedule page names
    it, not as an abbreviation (``KST``).
    """
    from kiro_crew.cron import resolve_timezone_name

    if not isinstance(schedule, CronSchedule):
        return str(schedule)
    if schedule.kind == "at" and schedule.at_ts:
        try:
            if tz_name:
                zone_name = resolve_timezone_name(tz_name) or "UTC"
                dt = datetime.fromtimestamp(schedule.at_ts, ZoneInfo(zone_name))
                return f"at {dt:%Y-%m-%d %H:%M} {zone_name}"
            zone_name, configured_tz = get_local_tz()
            dt = datetime.fromtimestamp(schedule.at_ts, configured_tz)
            return f"at {dt:%Y-%m-%d %H:%M} {zone_name}"
        except Exception:
            # Same degrade-on-render posture as cron.format_schedule: an
            # extreme stored at_ts (beyond year 9999, epoch milliseconds)
            # must not crash `kirocrew cron list` -- fall through to the
            # shared renderer, whose own fallback string covers it.
            pass
    if tz_name:
        return format_schedule(schedule, tz_name=tz_name, name_zone=True)
    return format_schedule(schedule, name_zone=True)


def _cron_list_cell(value: str) -> str:
    """*value* as ONE cell of a ``kirocrew cron list`` row.

    Every field this command prints is written by a surface other than the
    reader: ``name`` and ``message`` come from ``cron add``, the dashboard
    editor and an agent's ``cron_add``; the ownership fields come from a
    session key, an import label or an app manifest. Printed verbatim, a
    newline in any of them ends the row early and the remainder starts an
    unprefixed line -- which reads as another job, or as a second job's
    ownership line. A live escape sequence reaches the terminal as a control
    code rather than as the text that was stored.

    ``safe_terminal_line`` is the policy every other list surface applies
    (``agent list``, ``workspace list``, ``artifact list``): controls are
    stripped or rendered, and a newline becomes the visible ``\\x0a``. The
    one addition here is the tab, which that function deliberately keeps as
    content but which is a column break inside a row, so it is rendered as
    the visible ``\\x09`` for the same reason a newline is.
    """
    return safe_terminal_line(value).replace("\t", "\\x09")


def _cron_list_clip(text: str, limit: int) -> str:
    """``text`` cut to *limit* characters, never through an escaped control.

    A cap applied to the CLEANED text is what keeps it a cap on what is
    actually printed, but the cleaner spends four characters on each
    ``\\xNN`` escape it renders. Cutting blindly can therefore land between
    the ``x`` and the code, printing a bare ``\\x0`` that names no byte at
    all. Backing up to the escape's own backslash costs at most three
    characters and keeps every printed escape whole.
    """
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # A cut can land on, between, or one character into the four-character
    # escape; every truncated tail below is a prefix of ``\\x0a``/``\\x09``.
    marker = cut.rfind("\\")
    if marker != -1 and cut[marker:] in ("\\", "\\x", "\\x0"):
        cut = cut[:marker]
    return cut


#: How much of a failing job's ``last_error`` its ``cron list`` note shows.
_CRON_LIST_ERROR_CHARS = 120


def _cron_list_health_note(job: CronJob, health: str, cell_id: str) -> str:
    """The line under a ❌ row: why the job needs attention, in the doctor's terms.

    ``last_error`` is free text a run recorded, so it goes through the same
    cell cleaning and escape-aware clip as every other field the list prints.
    An auto-paused job reads differently from one the person paused, which
    keeps its ⏸ and gets no note: the pause is the person's own choice.
    """
    failures = job.consecutive_failures
    error = _cron_list_clip(_cron_list_cell(job.last_error or ""), _CRON_LIST_ERROR_CHARS)
    tail = f": {error}" if error else ""
    if health == "auto_paused":
        # Not every auto-pause is the failure counter's: a gateway hard exit
        # pauses a job without counting a failure, so the streak is named only
        # when there is one and `last_error` carries the cause either way.
        if failures > 1:
            cause = f" after {failures} failures in a row"
        elif failures == 1:
            cause = " after a failed run"
        else:
            cause = ""
        return (
            f"auto-paused{cause}{tail}  "
            f"Fix: `kirocrew cron resume {cell_id}` once the cause is fixed"
        )
    streak = f" ({failures} in a row)" if failures > 1 else ""
    return f"last run failed{streak}{tail}"


def _cron_add_bounds(field_name: str) -> tuple[int, int]:
    """Numeric bounds of a ``cron add`` field, read from ``CRON_ADD_SCHEMA``.

    The MCP ``cron_add`` tool validates its input against that schema; the
    CLI enforces the same range by reading it rather than repeating the
    literals, so the two surfaces cannot drift apart.
    """
    spec = next(s for s in CRON_ADD_SCHEMA.fields if s.name == field_name)
    assert spec.min_val is not None and spec.max_val is not None, field_name
    return int(spec.min_val), int(spec.max_val)


def _cron_model(model: str) -> str:
    """A ``--model`` value as it is stored, or ``ValueError`` naming the format rule.

    ``""`` stays ``""`` (no override). The "auto" inherit sentinel resolves to no
    pinned provider id and is stored as unset, as the dashboard and ``cron_add`` do.
    """
    if not model:
        return ""
    if len(model) > MAX_SHORT_STRING:
        raise ValueError(f"invalid model format (expected at most {MAX_SHORT_STRING} characters)")
    if not _MODEL_NAME_RE.match(model):
        # Read here, not at module level: the facade mirrors every module-level
        # import of its owners, and its import inventory is frozen.
        from kiro_crew.validation import MODEL_NAME_HINT

        raise ValueError(f"invalid model format ({MODEL_NAME_HINT})")
    return "" if model_registry.to_provider_id(model, "claude_code") == "" else model


def _cron_update_not_found(job_id: str) -> NoReturn:
    """Audit a ``cron update`` of an unknown id, report it on stderr, exit 1."""
    sel().log_api_access(
        caller="cli",
        operation="cron.update",
        outcome="not_found",
        source="cli",
        resources=f"job_id={job_id} reason=not_found",
    )
    print(f"Job not found: {job_id}", file=sys.stderr)
    # Same exit and stream as remove/pause/resume/trigger on a missing job, so a
    # script that updates a stale id sees the failure.
    sys.exit(1)


def _cron_add_fail(msg: str, *, audit_kind: str = "") -> NoReturn:
    """Refuse a ``cron add`` on stderr with exit 1.

    Every refusal takes this one path so a headless installer can rely on a
    single contract: nothing is written, the reason is on stderr, and the exit
    status is non-zero. A refusal on stdout with exit 0 is indistinguishable
    from success to a script, which is why none of the checks below prints
    its own message.

    ``audit_kind`` names the job kind (``agent`` / ``script`` / ``command``)
    when the refusal is a SECURITY decision: the ``cron:cli_add`` capability
    gate denying authoring outright (any kind), a vetted command body, or a
    script path outside the crons root. A blocked job never reaches the
    kiro-cli permission/hook flow that would otherwise leave the audit
    trail, so the
    denial is recorded in the SEL here, as ``cron_add`` (``_log_cron_denial``)
    and the apps SDK do for their surfaces. Plain input validation (a bad
    flag combination, an unparseable time) is not a permission decision and
    leaves no event. The audited copy of the message is passed through
    ``redact_log_via_context`` here -- the gate-side log spelling, which
    applies a loaded companion's stricter pass and never raises -- so the
    invariant holds whoever produced the message: the vets already redact,
    but the script-resolution and identifier refusals relay a raw exception
    or the caller's own argument.
    """
    text = msg if msg.startswith("Error: ") else f"Error: {msg}"
    if audit_kind:
        # The refusal contract outranks the audit trail; denial logging is
        # best-effort, matching mcp_cron._log_cron_denial.
        try:
            sel().log_api_access(
                caller="cli",
                operation="cron.add",
                outcome="denied",
                source="cli",
                resources=f"kind={audit_kind}",
                error=redact_log_via_context(text),
            )
        except Exception:
            logging.getLogger("kiro_crew.cli_commands").debug(
                "cron add denial audit emit failed", exc_info=True
            )
    print(text, file=sys.stderr)
    sys.exit(1)


def _cron_folder_ref(ref: str) -> tuple[str, str | None]:
    """Resolve ``--folder`` for ``cron add`` / ``cron update``, creating a missing name.

    The same resolver the ``cron_add`` / ``cron_update`` tools run
    (``mcp_cron._resolve_cron_folder_via``: empty -> ungrouped, exact id,
    case-insensitive name, an ambiguous name or unreadable store refused, an
    id-shaped miss refused), with the CLI's transport as its create leg:
    ``_create_cron_folder`` POSTs to the running gateway's
    ``/api/cron-folders``. Returns ``(folder_id, error)``.
    """
    # In-function: the facade mirrors every module-level import of its owners.
    from kiro_crew.cli_commands_gateway_api import _create_cron_folder
    from kiro_crew.mcp_cron import _resolve_cron_folder_via

    return _resolve_cron_folder_via(ref, _create_cron_folder)


#: ``cron list --folder`` value that selects jobs filed in no folder.
_CRON_LIST_UNGROUPED = "-"


def _cron_folder_label(folder_id: str, names: dict[str, str]) -> str:
    """A job's folder as ``cron list`` prints it: its name, else its raw id.

    Folder names are stored as written (an agent can write one), so the label
    goes through ``safe_terminal_line`` before it reaches the terminal.
    """
    if not folder_id:
        return "(none)"
    return safe_terminal_line(names.get(folder_id) or folder_id)


def _cron_add(svc: CronService, args: argparse.Namespace) -> None:
    """``kirocrew cron add``: validate every field, then ONE locked ``add_job``.

    The CLI is a thin front-end over ``CronService.add_job`` -- the same single
    writer the dashboard POST, the MCP ``cron_add`` tool and the apps SDK
    converge on. Every field is resolved here and handed to that one locked
    build+persist, so the job lands on disk fully-formed. The old shape --
    ``add_job`` with a subset, then ``job.agent_id = ...`` / ``job.silent = True``
    and a second, unlocked ``svc._save()`` -- was a data-loss window: the bare
    save could clobber a job another writer had appended between the two
    writes, and a crash between them left a job missing its agent.

    Job kind is exactly one of agent (the default), ``--script`` or
    ``--command``; a ``--script`` job may name a Bot with ``--agent``, which binds
    the job to that Bot; schedule is exactly one of ``--every``, ``--cron`` or
    ``--at``. Schedule/timeout coupling is split by who can see it: when both
    ``--timeout`` and ``--timeout-secs`` are given, ``_build_job`` at the
    persistence owner validates the pair and the CLI surfaces its
    ``ValueError``; when ``--timeout-secs`` is omitted the CLI passes ``0``,
    which ``_build_job`` holds to the default wake budget. The CLI runs that
    same check (``check_wake_budget_covers``) first, so the refusal comes
    before the vet and any write, in the words every other surface uses.

    A ``--script`` file must already live under ``<config_dir>/crons/``
    (``resolve_script_path`` enforces containment) -- the CLI registers, it
    does not stage. Script bodies and shell commands go through the same
    storage-time security vet the MCP tool and the apps SDK apply
    (``_vet_script_file`` / ``_vet_shell_command``). The gateway re-vets at
    fire time regardless, so this is fail-fast for the caller, not the only
    guard: a job that would be refused at every wake is refused once, here,
    with a non-zero exit, instead of being stored and silently never running.
    """
    from kiro_crew.cron import resolve_timezone_name

    every = getattr(args, "every", None)
    cron_expr = (getattr(args, "cron_expr", None) or "").strip() or None
    at_raw = str(getattr(args, "at", None) or "").strip()
    tz = (getattr(args, "timezone", "") or "").strip()
    channel = (getattr(args, "channel", None) or "").strip() or None
    approval_mode = getattr(args, "approval_mode", "") or ""
    agent = (getattr(args, "agent", "") or "").strip()
    script = (getattr(args, "script", "") or "").strip()
    command = (getattr(args, "shell_command", "") or "").strip()
    model = (getattr(args, "model", "") or "").strip()
    silent = bool(getattr(args, "silent", False))
    hide_in_chat = bool(getattr(args, "hide_in_chat", False))
    timeout = getattr(args, "timeout", None)
    timeout_secs = getattr(args, "timeout_secs", None)
    folder_ref = (getattr(args, "folder", "") or "").strip()
    # None means the flag was not given; an explicit "" is a refusal, never
    # "unmanaged": an installer whose $KEY is unset would otherwise store a
    # keyless job on every run that its `remove --managed-by ""` can't find.
    managed_by = getattr(args, "managed_by", None)
    message = args.message or ""
    # The cron_add tool and POST /api/crons refuse a name that sanitizes to
    # empty. Judge it the same way, so an unset $NAME, or one of only spaces or
    # hidden characters, stores no job the Schedule page cannot label. Read
    # here, not at module level: the facade's import inventory is frozen.
    from kiro_crew.validation import sanitize_string

    if not sanitize_string(args.name or ""):
        _cron_add_fail("name is required")

    # ── Installer ownership key ──
    # Not stripped: the key is compared on bytes with the one the installer
    # recomputes, so a padded key is refused by the shape check below rather
    # than silently becoming a different key than the one it will look up.
    if managed_by is not None:
        try:
            validate_managed_by(managed_by)
        except ValueError as e:
            _cron_add_fail(str(e))

    # ── Job kind: exactly one of agent / script / command ──
    if script and command:
        _cron_add_fail("--script and --command are mutually exclusive")
    if agent and command:
        _cron_add_fail("--agent cannot be combined with --command")
    zero_token = bool(script or command)
    if not message and not zero_token:
        _cron_add_fail("message is required for an agent job (only --script/--command may omit it)")
    if agent and not _AGENT_NAME_RE.match(agent):
        # Read here, not at module level: the facade mirrors every module-level
        # import of its owners, and its import inventory is frozen.
        from kiro_crew.validation import AGENT_NAME_HINT

        _cron_add_fail(f"invalid agent name ({AGENT_NAME_HINT})")
    # ``--agent`` is the CLI's only field for naming either a provider template or
    # a crew member. Resolve the split the same way every create surface does, so
    # a member name is captured as a member selection (``member_id``) instead of a
    # bare template id the cron chat's reply path cannot resolve. ``agent_id`` stays
    # a pure template field, as the record contract requires.
    from kiro_crew.cron_service.identity import split_cron_agent_member

    agent, member_id = split_cron_agent_member(agent, "")
    # A script job launches no agent, so with --script the name must be a Bot: the
    # job is bound to it (``member_id``) and its ``ctx.crew_log_append`` records land
    # on that Bot's page, as a ``cron_add`` call with ``member_id`` binds one. A name
    # left in ``agent`` is a template the script would never use.
    if script and agent:
        _cron_add_fail(
            f"--agent {agent!r} is not a Bot; with --script, --agent must name a Bot "
            "to bind the job to"
        )
    if timeout is not None:
        if not zero_token:
            _cron_add_fail("--timeout applies only to a --script or --command job")
        lo, hi = _cron_add_bounds("timeout")
        if not lo <= int(timeout) <= hi:
            _cron_add_fail(f"--timeout must be within {lo}..{hi}, got {timeout}")
    if timeout_secs is not None:
        lo, hi = _cron_add_bounds("timeout_secs")
        if not lo <= int(timeout_secs) <= hi:
            _cron_add_fail(f"--timeout-secs must be within {lo}..{hi}, got {timeout_secs}")
    if zero_token and timeout is not None and timeout_secs is None:
        from kiro_crew.cron_service.fields import check_wake_budget_covers

        try:
            check_wake_budget_covers(_JOB_TIMEOUT_SECS, int(timeout), script=bool(script))
        except ValueError as exc:
            _cron_add_fail(f"{exc} Pass a larger --timeout-secs.")

    # ── Schedule: exactly one of --every / --cron / --at ──
    # A zero or blank value is the schedule flag the caller DID pass (the parser
    # admits only one of the three), so it gets its own reason rather than the
    # "provide exactly one" line meant for a missing one.
    if every is not None and every == 0:
        _cron_add_fail("--every must be a positive number of seconds, got 0")
    if getattr(args, "cron_expr", None) is not None and cron_expr is None:
        _cron_add_fail("--cron must not be empty")
    given = [
        flag for flag, val in (("--every", every), ("--cron", cron_expr), ("--at", at_raw)) if val
    ]
    if len(given) != 1:
        _cron_add_fail("provide exactly one of --every, --cron or --at")
    # --timezone is the zone the job's wall clocks are read in: a --cron
    # expression's hour/minute fields and a time string given to --at, which
    # parse_time_string resolves in it (the configured timezone when omitted),
    # with its confirmation rendered in that same zone. An interval (--every)
    # has no wall clock to interpret, so that pair is refused rather than
    # persisted as a field the schedule never consults.
    if tz and every:
        _cron_add_fail(
            "--timezone applies to --cron and --at only; an --every interval has no "
            "wall clock to read in it"
        )
    if tz and not is_valid_timezone(tz):
        _cron_add_fail(f"invalid timezone: {tz!r}")
    at_ts: float | None = None
    if at_raw:
        if len(at_raw) > 64:
            _cron_add_fail("--at must be at most 64 characters")
        try:
            try:
                at_ts = float(at_raw)
            except ValueError:
                parsed = parse_time_string(at_raw, tz)
                if isinstance(parsed, str):
                    _cron_add_fail(parsed)
                at_ts = parsed
            if at_ts > 4102444800:
                _cron_add_fail(
                    "--at must resolve to a timestamp at or before 4102444800 (year 2100)"
                )
            # Guard against a past instant from either spelling, as cron_add does:
            # an `at` job in the past would fire immediately and vanish.
            if at_ts < _time.time():
                # Render in the zone parse_time_string resolved the value in,
                # so the refusal echoes a wall clock the operator recognises.
                try:
                    shown_tz = (
                        ZoneInfo(resolve_timezone_name(tz) or "UTC") if tz else get_local_tz()[1]
                    )
                except Exception:  # no zone data on this host: get_local_tz's fixed UTC
                    shown_tz = get_local_tz()[1]
                local = datetime.fromtimestamp(at_ts, shown_tz)
                _cron_add_fail(
                    f"resolved time {local.strftime('%Y-%m-%d %I:%M %p %Z')} is in the past"
                )
        except (OverflowError, OSError, ValueError):
            _cron_add_fail("--at is outside the supported timestamp range")

    # ── Fields validated up front so an invalid value never strands a job ──
    if channel and (len(channel) > CHANNEL_MAX_LEN or not CHANNEL_ID_RE.fullmatch(channel)):
        _cron_add_fail(f"invalid channel ID format: {_CHANNEL_ID_HINT}")
    try:
        model = _cron_model(model)
    except ValueError as e:
        _cron_add_fail(str(e))
    if script:
        kind = "script"
    elif command:
        kind = "command"
    else:
        kind = "agent"
    # A member may run on its own harness, whose list is not the one /api/models returns.
    if model and kind == "agent" and not member_id:
        # Read here, not at module level: the facade mirrors every module-level
        # import of its owners, and its import inventory is frozen.
        from kiro_crew.cli_models import unoffered_model_error

        model_err = unoffered_model_error(model)
        if model_err:
            _cron_add_fail(model_err)

    # ── Governance: the capabilities.cron on/off gate, at authoring time ──
    # The gateway re-vets every job at fire time, so a job authored under a
    # disabled capability can never run -- but without this fail-fast the CLI
    # would persist it and print "Added job", and the caller would only learn
    # otherwise from the job's error status at its first wake. Same call
    # cron_add makes before it stores anything. The `cron:` key classifies as
    # the cron surface (sel._infer_source), so the profile that governs cron
    # jobs decides authoring too -- a CLI-surface bind does not, by design:
    # what is being gated is the cron capability, not the CLI as a whole.
    cap_err = _vet_cron_capability_governance("cron:cli_add")
    if cap_err:
        _cron_add_fail(cap_err, audit_kind=kind)

    # ── Storage-time security vet for the two zero-token kinds ──
    if command:
        # Imported in-function: a module-scope import would surface on the
        # cli_commands star-import facade, whose import inventory is frozen.
        from kiro_crew.mcp_cron import _command_cron_platform_refusal

        err = _vet_shell_command(command) or _command_cron_platform_refusal()
        if err:
            _cron_add_fail(err, audit_kind="command")
    if script:
        # Two leading path separators in any mix (`\\`, `//`, `/\`, `\/`) name
        # a UNC/network path: Windows normalises the alternate separator
        # first, so Path.resolve() would do an outbound host lookup before
        # containment is checked. Refuse the shape before it reaches
        # resolve_script_path; CRON_ADD_SCHEMA's script regex in validation.py
        # excludes the same shape (^(?![\\/]{2})).
        if re.match(r"^[\\/]{2}", script):
            _cron_add_fail(
                "--script must be a local path, not a UNC/network path (leading \\\\ or //)",
                audit_kind="script",
            )
        try:
            script_file, func = resolve_script_path(script)
        except (PermissionError, FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
            _cron_add_fail(str(exc) or "could not resolve script path", audit_kind="script")
        # Reject malformed entry points before reading the script body.
        if not func.isidentifier():
            _cron_add_fail(
                f"--script function name {func!r} must be a valid Python identifier "
                "(expected FILE.py:FUNC)",
                audit_kind="script",
            )
        err = _vet_script_file(script_file)
        if err:
            _cron_add_fail(err, audit_kind="script")
        # Persist the RESOLVED absolute spec, not the caller's raw one. A
        # relative --script resolves against the CLI's CWD here; the gateway
        # re-vets at fire time against ITS CWD, so a raw relative spec would
        # fail every wake. An already-absolute spec round-trips unchanged.
        script = f"{script_file}:{func}"

    folder_id = ""

    # ── Session shape: the store's defaults, exactly as cron_add and the
    # dashboard POST forward them. One defaulting policy across every create
    # surface, so the same --command job means the same job whichever door it
    # came through; a caller that wants a fresh minimal wake says so with
    # --no-persistent-session --minimal-context (the help text recommends
    # both for a --script/--command job).
    persistent_session = bool(getattr(args, "persistent_session", True))
    minimal_context = bool(getattr(args, "minimal_context", False))

    try:
        fields = dict(
            name=args.name,
            message=message,
            every_secs=every,
            cron_expr=cron_expr,
            at_ts=at_ts,
            # One-shot: derived from the schedule, never caller-supplied, exactly
            # as cron_add and the dashboard derive it -- a job with a single fire
            # time that never leaves the store is one the scheduler cannot re-run.
            delete_after_run=bool(at_ts),
            channel=channel,
            approval_mode=approval_mode,
            agent_id=agent,
            model=model,
            silent=silent,
            timezone=tz,
            hide_in_chat=hide_in_chat,
            folder_id=folder_id,
            command=command,
            script=script,
            persistent_session=persistent_session,
            minimal_context=minimal_context,
            timeout=int(timeout) if timeout else 0,
            timeout_secs=int(timeout_secs) if timeout_secs else 0,
            auto_pause_after_failures=getattr(args, "auto_pause_after_failures", None),
            alert_after_failures=getattr(args, "alert_after_failures", None),
        )
        # ``member_id`` rides in the call ONLY when ``--agent`` resolved to a
        # crew member; a non-member (template or default) agent keeps the exact
        # add_job call shape the create contract pins, so no member kwarg leaks
        # into the common path.
        if member_id:
            fields["member_id"] = member_id
        # Same rule as ``member_id``: only a job that names a project directory
        # carries the kwarg, so every other create keeps its exact call shape.
        project_path = (getattr(args, "project_path", "") or "").strip()
        if project_path:
            fields["project_path"] = project_path
        # The same for ``--strict-schedule``: only an add that turns it on carries it.
        if getattr(args, "strict_schedule", False):
            fields["strict_schedule"] = True
        # The same for ``--on-tab-close``: only an add that names it carries it.
        on_tab_close = getattr(args, "on_tab_close", None)
        if on_tab_close is not None:
            fields["on_tab_close"] = on_tab_close
        # The same rule again: ``--no-header`` stores "" (no caption), and an
        # empty ``--header`` keeps the default caption, as omitting it does.
        if getattr(args, "no_header", False):
            fields["header"] = ""
        elif getattr(args, "header", None):
            fields["header"] = args.header
        if not cron_expr:
            # Before the folder, so a refused interval never creates one.
            from kiro_crew.cron_service.fields import refuse_every_past_ceiling

            refuse_every_past_ceiling(every)
        if folder_ref:
            # ── Folder: resolved after every vet and BEFORE add_job, the
            # position cron_add resolves it in. ``build_job`` is the store's
            # own pure (no I/O) field check, run here first so a job the store
            # would refuse (a bad cron expression, timezone, approval mode)
            # never creates a folder; before add_job, so an unresolvable
            # reference never leaves an orphaned job behind. A missing name is
            # created through the running gateway (``_cron_folder_ref``),
            # never by writing cron_folders.json here.
            from kiro_crew.cron_service.fields import build_job

            build_job(**fields)
            # An unreadable store refuses add_job, and a key that already has a
            # job is refused by add_managed_job; refuse both here too, before the
            # folder create. Unlocked pre-checks only: the locked checks in the
            # store stay the ones that decide.
            svc.raise_if_store_unreadable()
            if managed_by is not None and any(
                j.managed_by == managed_by for j in svc.list_jobs(include_disabled=True)
            ):
                _cron_add_fail(f"a job is already managed by {managed_by!r}")
            folder_id, folder_err = _cron_folder_ref(folder_ref)
            if folder_err:
                _cron_add_fail(folder_err)
            fields["folder_id"] = folder_id
        if managed_by is not None:
            job = svc.add_managed_job(managed_by, **fields)
        else:
            job = svc.add_job(**fields)
    except CronStoreBusy:
        # The store lock stayed contended past its timeout (another writer --
        # the gateway, a dashboard create -- holds it). Nothing was written;
        # the same retryable refusal cron_add returns, not a traceback.
        _cron_add_fail("cron store busy, please retry")
    except ValueError as e:
        _cron_add_fail(str(e))
    except OSError as e:
        # The store write failed (disk full, permissions, a vanished config
        # dir). _save is tmp-then-rename, so the store is untouched and the
        # refusal contract still holds: reason on stderr, exit 1, nothing
        # written -- not a traceback an installer cannot classify.
        _cron_add_fail(f"could not write the cron store: {e}")
    sched_desc = _format_schedule(job.schedule, tz_name=job.timezone or "")
    # Once add_job persists, the caller-facing contract is the printed id and exit 0.
    # An audit failure must not turn a committed job into a spurious non-zero exit
    # that an installer retries into a duplicate.
    try:
        sel().log_api_access(
            caller="cli",
            operation="cron.add",
            outcome="allowed",
            source="cli",
            resources=(
                f"job_id={job.id} kind={kind} approval_mode={approval_mode or 'default'} "
                f"agent={agent or 'default'} silent={silent}"
                + (f" managed_by={managed_by}" if managed_by else "")
            ),
        )
    except Exception:
        logging.getLogger("kiro_crew.cli_commands").debug(
            "cron add success audit emit failed", exc_info=True
        )
    print(f"Added job: {job.id} ({job.name}) [{sched_desc}]")
    # Read from its home, not bound here: ``cli_commands`` serves this module's
    # names through a frozen import inventory.
    from kiro_crew.cron_service.schedule import never_fires_warning, raised_interval_warning

    if never_fires := never_fires_warning(job.schedule):
        print(f"Warning: {never_fires}", file=sys.stderr)
    if raised := raised_interval_warning(every, job.schedule):
        print(f"Warning: {raised}", file=sys.stderr)


def _cron(args: argparse.Namespace) -> None:
    """Dispatch cron subcommands, translating a refused write into an error.

    ``CronService._save`` raises ``CronStoreUnreadable`` rather than silently
    skipping the write when the last load failed, so every mutating verb here can
    fail that way. Untranslated it reached the user as a stack trace, which names
    the raise site but not the one action that fixes it. The exception's own
    message carries that remediation, so it is surfaced verbatim.

    One wrapper rather than a handler per verb: `add`, `update`, `remove`,
    `pause`, `resume` and `adopt` all persist through the same ``_save``, so
    catching at the dispatch boundary covers them without eight duplicated
    blocks, and any verb added later is covered by construction.

    A ``CronStoreBusy`` (the store lock stayed contended past its timeout) is
    translated here too, so every verb gets the retryable line ``cron add``
    already printed.

    A ``PermissionError`` is translated the same way. The OS can refuse this
    process a path the gateway itself can read: macOS data protection blocks a
    terminal from even stat-ing ``.vault``, which ``cron remove`` must read to
    revoke a job's secret grant before deleting it. The verb still refuses (the
    revoke fence stays fail-closed); only the traceback is replaced by one line
    naming the path and the OS refusal.
    """
    try:
        _cron_dispatch(args)
    except CronStoreUnreadable as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    except CronStoreBusy:
        # The store lock stayed contended past its timeout, so nothing was
        # written. The same retryable line ``cron add`` prints, for every verb.
        print("Error: cron store busy, please retry", file=sys.stderr)
        sys.exit(1)
    except PermissionError as exc:
        if exc.errno is None:
            # A policy refusal (``raise PermissionError("...")``), not the OS:
            # keep it as it was rather than mislabel it an OS refusal.
            raise
        # Deferred: a module-level name here would be served by the ``cli_commands``
        # facade, whose name set is pinned.
        from kiro_crew.cron_script import GrantEpochsMasked
        from kiro_crew.sandbox_unavailable import agent_confinement_evidence

        # macOS Seatbelt refuses the vault outright, so there the only sign of the
        # sandbox is the confinement evidence; Linux binds a stand-in instead.
        vault = os.fspath(config_dir() / ".vault")
        in_sandbox = isinstance(exc, GrantEpochsMasked) or (
            exc.filename is not None
            and os.fsdecode(exc.filename).startswith(vault)
            and agent_confinement_evidence() is not None
        )
        if in_sandbox:
            print(
                "Error: this command runs inside the agent sandbox, which hides the "
                "secret vault, so it cannot retire the job's secret grant and nothing "
                "was changed. Use the kirocrew-cron cron_remove tool, which the "
                "gateway runs, the dashboard Schedule page, or your own terminal.",
                file=sys.stderr,
            )
            sys.exit(1)
        where = exc.filename or "a Kiro Crew data file"
        print(
            f"Error: the OS refused this process access to {where} ({exc.strerror or exc}). "
            "Manage the job from the dashboard Schedule page, "
            "or grant this terminal access to the data home (macOS: Full Disk Access).",
            file=sys.stderr,
        )
        sys.exit(1)


def _ownerless_hint(job: object) -> str:
    """Where a job with no owning session is turned on and off.

    The Schedule page leaves out a Bot's goal check-ins, its Heartbeat and the
    stale-wake job (``GET /api/crons``), so for those the hint names what does
    control them instead of a page that does not list them. The stale-wake job has
    no switch: ``cron pause`` stops it, and each field's own ``stale_after_s`` limits it.
    """
    from kiro_crew import member_goals
    from kiro_crew.dashboard import stale_wake
    from kiro_crew.dashboard.goal_reminder import cadence_of

    cadence = cadence_of(job)
    if cadence == member_goals.CADENCE_HEARTBEAT:
        return "turned on and off by the Heartbeat row on the bot's Schedules tab"
    if cadence is not None:
        return "turned on and off by its switch on the bot's Schedules tab"
    if stale_wake.is_stale_wake_job(job):
        if not stale_wake.enabled():
            return "off in the LTS edition; a pause is kept for other builds"
        if not getattr(job, "enabled", True):
            return "paused; kirocrew cron resume turns bot wakes back on"
        return (
            "on by default; kirocrew cron pause stops it, and a Dashboard field "
            "with stale_after_s: 0 never wakes its bot"
        )
    return "manage from CLI or the dashboard Schedule page"


def _running_since() -> dict[str, float]:
    """Start time of each job whose run is in flight, keyed by job id."""
    from kiro_crew import cron_inflight

    return cron_inflight.running_since_by_job(config_dir())


def _cron_dispatch(args: argparse.Namespace) -> None:
    """Dispatch cron subcommands: list, add, remove, pause, resume."""
    from kiro_crew.cron import job_zone_name
    from kiro_crew.cron_service.auto_vouch import withheld_note

    action = getattr(args, "cron_action", None)
    if action not in (
        "list",
        "adopt",
        "add",
        "update",
        "remove",
        "pause",
        "resume",
        "trigger",
        "history",
        "preview",
    ):
        # Before the service below, which creates cron-history/ on a fresh data home.
        print("Usage: kirocrew cron {list|add|update|remove|pause|resume|trigger|history|preview}")
        return
    # Local for the facade reason ``trigger`` gives below.
    from kiro_crew.cron_service.store_location import sandbox_store_refusal

    store_writing = ("adopt", "add", "update", "remove", "pause", "resume")
    # The store is read-only to every sandboxed process (``sandbox_leaves``).
    refusal = (
        sandbox_store_refusal(
            f"kirocrew cron {action}",
            "Use the cron tools (cron_add, cron_update, cron_remove, cron_pause, "
            "cron_resume), which go through the gateway, or run this from your own terminal.",
        )
        if action in store_writing
        else None
    )
    through_gateway = False
    if refusal:
        # A script cron's child has its job's own gateway identity, so its write
        # goes through the cron tools instead; an agent turn has none and is refused.
        from kiro_crew import cli_cron_gateway

        through_gateway = (
            action in cli_cron_gateway.GATEWAY_ACTIONS and cli_cron_gateway.script_cron_caller()
        )
        if not through_gateway:
            print(refusal, file=sys.stderr)
            sys.exit(1)
    # A message of ``-`` is read from stdin, as ``chat -m -`` is. A
    # ``--command`` job records its message without using it, so its ``-`` stays as typed.
    stdin_forms = {
        "add": ("cron add NAME -", "cat msg.txt | kirocrew cron add NAME - --every 1h"),
        "update": ("--message -", "cat msg.txt | kirocrew cron update JOB_ID --message -"),
        "preview": ("--message -", "cat msg.txt | kirocrew cron preview SPEC --message -"),
    }
    if (
        action in stdin_forms
        and getattr(args, "message", None) == "-"
        and not (action == "add" and (getattr(args, "shell_command", "") or "").strip())
    ):
        from kiro_crew.cli_chat_stdin import StdinMessageError, resolve_stdin_arg

        form, example = stdin_forms[action]
        try:
            message = resolve_stdin_arg(args.message, form=form, example=example) or ""
        except StdinMessageError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        # Without the pipe's own line ending, which an argument never carries.
        args.message = message.removesuffix("\n").removesuffix("\r")
    if through_gateway:
        cli_cron_gateway.run_through_gateway(action, args)
        return

    svc = CronService(base_dir=config_dir())

    if action == "list":
        # Read-only on folders: the filter resolves an EXISTING folder and never
        # creates one, and an unknown or ambiguous reference is an error rather
        # than an empty listing that reads as "no jobs there".
        folder_filter = getattr(args, "folder", None)
        want_folder: str | None = None
        if folder_filter is not None:
            ref = folder_filter.strip()
            if ref in ("", _CRON_LIST_UNGROUPED):
                want_folder = ""
            else:
                found = lookup_cron_folder_id(ref)
                if found.error:
                    print(f"Error: {found.error}", file=sys.stderr)
                    sys.exit(1)
                want_folder = found.folder_id
        from kiro_crew.cron import load_cron_folders

        folder_names = {f["id"]: f["name"] for f in load_cron_folders()}
        jobs = svc.list_jobs(include_disabled=True)
        # A corrupt store lists as empty: refuse rather than print "No cron jobs."
        svc.raise_if_store_unreadable()
        if want_folder is not None:
            jobs = [j for j in jobs if (j.folder_id or "") == want_folder]
        if getattr(args, "json", False):
            # Imported here: a module-level name would be served by the cli_commands facade.
            from dataclasses import asdict

            # The job store is readable inside an agent's sandbox, where the run
            # history is not, so this is how a script cron sees each job's last run.
            rows = [
                {
                    "id": j.id,
                    "name": j.name,
                    "enabled": j.enabled,
                    "schedule": asdict(j.schedule),
                    "last_run_ts": j.last_run_ts,
                    "last_status": j.last_status,
                }
                for j in jobs
            ]
            print(json.dumps({"jobs": rows}, indent=2))
            return
        if not jobs:
            print("No cron jobs." if want_folder is None else "No cron jobs in that folder.")
            return
        from kiro_crew.cron_inflight import running_note
        from kiro_crew.cron_service.schedule import never_fires, never_fires_fix_hint

        running = _running_since()
        for j in jobs:
            dateless = never_fires(j.schedule)
            # The doctor's own test of a failing job, so the two commands agree.
            health = j.health()
            if health is not None:
                status = "❌"
            elif not j.enabled:
                status = "⏸️"
            elif dateless:
                status = "⚠️"
            else:
                status = "✅"
            sched = _format_schedule(j.schedule, tz_name=job_zone_name(j))
            folder = _cron_folder_label(j.folder_id or "", folder_names)
            # Every field is written by another surface, like the folder name.
            # The 60-character cut lands AFTER cleaning, so it cannot stop
            # inside the ``\x0a`` escape a newline becomes.
            message = _cron_list_clip(_cron_list_cell(j.message), 60)
            name = _cron_list_cell(j.name)
            cell_id = _cron_list_cell(j.id)
            started = running.get(j.id)
            run_note = f"  {running_note(started)}" if started else ""
            print(
                f"  {status} {cell_id}  {name}  ({sched})  [folder: {folder}]{run_note}  {message}"
            )
            if health is not None:
                print(f"      {_cron_list_health_note(j, health, cell_id)}")
            if withheld_note(j):
                print(f"      {withheld_note(j)}")
            if dateless:
                expr = safe_terminal_line(j.schedule.cron_expr or "")
                print(
                    f"      never runs: cron {expr!r} matches no calendar date; "
                    f"{never_fires_fix_hint(cell_id)}"
                )
            # Ownership is printed because it decides which surfaces can manage
            # the job at all: a job with no owning session is outside every chat
            # session's scope, so `cron_list` from chat does not list it and the
            # mutating tools answer a deliberately vague "job not found". That is
            # the intended boundary, but with the field invisible here the CLI
            # was the only place the state existed and nothing showed it -- which
            # is what made a normal, correct state read as a job that had
            # vanished. `cron adopt` is the way back.
            owner = _cron_list_cell(j.session_key or "")
            provenance = _cron_list_cell(j.created_by or "")
            if owner:
                detail = f"owner: {owner}"
            else:
                detail = f"owner: none ({_ownerless_hint(j)})"
            if provenance:
                detail += f"  created by: {provenance}"
            if j.managed_by:
                detail += f"  managed by: {_cron_list_cell(j.managed_by)}"
            if j.project_path:
                detail += f"  project: {_cron_list_cell(j.project_path)}"
            if isinstance(j.header, str):
                detail += f"  caption: {_cron_list_cell(j.header) if j.header else 'none'}"
            if j.member_id:
                detail += f"  bot: {_cron_list_cell(j.member_id)}"
            print(f"      {detail}")

    elif action == "adopt":
        job_id = args.job_id
        if getattr(args, "release", False):
            session_key = ""
        else:
            # One flag, two accepted spellings of the same target. A bare slot
            # name gets the `dashboard:` namespace the delivery consumers strip
            # back off (messaging.py / the Slack gateway both
            # removeprefix("dashboard:")), so adding it here is their exact
            # inverse and needs no lookup. An already-namespaced key passes
            # through untouched -- there is no second flag for that case,
            # because a key with no namespace at all could never equal any
            # caller's session key and so could only ever produce a row nobody
            # can own.
            target = (getattr(args, "session_of", None) or "").strip()
            if not target:
                print("Error: --session-of requires a session", file=sys.stderr)
                sys.exit(1)
            session_key = target if ":" in target else f"dashboard:{target}"
        if not svc.adopt_job(job_id, session_key):
            print(f"Error: job not found: {job_id}", file=sys.stderr)
            sys.exit(1)
        sel().log_api_access(
            caller="cli",
            operation="cron.adopt",
            outcome="allowed",
            source="cli",
            resources=f"job_id={job_id} session_key={session_key or '(released)'}",
        )
        if session_key:
            # Ownership and delivery do not have the same reach. `_owned_by`
            # matches any namespace, so a Slack or Telegram session can own and
            # manage a job -- but only a `dashboard:` key resolves to a slot the
            # delivery path can inject into (both consumers reach a slot with
            # removeprefix("dashboard:")). Saying "results are delivered there"
            # for a `slack:` key would be a promise the code does not keep.
            if session_key.startswith("dashboard:"):
                print(
                    f"Job {job_id} now belongs to {session_key}: that session can manage it "
                    f"and its results are delivered there."
                )
                # A typo'd key is accepted by the store but resolves to no slot,
                # so the job's output would go nowhere -- the same
                # invisible-delivery state this command exists to recover from.
                # Warn rather than refuse: the delivery path resolves a live slot
                # first and only falls back to rehydrating from history, so a
                # brand-new tab that has not logged anything yet is a legitimate
                # target and absence of a log does not prove the key is wrong.
                #
                # Resolve the transcript the way DELIVERY resolves it, rather
                # than guessing at the spelling. The original bug was asking for
                # the prefix-stripped slot, which found nothing for EVERY
                # dashboard session and warned on every correct adopt -- which
                # trains the operator to ignore the one message that would also
                # be a real typo's only signal. Passing the raw session key
                # instead fixes the common ``chat-N`` spelling but reintroduces
                # the same false warning for the two spellings where the two
                # differ: a channel-origin slot (``dashboard:slack_<ts>``, whose
                # transcript is ``slack_<ts>.jsonl`` with no ``dashboard_``
                # prefix) and a stacked prefix (``--session-of
                # dashboard_chat-N-...`` becomes ``dashboard:dashboard_chat-N``).
                # ``_normalize_slot_key`` + ``slot_transcript_key`` are the pair
                # the delivery path itself composes, so reusing them keeps the
                # check and the delivery it predicts from drifting apart.
                try:
                    from kiro_crew.dashboard.chat_utils import slot_transcript_key
                    from kiro_crew.dashboard.state import _normalize_slot_key

                    transcript_key = slot_transcript_key(_normalize_slot_key(session_key))
                    known = ConversationLog().has_log(transcript_key)
                except Exception:
                    known = True  # cannot tell -> stay quiet rather than cry wolf
                if not known:
                    print(
                        f"Warning: no recorded session named "
                        f"{session_key.removeprefix('dashboard:')!r}. If that is a "
                        f"typo, the job's results will not reach anyone -- re-run "
                        f"with the right key, or `--release` to undo.",
                        file=sys.stderr,
                    )
            else:
                print(f"Job {job_id} now belongs to {session_key}: that session can manage it.")
                print(
                    f"Note: results are not injected into a chat for a "
                    f"{session_key.split(':', 1)[0]!r} owner -- only a dashboard session is "
                    f"resolved as a delivery target. Ownership transferred; delivery did not.",
                    file=sys.stderr,
                )
        else:
            print(
                f"Job {job_id} released: no owning session, so manage it from the CLI or "
                f"the dashboard Schedule page."
            )

    elif action == "add":
        _cron_add(svc, args)

    elif action == "update":
        kwargs: dict = {}
        for field in (
            "name",
            "message",
            "every_secs",
            "cron_expr",
            "channel",
            "timeout_secs",
            "auto_pause_after_failures",
            "alert_after_failures",
            "persistent_session",
            "minimal_context",
            "hide_in_chat",
            "strict_schedule",
            "silent",
            "on_tab_close",
        ):
            val = getattr(args, field, None)
            if val is not None:
                if field == "channel":

                    val = val.strip()
                    if not val:
                        # Blank clears the delivery channel, as cron_update does,
                        # and the thread, which belongs to the channel it was in.
                        kwargs[field] = ""
                        kwargs["thread_ts"] = ""
                        continue
                    if len(val) > CHANNEL_MAX_LEN or not CHANNEL_ID_RE.fullmatch(val):
                        print(
                            f"Error: invalid channel ID format: {_CHANNEL_ID_HINT}",
                            file=sys.stderr,
                        )
                        sys.exit(1)
                kwargs[field] = val
        if getattr(args, "agent", None) is not None:
            agent_val = args.agent.strip()
            if agent_val and not _AGENT_NAME_RE.match(agent_val):
                # Read here, not at module level: the facade mirrors every
                # module-level import of its owners, and its inventory is frozen.
                from kiro_crew.validation import AGENT_NAME_HINT

                print(f"Error: invalid agent name ({AGENT_NAME_HINT})", file=sys.stderr)
                sys.exit(1)
            kwargs["agent_id"] = agent_val
        if getattr(args, "approval_mode", None) is not None:
            kwargs["approval_mode"] = args.approval_mode  # the store translates every spelling
        if getattr(args, "project_path", None) is not None:
            kwargs["project_path"] = args.project_path.strip()
        # "" is no caption; None (``--header=``) is back to the default caption.
        if getattr(args, "no_header", False):
            kwargs["header"] = ""
        elif getattr(args, "header", None) is not None:
            kwargs["header"] = args.header or None
        if getattr(args, "model", None) is not None:
            try:
                kwargs["model"] = _cron_model(args.model.strip())
            except ValueError as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)
            current = svc.get_job(args.job_id) if kwargs["model"] else None
            if current is not None and not (current.script or current.command or current.member_id):
                from kiro_crew.cli_models import unoffered_model_error

                err = unoffered_model_error(kwargs["model"])
                if err:
                    print(f"Error: {err}", file=sys.stderr)
                    sys.exit(1)
        # The store validates the zone; "" resets it to the default, as on cron_update.
        if getattr(args, "timezone", None) is not None:
            kwargs["timezone"] = args.timezone.strip()
        # ``--every 0`` and a blank ``--cron`` name no schedule, and the store
        # treats an empty schedule value as "unchanged". Say so instead of
        # reporting an update that did not happen; the other fields still apply.
        # A blank ``--name`` or ``--message`` is kept as it was by the store too;
        # warn, and leave the update (and its exit code) as it is.
        for text_field in ("name", "message"):
            if text_field in kwargs and not kwargs[text_field]:
                print(
                    f"Warning: an empty --{text_field} leaves the {text_field} unchanged",
                    file=sys.stderr,
                )
        blank_schedule = False
        if "every_secs" in kwargs and kwargs["every_secs"] == 0:
            del kwargs["every_secs"]
            blank_schedule = True
            print("Warning: --every 0 leaves the schedule unchanged", file=sys.stderr)
        if "cron_expr" in kwargs and not str(kwargs["cron_expr"]).strip():
            del kwargs["cron_expr"]
            blank_schedule = True
            print("Warning: an empty --cron leaves the schedule unchanged", file=sys.stderr)
        folder_ref = getattr(args, "folder", None)
        if not kwargs and folder_ref is None:
            # A blank schedule was the only field: nothing is written, but a
            # stale id still fails as it does with any other field. An
            # unreadable store reads as empty, so probe it first: a corrupt
            # file must refuse, not report every id as missing.
            if blank_schedule:
                svc.raise_if_store_unreadable()
                if svc.get_job(args.job_id) is None:
                    _cron_update_not_found(args.job_id)
            # Nothing is written, so exit 1 on stderr like the other update
            # refusals: `cron update x && next` must not read it as success.
            print("Provide at least one field to update", file=sys.stderr)
            sys.exit(1)
        if "every_secs" in kwargs and "cron_expr" in kwargs:
            print("Provide --every or --cron, not both", file=sys.stderr)
            sys.exit(1)
        if "every_secs" in kwargs:
            from kiro_crew.cron_service.fields import refuse_every_past_ceiling

            try:
                refuse_every_past_ceiling(kwargs["every_secs"])
            except ValueError as e:
                # A job saved with a longer interval keeps it when the update resends it.
                # A missing job, or an unreadable store, keeps the store's own refusal.
                stored = svc.get_job(args.job_id)
                if stored is not None and stored.schedule.every_secs != kwargs["every_secs"]:
                    print(f"Error: {e}", file=sys.stderr)
                    sys.exit(1)
        if folder_ref is not None:
            # Same contract as cron_update's ``folder``: "" ungroups, a missing
            # name is created through the running gateway. Resolved last, after
            # every other check, and only for a job that exists, so a refused or
            # mistyped update never leaves a new empty folder behind.
            if folder_ref.strip():
                svc.raise_if_store_unreadable()
            if folder_ref.strip() and svc.get_job(args.job_id) is None:
                _cron_update_not_found(args.job_id)
            if folder_ref.strip():
                # Dry-run the store's own update check on a copy first, so an
                # update the store would refuse (a bad cron expression, an
                # out-of-range timeout) never creates a folder.
                import copy

                from kiro_crew.cron_service.fields import apply_job_update

                current = svc.get_job(args.job_id)
                if current is not None:
                    try:
                        apply_job_update(copy.deepcopy(current), dict(kwargs), None)
                    except ValueError as e:
                        print(f"Error: {e}", file=sys.stderr)
                        sys.exit(1)
            folder_id, folder_err = _cron_folder_ref(folder_ref)
            if folder_err:
                print(f"Error: {folder_err}", file=sys.stderr)
                sys.exit(1)
            kwargs["folder_id"] = folder_id
        try:
            updated = svc.update_job(args.job_id, **kwargs)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        if updated:

            audit_resources = f"job_id={args.job_id} fields={','.join(sorted(kwargs))}"
            if "agent_id" in kwargs:
                # Same rationale as cron.add: the agent picks the sandboxed
                # subprocess, so the value belongs in the audit trail.
                audit_resources += f" agent={kwargs['agent_id'] or 'default'}"
            if "folder_id" in kwargs:
                audit_resources += f" folder={kwargs['folder_id'] or '(ungrouped)'}"
            sel().log_api_access(
                caller="cli",
                operation="cron.update",
                outcome="allowed",
                source="cli",
                resources=audit_resources,
            )
            print(f"Updated job: {updated.id} ({updated.name})")
            from kiro_crew.cron_service.schedule import never_fires_warning

            if caveat := never_fires_warning(updated.schedule):
                print(f"Warning: {caveat}", file=sys.stderr)
        else:
            _cron_update_not_found(args.job_id)

    elif action == "remove":
        # Local for the facade reason ``trigger`` gives below.
        from kiro_crew.cli_commands_gateway_api import _RunStopper

        # The gateway holds the job's run, not this process: end it there, as Cancel
        # run does, before the removal (the route needs the job listed). A run its
        # timer starts after this ask, for a job it read as due before the removal,
        # is not ended here.
        runs = _RunStopper()
        job_id = getattr(args, "job_id", None)
        managed_by = getattr(args, "managed_by", None)
        if managed_by is not None:
            # An empty or malformed key must never reach the match below: every
            # unmanaged job carries managed_by == "", so `--managed-by ""` (an
            # installer whose $KEY is unset) would otherwise delete all of them.
            try:
                validate_managed_by(managed_by)
            except ValueError as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)
            # Read-decide-write: an unreadable store reads as empty, which would
            # report "nothing to remove" over a corrupt file an installer then
            # believes is clean. Probe first so that case refuses instead.
            svc.raise_if_store_unreadable()
            jobs = svc.list_jobs(include_disabled=True)
            owned = [j.id for j in jobs if j.managed_by == managed_by]
            if not owned:
                print(f"No job is managed by: {managed_by}")
                return
            # Removed by the ids just read: a re-install that lands in between
            # mints a fresh id, which this removal cannot touch.
            for jid in owned:
                runs.before_removal(jid)
                if svc.remove_job(jid, actor="cli", source="cli"):
                    print(f"Removed job: {jid} (managed by {managed_by})")
            return
        if svc.get_job(job_id) is not None:
            runs.before_removal(job_id)
        removed = svc.remove_job(job_id, actor="cli", source="cli")
        if removed:
            print(f"Removed job: {job_id}")
        else:
            print(f"Job not found: {job_id}", file=sys.stderr)
            sys.exit(1)

    elif action == "pause":
        if svc.enable_job(args.job_id, enabled=False):
            print(f"Paused job: {args.job_id}")
        else:
            print(f"Job not found: {args.job_id}", file=sys.stderr)
            sys.exit(1)

    elif action == "resume":
        from kiro_crew.cron import CronTurnOnRefused

        try:
            resumed = svc.enable_job(args.job_id, enabled=True)
        except CronTurnOnRefused as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        if resumed:
            print(f"Resumed job: {args.job_id}")
        else:
            print(f"Job not found: {args.job_id}", file=sys.stderr)
            sys.exit(1)

    elif action == "trigger":
        # Instance-aware, for the same reason as the MCP trigger: DASHBOARD_PORT reads
        # KIROCREW_PORT only, so on a --port auto gateway it names a sibling, and the
        # paired credential would let that sibling run the job.
        port, _evidence_backed = resolve_client_port_ex(None)
        secret_path = config_dir() / ".local_secret"
        # Local: a module-level name here would be served by the ``cli_commands``
        # facade, whose name set is pinned.
        #
        # From an agent's sandboxed shell the gateway holds the trigger to the jobs
        # its own session made, so the shell names that session as the cron MCP
        # server does: the gateway-injected key and, when it has one, its signed
        # token, over the Unix socket, where the kernel attests a key sent without a
        # token. A host terminal names nothing, as before. Windows has no such hold
        # and no gateway socket (``_platform_has_sandbox``), so it keeps the TCP call.
        from kiro_crew import platform_compat
        from kiro_crew.cron_trigger import ALREADY_RUNNING_STATUS, trigger_cron_job_status
        from kiro_crew.sandbox_launch_mark import launched_in_sandbox

        identity: dict[str, str] = {}
        if launched_in_sandbox() and not platform_compat.IS_WINDOWS:
            from kiro_crew.mcp_core_parts.gateway import session_identity_headers
            from kiro_crew.mcp_core_parts.identity import require_strict_session_key

            identity = session_identity_headers(require_strict_session_key("cron trigger")[0])
        ok, msg, http_status = trigger_cron_job_status(
            args.job_id,
            port,
            secret_path,
            identity_headers=identity or None,
            via_socket=bool(identity),
        )
        # The success line is the command's output; a failure reason goes to
        # stderr like every other cron refusal.
        print(msg, file=sys.stdout if ok else sys.stderr)
        sel().log_api_access(
            caller="cli",
            operation="cron.trigger",
            outcome="allowed" if ok else "error",
            source="cli",
            resources=f"job_id={args.job_id}",
        )
        if not ok:
            # A busy job is worth retrying later, unlike a real failure, so it
            # gets its own code, 75 (EX_TEMPFAIL), a script can test without the text.
            sys.exit(75 if http_status == ALREADY_RUNNING_STATUS else 1)

    elif action == "history":
        # Local for the same facade reason as ``cron_trigger`` above.
        from kiro_crew.cli_cron_history import cron_history

        cron_history(svc, args)

    elif action == "preview":
        _cron_preview(args)


def _cron_preview(args: argparse.Namespace) -> None:
    """Dry-run a script cron with real MCP tools but suppressed hooks."""
    # Imported here (not at module top) to avoid a cron_script import cycle, and
    # because a module-level name would be served by the pinned cli_commands facade.
    from kiro_crew.cron_script import (
        Done,
        KeptMcpServers,
        McpToolError,
        Report,
        Skip,
        _keep_returned,
        _redact_deep,
        _scanned_tool_args,
        resolve_script_path,
    )
    from kiro_crew.sandbox import SandboxUnavailableError

    def _refuse(message: str, resources: str) -> NoReturn:
        sel().log_api_access(
            caller="cli",
            operation="cron.preview",
            outcome="denied",
            source="cli",
            resources=resources,
        )
        print(message, file=sys.stderr)
        sys.exit(1)

    # Resolve and validate script path (same validation as production cron runner:
    # format, existence, sensitive path, containment under ~/.kiro/crew/crons/)
    try:
        script_path, func_name = resolve_script_path(args.script)
    except (ValueError, FileNotFoundError, PermissionError, OSError, RuntimeError) as e:
        _refuse(f"Error: {e}", f"script={args.script} reason={type(e).__name__}")

    # The script check every scheduled run makes, before any of the script runs.
    if refusal := _vet_script_file(script_path):
        _refuse(refusal, f"script={script_path}:{func_name} reason=script_check")

    # Set env vars before loading module so top-level code can see them
    for kv in args.env or []:
        if "=" in kv:
            k, v = kv.split("=", 1)
            os.environ[k] = v

    # Load the script module
    spec = importlib.util.spec_from_file_location("_cron_preview_module", script_path)
    if spec is None or spec.loader is None:
        print(f"Error: cannot load {script_path}", file=sys.stderr)
        sys.exit(1)
    module = importlib.util.module_from_spec(spec)
    # Registered before exec, as the production child does: dataclasses resolves
    # a postponed annotation through sys.modules[cls.__module__].
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit) as e:
        # A script that fails to import (a syntax error, a missing module, a
        # ``sys.exit`` at module level) is the common case while debugging one:
        # report it like the function-error path below, not as a traceback through
        # the CLI or a silent exit, and still audit the run.
        sys.modules.pop(spec.name, None)
        print(f"Error: cannot load {script_path}: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
        sel().log_api_access(
            caller="cli",
            operation="cron.preview",
            outcome="error",
            source="cli",
            resources=f"script={script_path}:{func_name}",
        )
        sys.exit(1)
    func = getattr(module, func_name, None)
    if func is None:
        print(f"Error: function '{func_name}' not found in {script_path}", file=sys.stderr)
        sys.exit(1)
    if inspect.iscoroutinefunction(func):
        print(
            f"Error: function '{func_name}' is async; cron preview only supports synchronous functions",
            file=sys.stderr,
        )
        sys.exit(1)

    @dataclass
    class _PreviewJob:
        id: str = "preview-dry-run"

    class _LiveTestCtx:
        """Dry-run ctx: real MCP tools, suppressed hooks.

        Runs in-process (not sandboxed) unlike production's run_script_sandboxed.
        Acceptable because: scripts are constrained to ~/.kiro/crew/crons/ via
        resolve_script_path, and the command is user-initiated from their terminal."""

        def __init__(self, message: str):
            self.message = message
            self.job = _PreviewJob()
            # Bare on purpose: the preview presents no cron identity to its servers.
            self._kept_servers = KeptMcpServers()
            self._returned: dict[str, str] = {}
            # Set even when the script catches the error, so the end of the run can say why.
            self.nested_sandbox_refused = False

        def call_tool(self, server: str, tool: str, args: dict) -> str:
            # The argument scan, told what the same server returned earlier in the run, and
            # one server per name kept for the run, stopped by close() once the script
            # returns (same as production ScriptContext.call_tool)
            outcome = "ok"
            try:
                safe_args = _scanned_tool_args(server, tool, args, self._returned.get(server, ""))
                result = self._kept_servers.call_tool(server, tool, safe_args)
                _keep_returned(self._returned, server, result)
            except Exception as exc:
                outcome = "error"
                if isinstance(exc, McpToolError) and exc.returned:
                    _keep_returned(self._returned, server, exc.returned)
                if isinstance(exc, SandboxUnavailableError) and exc.kind == "foreign_sandbox":
                    self.nested_sandbox_refused = True
                raise
            finally:
                sel().log_tool_invocation(
                    session_key=f"cron:{self.job.id}",
                    tool_name=f"{server}/{tool}",
                    tool_kind="cron_preview_tool",
                    outcome=outcome,
                )
            return result

        def notify(self, text: str, **kwargs: object) -> dict:
            # Signature mirrors production ScriptContext.notify: scripts pass routing
            # kwargs (session="origin" is the documented way for a cron to reach the
            # chat that created it), so a positional-only stub made preview crash on
            # the one branch a monitor cron exists for. Redaction mirrors production
            # too -- this prints to the user's terminal, and kwargs values are
            # script-supplied. Returns an empty dict: nothing was delivered.
            safe_text = redact(text)
            safe_kwargs = json.loads(redact(json.dumps(kwargs))) if kwargs else {}
            routing = f" (kwargs: {safe_kwargs})" if safe_kwargs else ""
            print(f"[notify suppressed]: {safe_text}{routing}")
            return {}

        # Dry run: each session and crew-log call prints its redacted arguments instead
        # of reaching the gateway, and returns a stand-in of the shape production returns.
        def list_session_folders(self) -> list[dict]:
            self._suppressed("list_session_folders")
            return []

        def list_sessions(self) -> list[dict]:
            self._suppressed("list_sessions")
            return []

        def create_session_folder(self, name: str, *, parent_id: str = "") -> dict:
            self._suppressed("create_session_folder", name=name, parent_id=parent_id)
            return {"id": f"{self.job.id}-folder", "name": name, "parent_id": parent_id}

        def open_session(
            self,
            name: str = "",
            *,
            folder_id: str = "",
            agent: str = "",
            model: str = "",
            muted: bool = False,
            background: bool = False,
        ) -> str:
            from kiro_crew.cron_script import require_bool_arg, require_bool_muted

            self._suppressed(
                "open_session",
                name=name,
                folder_id=folder_id,
                agent=agent,
                model=model,
                muted=require_bool_muted(muted),
                background=require_bool_arg("background", background),
            )
            return f"{self.job.id}-slot"

        def send_to_session(self, slot: str, message: str) -> dict:
            self._suppressed("send_to_session", slot=slot, message=message)
            return {"ok": True, "slot": slot}

        def set_session_mode(self, slot: str, mode: str) -> dict:
            self._suppressed("set_session_mode", slot=slot, mode=mode)
            return {"ok": True, "mode": mode}

        def close_session(self, slot: str) -> dict:
            self._suppressed("close_session", slot=slot)
            return {"ok": True}

        def crew_log_append(self, type: str, data: dict, *, max_age_s: int | None = None) -> dict:
            self._suppressed("crew_log_append", type=type, data=data, max_age_s=max_age_s)
            recorded = {"type": type, "writer": f"cron:{self.job.id}", "member": ""}
            return {"ok": True, "recorded": recorded}

        def dashboard_read(self) -> dict:
            self._suppressed("dashboard_read")
            from kiro_crew.cron_script import empty_dashboard_read

            return empty_dashboard_read()

        @staticmethod
        def _suppressed(method: str, **fields: object) -> None:
            # Via JSON, as production sends it: a tuple is redacted, a set raises.
            print(f"[{method} suppressed]: {_redact_deep(json.loads(json.dumps(fields)))}")

        def close(self):
            self._kept_servers.close()

    ctx = _LiveTestCtx(message=args.message)
    outcome = "ok"
    try:
        func(ctx)
        print("\n✅ Completed (no exception raised)")
    except Skip:
        print("\n⏭️  Skip (nothing to report)")
    except Report as r:
        print(f"\n📢 Report:\n{r}")
    except Done as d:
        print(f"\n🏁 Done:\n{d}")
    except SystemExit as e:
        # A scheduled run's launcher child ends with the function, before its status
        # line, so the gateway files a failed run ("Bad output", or the exit code).
        outcome = "error"
        print(
            f"\n❌ Error: the function ended the process (SystemExit: {e.code!r}); "
            "a scheduled run reads that as a failed run. Return, or raise Skip, Done "
            "or Report, instead."
        )
        traceback.print_exc()
    except Exception as e:
        outcome = "error"
        print(f"\n❌ Error: {type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        ctx.close()
        sel().log_api_access(
            caller="cli",
            operation="cron.preview",
            outcome=outcome,
            source="cli",
            resources=f"script={script_path}:{func_name}",
        )
    if ctx.nested_sandbox_refused:
        print(
            "Note: ctx.call_tool failed because this preview runs inside a macOS sandbox, "
            "such as an agent's shell, and macOS cannot start an MCP server's own sandbox "
            "inside another one. Test the script with a one-shot cron_add job or cron_trigger, "
            "which the gateway runs, or preview it from your own terminal.",
            file=sys.stderr,
        )
    if outcome == "error":
        sys.exit(1)
