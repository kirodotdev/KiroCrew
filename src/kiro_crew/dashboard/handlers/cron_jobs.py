"""Creating, updating, enabling and deleting cron jobs.

The job routes (``POST /api/crons``, ``PATCH`` and ``DELETE /api/crons/{id}``, the
batch delete and the enable toggle) with their body cap, the one-shot ``at`` time
they resolve, the chat folder a job's tab is filed into, and ``POST /api/crons/tools``,
which runs a member session's cron tool call.

Served through :mod:`kiro_crew.dashboard.handlers.cron`, which callers and tests import and patch; this module
never imports it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from aiohttp import web

from kiro_crew import model_registry
from kiro_crew.config.fields import _coerce_bool
from kiro_crew.cron import (
    CronPendingMismatch,
    CronStoreBusy,
    CronStoreUnreadable,
    is_valid_timezone,
    never_fires_warning,
    parse_time_string,
)
from kiro_crew.cron_service.model import (
    validate_alert_after_failures,
    validate_auto_pause_after_failures,
)
from kiro_crew.cron_service.removed_runs import end_removed_runs
from kiro_crew.dashboard.cron_inject import (
    chat_folder_exists,
    chat_folder_move_refuses_store,
    chat_folder_refuses_store,
    move_cron_job_tab,
)
from kiro_crew.dashboard.cron_timeout_field import timeout_secs_from_body
from kiro_crew.dashboard.handlers import undo_identity_guard as undo_guard
from kiro_crew.dashboard.handlers._shared import (
    _owner_denial_response,
    require_owner_dashboard_request,
)
from kiro_crew.dashboard.handlers.cron_app_agent import (
    _app_tool_schedule_lacks_agent,
    _session_app,
)
from kiro_crew.dashboard.handlers.cron_shared import (
    _CRON_BUSY_BODY,
    _CRON_BUSY_STATUS,
    ROUTINE_OWNER_ONLY,
    _app_caller,
    _audit_app_cron,
    _cron_unreadable_response,
    _invalid_path_id_response,
    _refuse_foreign_app_job,
    _refuse_teammate_routine,
    _sel,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.token_auth_callers import effective_request_app
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.validation import (
    _MODEL_NAME_RE,
    CHANNEL_ID_RE,
    CHANNEL_MAX_LEN,
    CRON_ADD_SCHEMA,
    MAX_CRON_MESSAGE,
    MAX_SHORT_STRING,
    FieldSpec,
    ValidationError,
    validate_string_field,
)

from ._shared import (
    _redact_memory_field,
    guard_owner_surface_routes,
    read_bounded_json,
    resolve_lesson_memory_store,
)

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")


_T = TypeVar("_T")


# Byte ceiling for a cron create/update body. The message field is bounded at
# MAX_CRON_MESSAGE characters, and one character costs at most 12 bytes on the
# wire: a client may send it JSON-escaped, and an astral character escapes to a
# \uXXXX\uXXXX surrogate pair (12 bytes), wider than raw UTF-8's 4-byte max. So
# this bounds the largest message the field validator will accept; the 64 KB of
# headroom covers the remaining short fields. Explicit rather than the shared
# default because a maximal multibyte message legitimately exceeds 64 KB.
_MAX_CRON_BODY_BYTES = 12 * MAX_CRON_MESSAGE + 64 * 1024


# ── Cron jobs ──


def _schema_field(field_name: str) -> FieldSpec | None:
    """Return *field_name*'s :class:`FieldSpec` from ``CRON_ADD_SCHEMA``, or ``None``.

    Every limit this route applies to a one-shot field is read through here
    rather than restated, because the route's contract is that it validates the
    same bodies the ``cron_add`` tool does: a copied limit is a limit that drifts
    the moment the schema's is retuned, and the drift reappears as the divergence
    this route exists to close. That covers the numeric bounds AND ``at_time``'s
    length — a longer string than the tool accepts is how an oversized duration
    reaches the parser in the first place.
    """
    for spec in CRON_ADD_SCHEMA.fields:
        if spec.name == field_name:
            return spec
    return None


def _resolve_one_shot_at(
    body: dict[str, Any], tz_name: str = ""
) -> tuple[float | None, web.Response | None]:
    """Resolve a one-shot fire time from ``at`` / ``delay`` / ``at_time``.

    Returns ``(at_ts, None)`` on success — with ``at_ts`` ``None`` when the body
    names no one-shot at all, which is the recurring case and not an error — or
    ``(None, response)`` carrying a 400 the caller returns verbatim.

    Mirrors ``cron_add``'s **parser and precedence**: ``at`` (absolute epoch
    seconds) wins, then ``delay`` (seconds from now), then ``at_time`` (human
    string, parsed by the shared :func:`parse_time_string` in *tz_name* -- the
    body's own, already-validated ``timezone`` -- or the CONFIGURED timezone
    when the body names none), so a one-shot body means the same instant
    whichever door received it. The acceptance sets are NOT identical: the
    resolved-instant ceiling below is stricter than the tool, which bounds only
    its raw fields.

    Four things this refuses that the declared type alone would let through:

    * a bool for ``at``/``delay`` — ``isinstance(True, int)`` is true in Python,
      so a bare ``isinstance`` check would silently read ``True`` as ``1``;
    * a value ``float()`` cannot even represent. JSON integers are unbounded, and
      ``float(10**400)`` raises ``OverflowError`` — uncaught, that is a bare 500
      on a request that never reaches the store;
    * a non-finite float — ``json.loads`` accepts ``NaN`` and ``Infinity`` by
      default, and ``NaN`` defeats every comparison below (each is false), which
      would persist a job whose next run can never arrive;
    * a value outside the schema's own bounds. An unbounded far-future ``at`` is
      not merely a silly job: ``format_schedule`` renders it through
      ``datetime.fromtimestamp``, which raises above year 9999, and it does so
      inside the comprehension that serializes EVERY job — so one poisoned
      record turns the whole cron listing into a 500 until it is deleted by id.
      ``{"at": 1.75e12}`` (epoch MILLIseconds — the ordinary ``Date.now()``
      mistake) is exactly that shape, which is why the bound is enforced here
      rather than left to the store;
    * a time already gone, which would otherwise fire the moment the scheduler
      next ticks rather than when the caller asked.
    """

    def _number(field: str) -> tuple[float | None, web.Response | None]:
        spec = _schema_field(field)

        def refuse(why: str) -> tuple[None, web.Response]:
            return None, web.json_response(
                {"error": f"'{field}' {why}", "code": f"invalid_{field}"}, status=400
            )

        raw = body.get(field)
        if raw is None:
            return None, None
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return refuse("must be a number")
        try:
            val = float(raw)
        except OverflowError:
            # A JSON integer has no width limit, so this arrives from the wire.
            # Refused as out-of-range rather than propagating: it is by definition
            # past any ceiling the schema declares.
            return refuse("is too large")
        if not math.isfinite(val):
            return refuse("must be a finite number")
        lo = spec.min_val if spec else None
        hi = spec.max_val if spec else None
        if (lo is not None and val < lo) or (hi is not None and val > hi):
            return refuse(f"must be between {lo} and {hi}")
        return val, None

    at_ts, err = _number("at")
    if err is not None:
        return None, err
    if at_ts is None:
        delay, err = _number("delay")
        if err is not None:
            return None, err
        if delay is not None:
            at_ts = time.time() + delay
    if at_ts is None:
        # Length from the schema, not MAX_SHORT_STRING: a string longer than the
        # tool accepts is how an oversized relative duration ("in <hundreds of
        # digits> hours") reaches the parser, where the arithmetic overflows.
        at_time_spec = _schema_field("at_time")
        at_time_max = at_time_spec.max_len if at_time_spec and at_time_spec.max_len else 100
        try:
            at_time = validate_string_field(body, "at_time", max_len=at_time_max)
        except ValidationError as exc:
            return None, web.json_response(
                {"error": str(exc), "code": "invalid_at_time"}, status=400
            )
        if at_time:
            parsed = parse_time_string(at_time, tz_name)
            if isinstance(parsed, str):
                # parse_time_string reports failure as an already-prefixed
                # "Error: ..." string; strip the prefix so the JSON body is not
                # doubly labelled once the client reads `error`.
                return None, web.json_response(
                    {
                        "error": parsed.removeprefix("Error: "),
                        "code": "invalid_at_time",
                    },
                    status=400,
                )
            at_ts = parsed
    # The resolved instant carries the same ceiling as a raw ``at``, whatever
    # produced it. ``delay`` cannot escape its own bound, but ``at_time``'s
    # relative form has none — ``"in 999999999 hours"`` parses to a timestamp
    # ``datetime.fromtimestamp`` cannot render, which is the poisoned record that
    # 500s the listing. Bounding the raw fields alone would leave that door open.
    if at_ts is not None:
        at_spec = _schema_field("at")
        lo = at_spec.min_val if at_spec else None
        hi = at_spec.max_val if at_spec else None
        if (lo is not None and at_ts < lo) or (hi is not None and at_ts > hi):
            return None, web.json_response(
                {
                    "error": f"resolved time is outside the supported range ({lo} to {hi})",
                    "code": "at_out_of_range",
                },
                status=400,
            )
    if at_ts is not None and at_ts < time.time():
        return None, web.json_response(
            {"error": "requested time is in the past", "code": "at_in_past"},
            status=400,
        )
    return at_ts, None


def _slack_channel_of(state: DashboardState, session_key: str) -> str:
    """The channel of the Slack thread *session_key* names, by its live session, else ``""``.

    An engine that starts Crew's MCP servers itself hands them the session key alone, so
    the ``cron_add`` they forward can name no channel, and only this process knows it.
    """
    from kiro_crew.messaging.link import legacy_key

    if legacy_key(session_key) is None:
        return ""
    provider = state.sessions.get_provider(session_key)
    owning_channel = getattr(provider, "_owning_channel_id", None)
    channel = owning_channel() if callable(owning_channel) else ""
    return channel if isinstance(channel, str) else ""


async def api_cron_tools(request: web.Request) -> web.Response:
    """Run cron tools with ordinary authenticated session routing."""
    if request.get("internal_auth") is not True:
        return web.json_response(
            {
                "error": "An authenticated internal connection is required.",
                "code": "internal_auth_required",
            },
            status=403,
        )
    from kiro_crew.member_memory_auth import memory_request_identity

    actual, verified = await asyncio.to_thread(memory_request_identity, request)
    if not verified or not actual or actual != request.headers.get("X-Session-Key", ""):
        return web.json_response(
            {
                "error": "This caller's session could not be determined. "
                "Reopen the conversation and retry.",
                "code": "member_session_unverified",
            },
            status=403,
        )
    state = request.app["state"]
    # Capture canonical routing and mode once before tool dispatch.
    store, refusal = await resolve_lesson_memory_store(request, state, "cron.tools")
    if refusal is not None:
        return refusal
    body, error = await read_bounded_json(request, max_bytes=_MAX_CRON_BODY_BYTES)
    if error is not None:
        return error
    assert body is not None
    from kiro_crew import mcp_cron
    from kiro_crew.dashboard.session_control import (
        helper_bot_thread_key,
        is_person_tab,
        runs_as_bot_of,
    )
    from kiro_crew.mcp_caller import CallerContext, current_caller, set_current_caller
    from kiro_crew.mcp_shared import call_tool_with_logging

    name, arguments = body.get("name"), body.get("arguments")
    if (
        set(body) != {"name", "arguments"}
        or not isinstance(name, str)
        or name not in mcp_cron._list_tool_names()
        or not isinstance(arguments, dict)
    ):
        return web.json_response(
            {
                "error": "Provide a known cron tool and an arguments object.",
                "code": "invalid_cron_tool",
            },
            status=400,
        )
    from kiro_crew.dashboard.card_send import card_turn_cron_tool_refusal

    card_refusal = card_turn_cron_tool_refusal(request, actual, name)
    if card_refusal is not None:
        return card_refusal
    from kiro_crew.dashboard.shared_turn import shared_turn_cron_tool_refusal

    shared_refusal = shared_turn_cron_tool_refusal(request, actual, name)
    if shared_refusal is not None:
        return shared_refusal
    # The same rule as ``POST /api/crons``, for an agent that runs in an app's
    # session, scheduled run or background run and names a Bot in ``cron_add``,
    # or moves a job onto one with ``cron_update`` (whose only such argument is
    # ``agent``). Such a job carries no ``app:`` tag, so this is the only point
    # that judges it. Answered as the tool answers any refused create.
    app_caller = _app_caller(request)
    # The app a schedule is made for: the caller's claim, else the app the calling
    # session's record was captured for. A scheduled run of a job that ``cron_add``
    # made from an app's session carries no ``app:`` tag, so only its record names it.
    schedule_app = app_caller
    if not schedule_app and name in {"cron_add", "cron_update"}:
        schedule_app = await asyncio.to_thread(_session_app, actual)
    if schedule_app and name in {"cron_add", "cron_update"}:
        try:
            # Judge the same normalized values that the tool will store.
            arguments = mcp_cron._validate_args(name, arguments)
        except ValidationError:
            # Let dispatch return its usual validation error without judging identity.
            app_caller = schedule_app = ""
    if app_caller and (name == "cron_add" or (name == "cron_update" and "agent" in arguments)):
        from kiro_crew.cron_service.identity import app_schedule_names_bot

        named = [
            arguments.get("agent"),
            arguments.get("member_id") if name == "cron_add" else None,
        ]
        # An update is judged on the job it changes. A store this route cannot
        # reach, or an id it does not hold, is judged as a create from the maker:
        # the tool's own ownership check refuses a job that is not the maker's.
        crons = getattr(state, "crons", None)
        job_id = arguments.get("job_id")
        existing = (
            crons.get_job(job_id)
            if name == "cron_update" and crons is not None and isinstance(job_id, str)
            else None
        )
        if all(isinstance(value, str) or value is None for value in named) and (
            await asyncio.to_thread(
                app_schedule_names_bot,
                named[0] or "",
                named[1] or "",
                maker_session=actual,
                job=existing,
            )
        ):
            _audit_app_cron(
                app_caller, "cron.tools", "denied", "an app's schedule cannot run as a Bot"
            )
            return web.json_response(
                {
                    "result": "Error: an app's schedule cannot run as a Bot; name an agent of the app's own"
                }
            )
    if schedule_app and (name == "cron_add" or (name == "cron_update" and "agent" in arguments)):
        from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT

        refused = await _app_tool_schedule_lacks_agent(state, name, arguments, actual)
        if refused:
            _audit_app_cron(schedule_app, "cron.tools", "denied", APP_JOB_NEEDS_AGENT)
            return web.json_response({"result": f"Error: {APP_JOB_NEEDS_AGENT}"})

    from kiro_crew.dashboard import desktop_routine

    in_apps = name == "cron_add" and arguments.get("works_in_apps") is True
    not_in_apps = desktop_routine.refusal(state, actual, arguments) if in_apps else ""
    if in_apps:
        arguments = desktop_routine.own_fields(arguments)
    presented_token = request.headers.get("X-Session-Token", "")
    # Read while the verified caller's tab is open; cron_add records the answer. A
    # Bot's helper that runs as that Bot records the Bot's thread as the owner, so
    # that is the tab judged.
    bot_thread = helper_bot_thread_key(state, actual) if name == "cron_add" else ""
    if bot_thread and not await asyncio.to_thread(runs_as_bot_of, actual, bot_thread):
        bot_thread = ""
    caller_is_person_tab = name == "cron_add" and is_person_tab(state, bot_thread or actual)
    caller_channel = _slack_channel_of(state, actual) if name == "cron_add" else ""
    from kiro_crew.dashboard.cron_creator_agents import creating_agents, recorded_agents

    # Read on the loop, where the run registry is changed.
    agents = creating_agents(state, actual) if name == "cron_add" else ()
    if name == "cron_add" and not agents:
        agents = await asyncio.to_thread(recorded_agents, actual)
    loop = asyncio.get_running_loop()
    # An unreadable store loads as an EMPTY list, which the tools would answer as
    # "No cron jobs." or "job not found". Refresh first, then probe, so the probe
    # reads the latch that this same refresh set or cleared. cron_add already
    # refuses an unreadable store itself, after its channel-agent containment and
    # capability gate, so it keeps that order.
    store_refusal = not_in_apps
    if name == "cron_resume":
        try:  # the id the tool will use
            arguments = mcp_cron._validate_args(name, arguments)
        except ValidationError:
            arguments = {}  # the tool says what is missing
        owners = await _refuse_teammate_routine(request, str(arguments.get("job_id") or ""))
        if owners is not None:
            busy = _CRON_BUSY_BODY["error"]  # nobody could look whose job it is
            store_refusal = f"Error: {ROUTINE_OWNER_ONLY if owners.status == 403 else busy}"
    crons = getattr(state, "crons", None)
    if crons is not None and name != "cron_add":
        await crons.list_jobs_async(True)
        try:
            crons.raise_if_store_unreadable()
        except CronStoreUnreadable as exc:
            store_refusal = f"Error: {exc}"

    started = False

    def dispatch(refusal: str = "") -> str:
        nonlocal started
        started = True
        # A tool that calls back into the gateway (cron_add creating a missing
        # folder through POST /api/cron-folders) must name the same session
        # behind an attestation, or that route answers it as a caller it cannot
        # name. Forward the caller's own token, and only when it verifies to the
        # session this request was already verified as.
        token = ""
        if isinstance(presented_token, str) and presented_token:
            from kiro_crew.session_token_sig import verify_session_token

            if verify_session_token(presented_token) == actual:
                token = presented_token
        # ContextVars are isolated by the call's copied context. Restore the prior
        # value even on failure; no caller identity survives into a later request.
        previous = current_caller()
        set_current_caller(
            CallerContext(
                session_key=actual,
                session_type=actual.partition(":")[0],
                channel_id=caller_channel,
                from_gateway=True,
                session_token=token,
                person_tab=caller_is_person_tab,
                bot_thread_key=bot_thread,
                works_in_apps=in_apps,
                agents=agents,
            )
        )
        # The chat folder a cron_add/cron_update names is checked, held and its
        # tab moved on this route's loop, which this call reaches through here.
        route_call = mcp_cron.set_route_call(request, loop)
        try:
            refusal = refusal or store_refusal
            if refusal:
                # The same validated, audited boundary the tool call takes, so the
                # refusal is recorded as a failed invocation by this caller.
                return call_tool_with_logging(
                    name,
                    arguments,
                    mcp_cron._validate_args,
                    lambda _name, _args: refusal,
                    session_key=actual,
                    downstream_service="kirocrew-cron",
                )
            return mcp_cron._call_tool_locally(name, arguments)
        finally:
            mcp_cron.reset_route_call(route_call)
            set_current_caller(previous)

    from kiro_crew.dashboard.cron_tools_pool import run_cron_tool_call
    from kiro_crew.executors import CronQueueTimeout

    try:
        result = await run_cron_tool_call(dispatch)
    except Exception as exc:
        not_run = ""
        if isinstance(exc, CronQueueTimeout):
            not_run = (
                f"Error: the cron tool got no worker within {exc.waited:.0f}s and was not run."
            )
        else:
            logger.exception("Cron tool dispatch failed")
            if not started:  # the host refused the pool's threads, say
                not_run = "Error: the cron tool could not be given to a worker and was not run."
        if not_run:
            # The call never started, so record it here as this caller's failed
            # invocation, off the loop because the audit row is a write.
            try:
                await asyncio.to_thread(dispatch, not_run)
            except Exception:
                logger.exception("Recording a cron tool call that was not run failed")
        return web.json_response(
            {
                "error": "The cron tool did not finish. Check cron_list before retrying a mutation.",
                "code": "cron_tool_failed",
            },
            status=503,
        )
    # The tool removes through its own CronService, which holds none of this
    # gateway's runs, so the runs of the jobs it reports removed end here.
    if crons is not None:
        await end_removed_runs(crons, request.get(mcp_cron.REMOVED_JOB_IDS, ()))
    if in_apps and not result.startswith("Error"):
        result += desktop_routine.MADE
    state.push_refresh("crons")
    return web.json_response({"result": result})


def _resolve_chat_folder_id(
    state: DashboardState, value: object
) -> tuple[str, web.Response | None]:
    """Validate a submitted ``chat_folder_id``: ``(id, None)`` or ``("", 400)``.

    ONE validator for create and update, because the two halves of the check
    answer different questions and only one of them is a type check:

    * shape -- ``None`` means "not filed" (so a client can clear the field by
      sending null), anything non-string or over-cap is a 400, matching how
      ``folder_id`` is handled two fields over;
    * EXISTENCE -- an id naming no folder in the sidebar's tree is refused here,
      at save time. The runtime treats a dangling id as "not filed" by contract
      (a folder can be deleted after the job is saved, and a run must not fail
      over that), but a save is the one moment a person is present to be told.
      Accepting an unknown id would persist a setting whose only observable
      behaviour is a log line nobody reads.
    """
    if value is None:
        return "", None
    if not isinstance(value, str) or len(value) > MAX_SHORT_STRING:
        return "", web.json_response(
            {"error": "invalid chat_folder_id format", "code": "invalid_chat_folder_id"},
            status=400,
        )
    folder_id = value.strip()
    if not folder_id:
        return "", None
    if not chat_folder_exists(state, folder_id):
        return "", _unknown_chat_folder_response()
    return folder_id, None


def _unknown_chat_folder_response() -> web.Response:
    # Shown verbatim under the Schedule form's Save button, so it names the
    # next step rather than only the fact: the reader picked a folder that
    # has since been deleted, and the list they picked from is stale.
    return web.json_response(
        {
            "error": (
                "That chat folder does not exist. Retry the folder list and pick "
                "another, or choose not to file runs."
            ),
            "code": "unknown_chat_folder",
        },
        status=400,
    )


def _invalid_new_chat_per_run() -> web.Response:
    return web.json_response(
        {"error": "new_chat_per_run must be a boolean", "code": "invalid_new_chat_per_run"},
        status=400,
    )


#: The job flags this handler reads leniently: a non-bool is coerced with
#: ``bool(...)`` downstream, under which the string ``"false"`` is truthy and
#: would turn the flag ON. These four feed no cross-field refusal, so reading
#: ``"false"`` as ``False`` changes no request's accept/reject outcome -- only
#: the stored value, to the one the caller named. ``persistent_session`` is NOT
#: here: downstream refusals key on it (a chat folder needs it on, a
#: new-chat-per-run job needs it off), so flipping a string value there would
#: turn a request main answers 200 into a 400; that flag is warned about, never
#: coerced (see ``_warn_only_bool_flag``). ``enabled`` and ``new_chat_per_run``
#: 400 on a non-bool and are not here either.
_COERCED_BOOL_FLAGS = (
    "silent",
    "strict_schedule",
    "hide_in_chat",
    "minimal_context",
)


def _coerce_bool_flag(name: str, value: Any) -> tuple[Any, str | None]:
    """Read a bool-named flag leniently, warning rather than rejecting it.

    A real bool is returned unchanged with no warning. A string is read by
    ``config.fields._coerce_bool``, the shared reader of the spellings a hand
    edit produces (``"false"``, ``"0"``, ``"off"`` ... mean False), so a later
    ``bool(...)`` sees the intended value, not a truthy string; it carries a
    warning to send a JSON bool. Any other non-bool is returned unchanged, so the
    downstream ``bool(...)`` still decides it, also with a warning. Nothing is
    rejected.
    """
    if isinstance(value, bool):
        return value, None
    if isinstance(value, str):
        coerced = _coerce_bool(value, bool(value))
        return coerced, (
            f"{name} was the string {value!r}; read as {coerced}. Send a JSON "
            f"boolean (true/false), not a string."
        )
    return value, (
        f"{name} should be a JSON boolean (true/false); got {type(value).__name__}, "
        f"read with bool()."
    )


def _warn_only_bool_flag(name: str, value: Any) -> str | None:
    """A warning for a non-bool flag whose value this handler must NOT change.

    ``persistent_session`` feeds cross-field refusals, so its reading is left
    exactly as ``bool(...)`` decides it; this only tells the caller to send a
    JSON bool. A real bool earns no warning.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return (
            f"{name} was the string {value!r}; it is read with bool() "
            f"(a non-empty string is True). Send a JSON boolean (true/false)."
        )
    return f"{name} should be a JSON boolean (true/false); got {type(value).__name__}."


def _refuse_mate_home_chat_folder(
    request: web.Request,
    state: DashboardState,
    chat_folder_id: str,
    memory_store: str,
    operation: str,
    current_chat_folder_id: str = "",
    *,
    caller: str = "dashboard",
    source: str = "dashboard",
) -> web.Response | None:
    """A 403 ``mate_home_locked`` when the job's tab could never be filed in *chat_folder_id*.

    A mate's home and the folders inside it hold only that mate's sessions, and a
    job's tab runs on the job's memory store: a job on any other store would be
    saved with a folder its runs are never placed in. *current_chat_folder_id*
    is the folder an existing job is filed in: moving its tab out of a mate's
    home its store may not write is refused the same way. Refused here, while a
    person is present to be told, and recorded like the routes' other denials.
    *source* labels that row, and *caller* does when no app calls (an app is always named).
    """
    if not chat_folder_move_refuses_store(
        state, current_chat_folder_id, chat_folder_id, memory_store
    ):
        return None
    moving_out = not chat_folder_refuses_store(state, chat_folder_id, memory_store)
    app = _app_caller(request)
    resources = f"chat_folder_id={chat_folder_id}"
    if moving_out:
        resources += f",current_chat_folder_id={current_chat_folder_id}"
    try:
        _sel().log_api_access(
            caller=f"app:{app}" if app else caller,
            operation=operation,
            outcome="denied",
            source=source,
            resources=resources,
            error="mate_home_locked",
        )
    except Exception:  # pragma: no cover - audit must never change the outcome
        logger.debug("SEL audit for %s failed", operation, exc_info=True)
    error = (
        "This schedule's runs are filed in a Bot's folder, and only that Bot can " "move them out."
        if moving_out
        else "That chat folder belongs to a Bot, so this schedule's runs cannot be "
        "filed there. Pick another folder, or choose not to file runs."
    )
    return web.json_response({"error": error, "code": "mate_home_locked"}, status=403)


def _member_store(member_id: str) -> str:
    """The memory store a schedule bound to *member_id* runs on, or ``""``. Blocking.

    ``""`` (the person's) also for a member that does not resolve: the create
    refuses that member anyway, and ``""`` is kept out of every mate's home.
    """
    if not member_id:
        return ""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import resolve_member_execution

    try:
        execution = resolve_member_execution(KiroCrewConfig.load(), member_id)
    except Exception:
        return ""
    return execution.store.legacy_name


class _ChatFolderGone(Exception):
    """The job's chat folder was deleted before the save could commit."""


# Named by the path its callers reach it through, as before the split.
_ChatFolderGone.__module__ = "kiro_crew.dashboard.handlers.cron"


async def _persist_holding_folder(
    state: DashboardState, folder_id: str, persist: Callable[[], Awaitable[_T]]
) -> _T:
    """Run *persist* (a job write) while the folder-store lock is held.

    A job that names a chat folder is checked and written inside one hold of
    that lock, the lock the folder cleanup also takes to read saved jobs and
    delete. So either this save commits first and the cleanup sees the job, or
    the cleanup deletes first and the re-check here refuses the save. Without a
    folder there is nothing to exclude and the write runs as before.
    """
    if not folder_id:
        return await persist()

    async def _section(folders: list[dict[str, Any]]) -> _T:
        if not any(str(f.get("id")) == folder_id for f in folders):
            raise _ChatFolderGone()
        return await persist()

    return await state.hold_folders(_section)


def _with_schedule_warnings(
    body: dict[str, Any], job: Any, extra_warnings: list[str] | None = None
) -> dict[str, Any]:
    """Add a ``warnings`` list to a saved job's success body.

    Carries the never-fires schedule warning and any ``extra_warnings`` the
    route gathered (e.g. a bool flag that arrived as a string), merged into one
    list so a caller reads them all in one place.
    """
    warnings = list(extra_warnings or [])
    schedule = getattr(job, "schedule", None)
    warning = never_fires_warning(schedule) if schedule is not None else ""
    if warning:
        warnings.append(warning)
    if warnings:
        body["warnings"] = warnings
    return body


#: ``update_job`` kwargs that change what a job does or where it reports; the same
#: set as ``mcp_cron._AUTO_RESETTING_FIELDS`` (a test keeps the two equal).
_APP_AUTO_RESETTING_FIELDS = frozenset(
    {"message", "agent_id", "model", "cron_expr", "every_secs", "channel", "thread_ts"}
    | {"channel_type", "target_id"}
)

#: What ``PATCH /api/crons/{id}`` says when a body names ``enabled``, which it ignores.
_ENABLED_IGNORED_WARNING = (
    "'enabled' is not changed by this route; pause or resume the job with "
    "POST /api/crons/{id}/enable"
)


def _approval_write_refusal(value: object) -> web.Response | None:
    """The 400 answer to an invalid or ``approve_for_me`` job approval mode, else None."""
    from kiro_crew.cron_service.approval_modes import write_refusal

    bad = write_refusal(value)
    if bad is None:
        return None
    return web.json_response({"error": bad["error"], "code": bad["code"]}, status=400)


def _refuse_app_auto_approval(
    request: web.Request, approval_mode: object, operation: str
) -> web.Response | None:
    """Refuse an app token setting a grant (Trust or Reads) on a cron job.

    Trust (``auto``) approves every tool call the job's turns make with no person
    asked, and Reads its read-only ones. That is the person's call, so only the
    owner may set either, in any spelling (``approval_modes.requests_grant``); an
    app's job keeps waiting for a human. The test is the same truthy ``app`` claim
    that skips the owner gate, so no caller that skipped that gate can reach a
    grant here.
    """
    from kiro_crew.cron_service.approval_modes import requests_grant

    if not request.get("app") or not requests_grant(approval_mode):
        return None
    _audit_app_cron(_app_caller(request), operation, "denied", f"approval_mode={approval_mode}")
    return web.json_response(
        {
            "error": "approval_mode Trust and Reads can only be set by the owner, not an app",
            "code": "app_auto_approval_refused",
        },
        status=403,
    )


async def _channel_target_kwargs(
    request: web.Request, state: DashboardState, body: dict[str, Any]
) -> tuple[dict[str, str], web.Response | None]:
    """The job's ``channel_type``/``target_id`` from *body*, vetted like ``send_message``'s.

    ``({}, None)`` when the body names neither. A set pair passes the same four
    gates as an explicit-target send (``_vet_channel_target``), so a destination
    the job could never reach is refused when it is saved rather than at its
    first run; the send re-checks them under the job's own ``cron:<id>`` key.
    """
    if "channel_type" not in body and "target_id" not in body:
        return {}, None
    pair: dict[str, str] = {}
    for field in ("channel_type", "target_id"):
        raw = body.get(field) or ""
        if not isinstance(raw, str) or len(raw) > MAX_SHORT_STRING:
            return {}, web.json_response(
                {"error": f"invalid {field}", "code": "invalid_channel_target"}, status=400
            )
        pair[field] = raw.strip()
    if bool(pair["channel_type"]) != bool(pair["target_id"]):
        return {}, web.json_response(
            {
                "error": "channel_type and target_id are set together",
                "code": "invalid_channel_target",
            },
            status=400,
        )
    if pair["channel_type"]:
        # Function-local: the handlers package imports ``messaging`` after this
        # module, so a module-scope import would close a cycle.
        from kiro_crew.dashboard.handlers.messaging import _vet_channel_target

        refusal = await _vet_channel_target(
            state,
            pair["channel_type"],
            pair["target_id"],
            request_app=effective_request_app(state, request),
        )
        if refusal is not None:
            return {}, refusal
    return pair, None


def _target_session_refusal(error: str, code: str) -> tuple[str, web.Response]:
    return "", web.json_response({"error": error, "code": code}, status=400)


async def _resolve_target_session(
    request: web.Request,
    state: DashboardState,
    body: dict[str, Any],
    member_id: str,
    hide_in_chat: object,
) -> tuple[str, web.Response | None]:
    """The ``dashboard:<slot>`` key a new job also posts its result into.

    ``("", None)`` when the body names no ``session_key``. A bare slot name is
    read as ``dashboard:<slot>``; any other namespace is refused, because only a
    dashboard chat has a tab the delivery can write to. The chat must be open
    now and show its own conversation (not a channel's or another job's), and
    it must belong to the same member as the job: a job does not post into
    another member's chat. A hidden job has no chat delivery, so it cannot
    name one. An app cannot name a chat at all: where an agent turn's output
    lands is the owner's choice.
    """
    raw = body.get("session_key")
    if raw is None or raw == "":
        return "", None
    try:
        name = validate_string_field(body, "session_key", max_len=MAX_SHORT_STRING)
    except ValidationError as exc:
        return _target_session_refusal(str(exc), "invalid_session_key")
    if not name:
        return "", None
    if app := _app_caller(request):
        _audit_app_cron(app, "crons.create", "denied", "an app cannot name a target chat")
        return "", _owner_denial_response(request)
    key = name if ":" in name else f"dashboard:{name}"
    if not key.startswith("dashboard:"):
        return _target_session_refusal(
            "session_key must name a dashboard chat", "unsupported_session_namespace"
        )
    if len(key) > MAX_SHORT_STRING:
        return _target_session_refusal(
            f"session_key too long (max {MAX_SHORT_STRING})", "invalid_session_key"
        )
    if hide_in_chat:
        return _target_session_refusal(
            "a job hidden from chat cannot post into a chat", "hidden_job_cannot_target_session"
        )
    # Body-scope: keeps ``_held_by_another`` out of this module's names (the cron.py facade).
    from kiro_crew.dashboard.cron_inject import _held_by_another, shows_own_dashboard_session
    from kiro_crew.dashboard.slot_ownership import hold_for_chats

    if (held := await hold_for_chats(request, key)) is not None:
        return "", held
    slot = state.get_slot(key.removeprefix("dashboard:"))
    # Judged as delivery judges it: a chat an app or a script cron holds never receives the result,
    # and an unbound channel tab's transcript is the channel's, not this key's.
    if slot is None or not shows_own_dashboard_session(slot, key) or _held_by_another(slot):
        return _target_session_refusal("no such open chat", "unknown_session")
    from kiro_crew.execution_context import read_session_execution

    try:
        execution = await asyncio.to_thread(read_session_execution, key)
    except (OSError, ValueError):
        # An unreadable record, or an old chat with a member but no execution
        # context (MissingExecutionIdentity): its member cannot be checked.
        return _target_session_refusal("no such open chat", "unknown_session")
    session_member = (execution.member_id if execution is not None else None) or ""
    job_member = ""
    if member_id:
        # Body-scope: keeps the capture helper out of the cron.py facade's names.
        from kiro_crew.cron_service.identity import cron_capture_execution

        try:
            captured = await asyncio.to_thread(cron_capture_execution, "", "", "", member_id)
        except ValueError:
            # The locked store write repeats this resolution and returns its
            # established invalid_cron response without persisting the job.
            return key, None
        job_member = captured.member_id or ""
    if session_member != job_member:
        return _target_session_refusal(
            "that chat belongs to another member", "session_member_mismatch"
        )
    return key, None


async def api_crons_create(request: web.Request) -> web.Response:
    """POST /api/crons — create a cron job."""
    # Owner identity is a property of a dashboard-user request: ``app == ""`` is
    # the class ``is_owner_dashboard_request`` can rule on at all. An app token
    # carries a non-empty name and stays confined to its manifest's declared
    # paths by ``_enforce_app_scope`` -- ``POST /api/crons`` is one of those
    # declarable paths (see ``docs/app-kit/api-reference.md``). No
    # ``internal_auth`` clause: this route has no ``X-Internal-Secret`` caller,
    # and a clause naming one would exempt a future caller nobody reviewed.
    # The test is ``not app`` rather than ``app == ""``: an internal-secret
    # request carries no ``app`` key at all, and must meet the owner gate too
    # (same shape as the file and workflow routes) -- this and the sibling
    # delete/batch-delete/update/enable gates below.
    if not request.get("app"):
        # Body-scope import, like the sibling gates in this package
        # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
        # reaches back into sibling handler modules, so importing the helper at
        # module scope from here would close a cycle.
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        owner_denied = await require_owner_dashboard_request(request, "crons.create")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    # Per-route cap: the body carries the job's full agent message/prompt text,
    # whose field bound (MAX_CRON_MESSAGE chars) can exceed the shared 64 KB
    # default in multibyte UTF-8 -- _MAX_CRON_BODY_BYTES sizes the ceiling to it.
    body, body_err = await read_bounded_json(request, max_bytes=_MAX_CRON_BODY_BYTES)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    if "hook" in body:
        # A hook job runs an app's own backend hook; only that app makes one, through
        # ctx.cron or its app.json (``cron_service.fields.check_hook_job``).
        from kiro_crew.cron_service.fields import HOOK_JOB_APP_ONLY

        return web.json_response(
            {"error": HOOK_JOB_APP_ONLY, "code": "hook_job_app_only"}, status=400
        )
    # Type-validate every string field BEFORE calling string methods on it.
    # A JSON array/dict/int in these fields would otherwise raise AttributeError
    # (.strip() on a non-str) -> HTTP 500. validate_string_field enforces
    # isinstance(str), sanitizes, and bounds length, mirroring the MCP
    # CRON_ADD_SCHEMA so the REST + tool paths validate identically.
    # A malformed approval mode (not a string, or longer than any mode) gets its own
    # code, as PATCH gives it; any other string is sanitized below and checked
    # after, and a null is omitted, as before.
    _raw_mode = body.get("approval_mode")
    if _raw_mode is not None and (not isinstance(_raw_mode, str) or len(_raw_mode) > 16):
        return web.json_response(
            {"error": "invalid approval_mode", "code": "invalid_approval_mode"}, status=400
        )
    try:
        name = validate_string_field(body, "name", required=True, max_len=MAX_SHORT_STRING)
        message = validate_string_field(body, "message", max_len=MAX_CRON_MESSAGE)
        schedule = validate_string_field(body, "schedule", max_len=100)
        cron_expr = validate_string_field(body, "cron", max_len=100) or None
        channel = validate_string_field(body, "channel", max_len=CHANNEL_MAX_LEN) or None
        approval_mode = validate_string_field(body, "approval_mode", max_len=16)
        timezone_val = validate_string_field(body, "timezone", max_len=50)
        agent_id = validate_string_field(body, "agent", max_len=MAX_SHORT_STRING)
        source_preset = validate_string_field(body, "source_preset", max_len=MAX_SHORT_STRING)
        source_template_prompt = validate_string_field(
            body, "source_template_prompt", max_len=MAX_CRON_MESSAGE
        )
        member_id = validate_string_field(body, "member_id", max_len=MAX_SHORT_STRING)
    except ValidationError as exc:
        # A field PATCH validates too gets PATCH's code (it reads no ``schedule``). ``cron``
        # is spelled out: ``invalid_cron`` is any refusal by the store, on both routes.
        field = "cron_expression" if exc.field == "cron" else exc.field
        return web.json_response({"error": str(exc), "code": f"invalid_{field}"}, status=400)
    if not name or not message:
        return web.json_response(
            {"error": "name and message required", "code": "invalid_message"}, status=400
        )
    every = body.get("every")
    if not every and not cron_expr and schedule:
        # Treat schedule string as cron expr if 5-field, else as interval
        cron_expr = schedule if len(schedule.split()) == 5 else None
    # One-shot scheduling, mirroring cron_add's `at` / `delay` / `at_time`.
    # Precedence matches the tool exactly (`at` wins, then `delay`, then
    # `at_time`) so the same request body cannot mean two different instants
    # depending on which entry point received it. The timezone is checked first
    # because it is the zone an `at_time` clock time is read in.
    if timezone_val and not is_valid_timezone(timezone_val):
        safe_tz, _ = redact_credentials(redact_exfiltration_urls(timezone_val)[0])
        return web.json_response(
            {"error": f"invalid timezone: {safe_tz!r}", "code": "invalid_timezone"}, status=400
        )
    # A "local" (or default) clock time is read in the host's zone: have it read
    # before the clock becomes a stored instant, which nothing corrects later.
    from kiro_crew.host_timezone import ensure_host_timezone

    await ensure_host_timezone()
    at_ts, at_err = _resolve_one_shot_at(body, timezone_val)
    if at_err is not None:
        return at_err
    if channel and not CHANNEL_ID_RE.fullmatch(channel):
        return web.json_response(
            {"error": "invalid channel ID format", "code": "invalid_channel"}, status=400
        )
    channel_target, channel_target_err = await _channel_target_kwargs(request, state, body)
    if channel_target_err is not None:
        return channel_target_err
    if (bad_mode := _approval_write_refusal(approval_mode)) is not None:
        return bad_mode
    if (refused := _refuse_app_auto_approval(request, approval_mode, "crons.create")) is not None:
        return refused
    silent = body.get("silent", False)
    strict_schedule = body.get("strict_schedule", False)
    # ``False`` creates the job already paused in the one locked write, so a
    # caller that must never leave it running (an imported crewmate's cron)
    # has no enabled-then-paused window. Only a real bool is honoured.
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "invalid_enabled"}, status=400
        )
    if not isinstance(body.get("wait_for_host_sign_in", True), bool):
        return web.json_response(
            {
                "error": "wait_for_host_sign_in must be a JSON boolean",
                "code": "invalid_wait_for_host_sign_in",
            },
            status=400,
        )
    hide_in_chat = body.get("hide_in_chat", False)
    # A job created on a full context pays for memory, lessons, steering, skills
    # and prior history on every wake, whether or not the wake had anything to
    # do. The store and the tool path carry this flag, and this handler reads
    # it too, so a job created from the dashboard can opt out of that cost.
    minimal_context = body.get("minimal_context", False)
    # Whether every run resumes one long-lived ``cron:<job_id>`` session (the
    # store's and the tool path's default) or gets a fresh one. Defaults to True
    # here too, so a client that never sends the field keeps creating the same
    # persistent jobs it always did; only an explicit False opts a job out.
    # One chat tab per run, on that run's own session: implies a fresh session
    # per run when the client does not say otherwise.
    new_chat_per_run = body.get("new_chat_per_run", False)
    if not isinstance(new_chat_per_run, bool):
        return _invalid_new_chat_per_run()
    persistent_session = body.get("persistent_session", not new_chat_per_run)
    # Read the four side-effect-free flags leniently: a real bool is unchanged,
    # "true"/"false" is read as the bool it names, and any other non-bool keeps
    # the bool() reading the record build below applies. persistent_session is
    # only warned about -- it feeds cross-field refusals, so changing a string
    # reading could newly reject a request main answers 200. A string or odd
    # value adds a warning to the success body; nothing is rejected.
    flag_warnings: list[str] = []
    _create_flags = dict(
        zip(_COERCED_BOOL_FLAGS, (silent, strict_schedule, hide_in_chat, minimal_context))
    )
    for _flag_name, _flag_value in _create_flags.items():
        if _flag_name not in body:
            continue
        _coerced, _warn = _coerce_bool_flag(_flag_name, _flag_value)
        _create_flags[_flag_name] = _coerced
        if _warn:
            flag_warnings.append(_warn)
    silent = _create_flags["silent"]
    strict_schedule = _create_flags["strict_schedule"]
    hide_in_chat = _create_flags["hide_in_chat"]
    minimal_context = _create_flags["minimal_context"]
    if "persistent_session" in body:
        _ps_warn = _warn_only_bool_flag("persistent_session", persistent_session)
        if _ps_warn:
            flag_warnings.append(_ps_warn)
    timeout_secs, timeout_err = timeout_secs_from_body(body)
    if timeout_err is not None:
        return timeout_err
    # The two failure limits take the PATCH contract: checked before anything is
    # written, so a bad value is a 400 the form can name, and ``null`` is refused
    # rather than read as "use the default". An absent key keeps the default.
    failure_limits: dict[str, int] = {}
    for limit_field, validate_limit in (
        ("auto_pause_after_failures", validate_auto_pause_after_failures),
        ("alert_after_failures", validate_alert_after_failures),
    ):
        if limit_field not in body:
            continue
        try:
            failure_limits[limit_field] = validate_limit(body[limit_field])
        except ValueError as exc:
            return web.json_response(
                {"error": str(exc), "code": f"invalid_{limit_field}"}, status=400
            )
    # Same folder_id contract as PATCH /api/crons/{id}: string or null → "",
    # anything else is a 400 so the two entry points cannot diverge.
    folder_id = body.get("folder_id", "")
    if folder_id is None:
        folder_id = ""
    elif not isinstance(folder_id, str) or len(folder_id) > MAX_SHORT_STRING:
        return web.json_response(
            {"error": "invalid folder_id format", "code": "invalid_folder_id"},
            status=400,
        )
    # The CHAT folder the job's tab is filed into -- a different tree from
    # folder_id's, which groups the job's row on the Schedule page.
    chat_folder_id, chat_folder_err = _resolve_chat_folder_id(state, body.get("chat_folder_id"))
    if chat_folder_err is not None:
        return chat_folder_err
    # Validate model BEFORE add_job so an invalid value never leaves an
    # orphaned job behind (a retried create would then duplicate it).
    model_raw = body.get("model")
    if model_raw is not None and not isinstance(model_raw, str):
        # A numeric/bool JSON `model` would raise AttributeError on .strip()
        # (HTTP 500); reject it as a clean 400 instead.
        return web.json_response(
            {"error": "invalid model format", "code": "invalid_model"}, status=400
        )
    model_val = (model_raw or "").strip()
    if model_val:
        if len(model_val) > MAX_SHORT_STRING or not _MODEL_NAME_RE.match(model_val):
            return web.json_response(
                {"error": "invalid model format", "code": "invalid_model"}, status=400
            )
        # No membership gate: the model dropdown is sourced from the live
        # kiro-cli `--list-models` (via /api/models), not the claude_code
        # registry family, so any well-formed id the CLI advertises is valid.
        # Matches the chat model path (which also skips membership); the
        # runtime is model-agnostic with a gateway fallback. Only normalize
        # the "auto" inherit sentinel below.
        resolved_model = model_registry.to_provider_id(model_val, "claude_code")
        if resolved_model == "":
            # "auto" sentinel (canonical key with no pinned provider id):
            # explicit inherit — same as leaving model unset.
            model_val = ""
    # Build the job FULLY-FORMED in a single locked add_job_async transaction.
    # Passing every optional field into the locked build+persist (rather than
    # mutating the returned job and calling a bare, unlocked `_save()`) closes
    # the data-loss race: two concurrent creates could interleave at the
    # `await`, and the unlocked save could overwrite the other request's job.
    # The UI resolves a member pick to ``member_id`` client-side, but a scripted
    # POST can still send a member NAME in ``agent``; resolve the split here so
    # that path records a member selection too, not a template id the cron chat's
    # reply path cannot bind. An explicit ``member_id`` is left as the caller set it.
    # The split reads the member roster from the configuration on disk, so it runs
    # on a worker thread and never holds the event loop.
    from kiro_crew.cron_service.identity import (
        APP_JOB_NEEDS_AGENT,
        app_schedule_lacks_agent,
        app_schedule_names_bot,
        split_cron_agent_member,
    )

    # An app does not reach a Bot's own memory or chat by naming the Bot, the rule
    # the App Kit SDK's create holds (``apps.cron_sdk``). Refused before the split
    # records a member selection, with the answer an app gets on these routes for
    # a job that is not its own.
    app_caller = _app_caller(request)
    names_bot = False
    if app_caller:
        names_bot = await asyncio.to_thread(app_schedule_names_bot, agent_id or "", member_id or "")
    if names_bot:
        _audit_app_cron(
            app_caller, "crons.create", "denied", "an app's schedule cannot run as a Bot"
        )
        return _owner_denial_response(request)
    # Every job this route makes starts a model turn, and one that names no agent
    # would run on the owner's default agent with all of the owner's tools.
    if app_caller and app_schedule_lacks_agent(agent_id or "", member_id or ""):
        _audit_app_cron(app_caller, "crons.create", "denied", APP_JOB_NEEDS_AGENT)
        return web.json_response(
            {"error": APP_JOB_NEEDS_AGENT, "code": "app_cron_agent_required"}, status=400
        )
    agent_id, member_id = await asyncio.to_thread(
        split_cron_agent_member, agent_id or "", member_id or ""
    )
    # Kept out of a mate's home even as the person; the member is resolved only
    # when the folder is in one.
    if chat_folder_refuses_store(state, chat_folder_id, ""):
        refused = _refuse_mate_home_chat_folder(
            request,
            state,
            chat_folder_id,
            await asyncio.to_thread(_member_store, member_id or ""),
            "crons.create",
        )
        if refused is not None:
            return refused
    target_session_key, target_err = await _resolve_target_session(
        request, state, body, member_id or "", hide_in_chat
    )
    if target_err is not None:
        return target_err
    add_kwargs: dict[str, Any] = {
        "channel": channel,
        **channel_target,
        "target_session_key": target_session_key,
        "agent_id": (agent_id or ""),
        "member_id": member_id or "",
        "model": model_val,
        "silent": bool(silent),
        "timezone": (timezone_val or ""),
        "strict_schedule": bool(strict_schedule),
        # Only False changes anything: omitted waits, as every job did.
        "wait_for_host_sign_in": body.get("wait_for_host_sign_in") is not False,
        "hide_in_chat": bool(hide_in_chat),
        "minimal_context": bool(minimal_context),
        "persistent_session": bool(persistent_session),
        "new_chat_per_run": new_chat_per_run,
        # The store refuses anything but "resume" or "fresh" with a 400.
        "on_tab_close": body.get("on_tab_close", "resume"),
        "folder_id": folder_id,
        "chat_folder_id": chat_folder_id,
        # Dashboard-only template provenance (see CronJob.source_preset). The
        # prompt SNAPSHOT is what makes the Schedule-page "template updated"
        # hint attributable: comparing it against the template's current prompt
        # detects a template that moved, distinct from a user who edited their
        # own copy. Both "" for a blank create. Never gate execution.
        "source_preset": (source_preset or ""),
        "source_template_prompt": (source_template_prompt or ""),
    }
    if approval_mode:
        add_kwargs["approval_mode"] = approval_mode
    if not enabled:
        add_kwargs["enabled"] = False
    if timeout_secs is not None:
        add_kwargs["timeout_secs"] = timeout_secs
    add_kwargs.update(failure_limits)
    # An app token's job is stamped as that app's, exactly as ``CronSDK`` stamps
    # it: without the stamp every later reader (the app's own PATCH/DELETE, the
    # cron session's scope, the disabled-app fire gate, uninstall cleanup) takes
    # the job for the person's. Host-written from the verified claim, never the
    # body, so an app cannot claim another's jobs.
    app_claim = request.get("app")
    if isinstance(app_claim, str) and app_claim:
        from kiro_crew.apps.cron_sdk import owner_tag

        add_kwargs["created_by"] = owner_tag(app_claim)
    # Which schedule this job carries. Resolved to kwargs FIRST, then handed to a
    # single add_job_async call: one call site means the store-failure handling
    # below is written once and cannot drift between the three schedule shapes.
    schedule_kwargs: dict[str, Any]
    if every:
        from kiro_crew.dashboard.body_numbers import body_int

        try:
            every = body_int(every)
        except (ValueError, TypeError):
            return web.json_response(
                {"error": "'every' must be an integer", "code": "invalid_every"}, status=400
            )
        from kiro_crew.cron_service.fields import refuse_every_past_ceiling

        try:
            # An app's own request keeps what main accepted (_app_caller, cron_shared.py).
            if not _app_caller(request):
                refuse_every_past_ceiling(every)
        except ValueError as exc:
            return web.json_response({"error": str(exc), "code": "invalid_every"}, status=400)
        schedule_kwargs = {"every_secs": every}
        if cron_expr:
            # Both arrived; `every` is the one this route has always used, so the
            # job keeps it, but cron_add would have used the expression instead,
            # and a caller must not learn that only from the job it gets back.
            flag_warnings.append(
                f"'cron' ({cron_expr!r}) was ignored because 'every' was also given; "
                "this job runs on the 'every' interval"
            )
    elif cron_expr:
        schedule_kwargs = {"cron_expr": cron_expr}
    elif at_ts is not None:
        # One-shot: `delete_after_run` is derived here rather than accepted from
        # the body, exactly as cron_add derives it (`delete_after_run=bool(at_ts)`).
        # A caller-supplied flag would allow a job with a single fire time that
        # never leaves the store, which the scheduler has no way to run again.
        schedule_kwargs = {"at_ts": at_ts, "delete_after_run": True}
    else:
        return web.json_response(
            {
                "error": "schedule, every, cron, at, delay, or at_time required",
                "code": "missing_schedule",
            },
            status=400,
        )
    if at_ts is not None and "at_ts" not in schedule_kwargs:
        # The repeating schedule won, as in cron_add, which says so in these words.
        from kiro_crew.cron_service.schedule import ONE_SHOT_TIME_IGNORED_WARNING

        flag_warnings.append(ONE_SHOT_TIME_IGNORED_WARNING)
    try:
        job = await _persist_holding_folder(
            state,
            chat_folder_id,
            lambda: state.crons.add_job_async(name, message, **schedule_kwargs, **add_kwargs),
        )
    except _ChatFolderGone:
        return _unknown_chat_folder_response()
    except CronStoreBusy:
        return web.json_response(_CRON_BUSY_BODY, status=_CRON_BUSY_STATUS)
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    except ValueError as exc:
        # Member binding is validated inside the locked transaction, before
        # append/save. Surface that refusal for every schedule form without
        # publishing a success refresh or retrying against Global memory.
        return web.json_response(
            {"error": _redact_memory_field(str(exc)), "code": "invalid_cron"}, status=400
        )
    state.push_refresh("crons")
    from kiro_crew.dashboard.change_cards import cron_job_revision

    # The fingerprint of the job as this write made it: a card step records it,
    # so its Undo's baseline is what the card made, not a later edit.
    created: dict[str, Any] = {"ok": True, "id": job.id, "revision": cron_job_revision(job)}
    job_schedule = getattr(job, "schedule", None)
    if every and job_schedule is not None:
        from kiro_crew.cron_service.schedule import raised_interval_warning

        if raised := raised_interval_warning(every, job_schedule):
            flag_warnings.append(raised)
    return web.json_response(_with_schedule_warnings(created, job, flag_warnings))


async def api_cron_delete(request: web.Request) -> web.Response:
    """DELETE /api/crons/{id} — remove a cron job."""
    if not request.get("app"):
        owner_denied = await require_owner_dashboard_request(request, "crons.delete")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.delete")
    if app_denied is not None:
        return app_denied
    from kiro_crew.dashboard.handlers.change_cards import REQ_CARD_UNDO_CRON_EXPECT

    expected_revision = request.get(REQ_CARD_UNDO_CRON_EXPECT)
    try:
        if isinstance(expected_revision, str):
            # Card Undo of a schedule it created: delete only while the job
            # still fingerprints to what the card left, compared under the
            # cron store lock so an edit another tab landed after the Undo's
            # snapshot check cannot be clobbered.
            from kiro_crew.dashboard.change_cards import cron_job_revision

            outcome = await state.crons.remove_job_if_async(
                job_id,
                expected_revision=expected_revision,
                revision_of=cron_job_revision,
                actor=_removal_actor(request),
                source="api_cron_delete",
            )
            if outcome == "changed":
                return web.json_response(
                    {
                        "error": "this changed after the card was applied; undo refused",
                        "code": "changed_since_apply",
                    },
                    status=409,
                )
            ok = outcome == "removed"
        else:
            ok = await state.crons.remove_job_async(
                job_id, actor=_removal_actor(request), source="api_cron_delete"
            )
    except CronStoreBusy:
        return web.json_response(_CRON_BUSY_BODY, status=_CRON_BUSY_STATUS)
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    if ok:
        # The row takes its Cancel run button with it, so a run still in flight is
        # ended here as Cancel run ends it, rather than running on to its timeout.
        await end_removed_runs(state.crons, [job_id])
        state.push_refresh("crons")
    return web.json_response({"ok": ok})


def _removal_actor(request: web.Request) -> str:
    """Who asked for a removal: ``app:<name>`` for a verified app token, else the dashboard.

    The cron service records a person's delete of an app job so the app's next
    registration does not bring it back; an app's removal of its own job is not
    such a choice, so it must reach the service under the app's own name.
    """
    app_claim = request.get("app")
    if isinstance(app_claim, str) and app_claim:
        from kiro_crew.apps.cron_sdk import owner_tag

        return owner_tag(app_claim)
    return "dashboard"


# Guardrail: cap batch size so a runaway/hostile payload can't pin the event
# loop deleting thousands of jobs (each remove_job is a sync save + async
# history delete). 500 comfortably exceeds any realistic schedule list.
_MAX_BATCH_DELETE = 500


async def api_cron_batch_delete(request: web.Request) -> web.Response:
    """DELETE /api/crons — remove multiple cron jobs in one call.

    Body: ``{"ids": ["<job_id>", ...]}``. Each id is removed independently so a
    missing/already-deleted id (e.g. a stale UI selection, or a concurrent
    delete) lands in ``failed`` rather than aborting the whole batch. History is
    purged per successfully-removed job, mirroring the single-delete path, and a
    single ``crons`` refresh is pushed after the batch instead of one per id.
    """
    if not request.get("app"):
        owner_denied = await require_owner_dashboard_request(request, "crons.batch_delete")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    # Default cap: the body is a bounded list of short job ids.
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        return web.json_response({"error": "ids must be a non-empty array"}, status=400)
    if not all(isinstance(i, str) for i in ids):
        return web.json_response({"error": "ids must be an array of strings"}, status=400)
    # De-duplicate while preserving order (a select-all + click race can send dupes).
    unique_ids = list(dict.fromkeys(ids))
    if len(unique_ids) > _MAX_BATCH_DELETE:
        return web.json_response({"error": f"too many ids (max {_MAX_BATCH_DELETE})"}, status=400)
    app_denied = await _refuse_foreign_app_job(request, state, unique_ids, "crons.batch_delete")
    if app_denied is not None:
        return app_denied
    deleted: list[str] = []
    failed: list[str] = []
    try:
        # remove_jobs runs the WHOLE batch under one file lock with one
        # reload/serialize/save — and offloads that disk work to a worker
        # thread (no-blocking-call-on-event-loop; slow/network storage would
        # otherwise stall chat + heartbeat). Only its _arm_timer() step runs
        # back on the loop (asyncio.create_task needs it): moving it off-loop
        # would raise AFTER the on-disk delete and leave the scheduler timer
        # cancelled.
        deleted, failed = await state.crons.remove_jobs(
            unique_ids, actor=_removal_actor(request), source="api_cron_batch_delete"
        )
    except Exception:
        # The batch itself raised (unexpected) — report everything as failed.
        logger.warning("Batch delete failed", exc_info=True)
        failed = unique_ids
        deleted = []
    if deleted:
        # As in api_cron_delete: a deleted job's run in flight ends with it.
        await end_removed_runs(state.crons, deleted)
        state.push_refresh("crons")
    # ok reflects whether anything was actually deleted — consistent with the
    # single-delete endpoint (ok:false when the job didn't exist) and the audit
    # line above, so callers can detect a fully-failed batch without inspecting
    # the arrays.
    return web.json_response({"ok": len(deleted) > 0, "deleted": deleted, "failed": failed})


#: Settings a Crew API schedule's run does not read: it runs as that API's own turn
#: on a session of its own (``dashboard.crew_api_schedule_runs``), kept as its
#: Response, with no chat tab, model override, minimal context, channel delivery,
#: auto-approval (every tool call of an app's turn waits for the owner) or session
#: kept across runs.
_CREW_API_SCHEDULE_UNUSED = (
    "approval_mode",
    "persistent_session",
    "on_tab_close",
    "hide_in_chat",
    "new_chat_per_run",
    "minimal_context",
    "model",
    "channel",
    "channel_type",
    "target_id",
    "chat_folder_id",
)


async def _refuse_crew_api_schedule_settings(
    state: DashboardState, job_id: str, body: dict[str, Any]
) -> web.Response | None:
    """A 400 naming the first setting *body* changes that a Crew API schedule ignores.

    The Schedule page saves every field of its form, so a field sent with the value
    the job already holds is no change and passes; only a new value is refused, as
    a setting saved and then silently not used is worse than a clear refusal.
    """
    asked = [name for name in _CREW_API_SCHEDULE_UNUSED if name in body]
    if not asked:
        return None
    from kiro_crew.dashboard import crew_api_schedule_runs

    # The cached job, no disk read: a Crew API schedule is made by this gateway.
    # A store that offers no cached read (a stand-in) has no Crew API schedule.
    get_job = getattr(getattr(state, "crons", None), "get_job", None)
    job = get_job(job_id) if callable(get_job) else None
    if job is None or not crew_api_schedule_runs.is_schedule_job(job):
        return None
    for name in asked:
        held = getattr(job, name, None)
        sent = body[name]
        if isinstance(held, bool):
            if name in _COERCED_BOOL_FLAGS:
                changed = bool(_coerce_bool_flag(name, sent)[0]) is not held
            else:
                # Stored by truthiness downstream ("false" saves True): only a JSON
                # bool equal to the held value is no change.
                changed = not isinstance(sent, bool) or sent is not held
        else:
            changed = (sent or "") != (held or "")
        if changed:
            return web.json_response(
                {
                    "error": f"a Crew API schedule does not use '{name}'",
                    "code": "unsupported_for_crew_api_schedule",
                    "field": name,
                },
                status=400,
            )
    return None


async def api_cron_update(request: web.Request) -> web.Response:
    """PATCH /api/crons/{id} — update a cron job (partial)."""
    if not request.get("app"):
        owner_denied = await require_owner_dashboard_request(request, "crons.update")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.update")
    if app_denied is not None:
        return app_denied
    # Per-route cap: a partial update can carry the job's full agent
    # message/prompt text, whose field bound (MAX_CRON_MESSAGE chars) can
    # exceed the shared 64 KB default in multibyte UTF-8. The helper also owns
    # the non-object 400: a syntactically valid scalar or array parses fine
    # and then has no .get, so the field reads below would raise
    # AttributeError and surface as a 500.
    body, body_err = await read_bounded_json(request, max_bytes=_MAX_CRON_BODY_BYTES)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    unused = await _refuse_crew_api_schedule_settings(state, job_id, body)
    if unused is not None:
        return unused
    # These text fields are normalized below with ``(value or "").strip()``, so
    # a truthy non-string would raise AttributeError there. A falsy one still
    # reads as "" (cleared), as before.
    for text_field, code in (
        ("agent", "invalid_agent"),
        ("agent_id", "invalid_agent"),
        ("channel", "invalid_channel"),
        ("timezone", "invalid_timezone"),
    ):
        if text_field == "agent_id" and "agent" in body:
            continue  # ``agent`` wins and ``agent_id`` is never read
        raw_text = body.get(text_field)
        if raw_text and not isinstance(raw_text, str):
            return web.json_response(
                {"error": f"'{text_field}' must be a string", "code": code}, status=400
            )
    kwargs: dict[str, Any] = {}
    for key in (
        "name",
        "message",
        "channel",
        "approval_mode",
        "silent",
        "strict_schedule",
        "hide_in_chat",
        "minimal_context",
        "persistent_session",
        "new_chat_per_run",
        "on_tab_close",
        "folder_id",
        "chat_folder_id",
    ):
        if key in body:
            kwargs[key] = body[key]
    if "wait_for_host_sign_in" in body:
        if not isinstance(body["wait_for_host_sign_in"], bool):
            return web.json_response(
                {
                    "error": "wait_for_host_sign_in must be a JSON boolean",
                    "code": "invalid_wait_for_host_sign_in",
                },
                status=400,
            )
        kwargs["wait_for_host_sign_in"] = body["wait_for_host_sign_in"]
    if "approval_mode" in kwargs:
        if (bad_mode := _approval_write_refusal(kwargs["approval_mode"])) is not None:
            return bad_mode
    refused = _refuse_app_auto_approval(request, kwargs.get("approval_mode"), "crons.update")
    if refused is not None:
        return refused
    from kiro_crew.cron_service.approval_modes import requests_grant

    if requests_grant(kwargs.get("approval_mode")):
        refused = await _refuse_teammate_routine(request, job_id)
        if refused is not None:
            return refused
    # Same lenient read as create for the four side-effect-free bool flags PATCH
    # passes through to a later bool(): "false" is read as False, and a string or
    # odd value adds a warning instead of being rejected. persistent_session is
    # only warned about, never changed, so a string value keeps main's reading
    # and no cross-field refusal (chat folder, new-chat-per-run) newly trips.
    update_flag_warnings: list[str] = []
    for _flag_name in _COERCED_BOOL_FLAGS:
        if _flag_name in kwargs:
            _coerced, _warn = _coerce_bool_flag(_flag_name, kwargs[_flag_name])
            kwargs[_flag_name] = _coerced
            if _warn:
                update_flag_warnings.append(_warn)
    if "persistent_session" in kwargs:
        _warn = _warn_only_bool_flag("persistent_session", kwargs["persistent_session"])
        if _warn:
            update_flag_warnings.append(_warn)
    if "new_chat_per_run" in kwargs:
        if not isinstance(kwargs["new_chat_per_run"], bool):
            return _invalid_new_chat_per_run()
        if kwargs["new_chat_per_run"]:
            # As on create: a new chat per run is a fresh session per run.
            kwargs.setdefault("persistent_session", False)
    timeout_secs, timeout_err = timeout_secs_from_body(body)
    if timeout_err is not None:
        return timeout_err
    if timeout_secs is not None:
        kwargs["timeout_secs"] = timeout_secs
    # name routes through the same validator as POST (type check +
    # sanitize_string + length cap) so the two REST surfaces cannot diverge:
    # without it PATCH would pass the value through unvalidated, letting a
    # non-string or oversize name persist verbatim into crons.json.
    if "name" in kwargs:
        try:
            kwargs["name"] = validate_string_field(body, "name", max_len=MAX_SHORT_STRING)
        except ValidationError as exc:
            return web.json_response({"error": str(exc), "code": "invalid_name"}, status=400)
    # message routes through the same validator as POST (type check +
    # sanitize_string + length cap) so the two REST surfaces cannot diverge:
    # without it PATCH would pass the value through unvalidated. Sanitizing here
    # also keeps length measured post-normalization, matching create.
    if "message" in kwargs:
        try:
            kwargs["message"] = validate_string_field(body, "message", max_len=MAX_CRON_MESSAGE)
        except ValidationError as exc:
            return web.json_response({"error": str(exc), "code": "invalid_message"}, status=400)
    # folder_id must be a string (or null → ""): a non-string JSON value
    # would be persisted verbatim into the schema and corrupt reads.
    if "folder_id" in kwargs:
        fid = kwargs["folder_id"]
        if fid is None:
            kwargs["folder_id"] = ""
        elif not isinstance(fid, str) or len(fid) > MAX_SHORT_STRING:
            return web.json_response(
                {"error": "invalid folder_id format", "code": "invalid_folder_id"},
                status=400,
            )
    # Filled by the store, under the same lock as the write, with the folder
    # `chat_folder_id` held before this request replaced it -- and owned by THIS
    # request, so a concurrent update cannot clobber the answer. The job's chat tab
    # follows the change below on the strength of it.
    chat_folder_transition: dict[str, str] = {}
    if "chat_folder_id" in kwargs:
        resolved, chat_folder_err = _resolve_chat_folder_id(state, kwargs["chat_folder_id"])
        if chat_folder_err is not None:
            return chat_folder_err
        kwargs["chat_folder_id"] = resolved
    # The folder the job's tab is moved to: an explicit one, or none when
    # persistence is turned off (the store then clears a filed job's folder).
    next_chat_folder: str | None = kwargs.get("chat_folder_id")
    if next_chat_folder is None and "persistent_session" in kwargs:
        next_chat_folder = "" if not kwargs["persistent_session"] else None
    # Function-local: ``mate_folders`` reaches this module back through the folder records.
    from kiro_crew.dashboard.mate_folders import is_mate_home

    if next_chat_folder is not None and any(is_mate_home(folder) for folder in state._folders):
        # The move may go into or out of a mate's home. A schedule's member, and so its store, is
        # fixed once created, so the store the job already runs on decides.
        existing = await state.crons.get_job_async(job_id)
        # An unreadable store loads as no job, which would skip the refusal.
        try:
            state.crons.raise_if_store_unreadable()
        except CronStoreUnreadable as exc:
            return _cron_unreadable_response(exc)
        if existing is not None:
            refused = _refuse_mate_home_chat_folder(
                request,
                state,
                next_chat_folder,
                str(getattr(existing, "memory_store", "") or ""),
                "crons.update",
                current_chat_folder_id=str(getattr(existing, "chat_folder_id", "") or ""),
            )
            if refused is not None:
                return refused
    if "chat_folder_id" in kwargs or "persistent_session" in kwargs or "new_chat_per_run" in kwargs:
        # Turning persistence off, or a new chat per run off, clears a filed job's
        # folder in the store, so that edit moves the tab through the same path an
        # explicit clear does.
        kwargs["chat_folder_transition_out"] = chat_folder_transition
    # UI sends "agent"; internal kwarg is "agent_id". Accept "agent_id" for scripted callers.
    if "member_id" in body:
        try:
            kwargs["member_id"] = validate_string_field(body, "member_id", max_len=MAX_SHORT_STRING)
        except ValidationError as exc:
            return web.json_response({"error": str(exc), "code": "invalid_member_id"}, status=400)
    # Normalize whitespace and coerce null so update and create persist the same value.
    if "agent" in body:
        kwargs["agent_id"] = (body["agent"] or "").strip()
    elif "agent_id" in body:
        kwargs["agent_id"] = (body["agent_id"] or "").strip()
    # An app does not move its job onto a Bot by renaming its agent or member,
    # the rule ``POST /api/crons`` holds on create, refused in the same words.
    # Judged on the job's own capture, the record the update would store; an id
    # the store does not hold was refused above (``_refuse_foreign_app_job``).
    app_caller = _app_caller(request)
    if app_caller and ("agent_id" in kwargs or "member_id" in kwargs):
        from kiro_crew.cron_service.identity import app_schedule_names_bot

        current = await state.crons.get_job_async(job_id)
        if current is None or await asyncio.to_thread(
            app_schedule_names_bot,
            kwargs.get("agent_id", current.agent_id) or "",
            kwargs.get("member_id", current.member_id) or "",
            job=current,
        ):
            _audit_app_cron(
                app_caller, "crons.update", "denied", "an app's schedule cannot run as a Bot"
            )
            return _owner_denial_response(request)
        # Nor does it clear its job's agent, the rule create holds.
        from kiro_crew.cron_service.identity import APP_JOB_NEEDS_AGENT, app_update_lacks_agent

        if "agent_id" in kwargs and app_update_lacks_agent(current, kwargs["agent_id"]):
            _audit_app_cron(app_caller, "crons.update", "denied", APP_JOB_NEEDS_AGENT)
            return web.json_response(
                {"error": APP_JOB_NEEDS_AGENT, "code": "app_cron_agent_required"}, status=400
            )
    if "model" in body:
        model_raw = body["model"]
        if model_raw is not None and not isinstance(model_raw, str):
            # Non-string JSON `model` would raise on .strip() (HTTP 500) — 400.
            return web.json_response(
                {"error": "invalid model format", "code": "invalid_model"}, status=400
            )
        m = (model_raw or "").strip()
        if m:
            if len(m) > MAX_SHORT_STRING or not _MODEL_NAME_RE.match(m):
                return web.json_response(
                    {"error": "invalid model format", "code": "invalid_model"}, status=400
                )
            # No membership gate: the model dropdown is sourced from the live
            # kiro-cli `--list-models` (via /api/models), not the claude_code
            # registry family, so any well-formed id the CLI advertises is
            # valid. Matches the chat model path (which also skips membership);
            # the runtime is model-agnostic with a gateway fallback. Only
            # normalize the "auto" inherit sentinel below.
            resolved_model = model_registry.to_provider_id(m, "claude_code")
            if resolved_model == "":
                m = ""
        kwargs["model"] = m
    # Validate channel if being updated
    if "channel" in kwargs:
        ch = (kwargs["channel"] or "").strip() or None
        kwargs["channel"] = ch
        if ch and (len(ch) > CHANNEL_MAX_LEN or not CHANNEL_ID_RE.fullmatch(ch)):
            return web.json_response(
                {"error": "invalid channel ID format", "code": "invalid_channel"}, status=400
            )
    channel_target, channel_target_err = await _channel_target_kwargs(request, state, body)
    if channel_target_err is not None:
        return channel_target_err
    kwargs.update(channel_target)
    # Schedule: accept cron_expr or every (seconds)
    # The store reads an empty value as "leave unchanged" (other writers rely on
    # that), so an empty one here answers ok for an edit that never happened: say so.
    if "cron" in body:
        kwargs["cron_expr"] = body["cron"]
        if not body["cron"] and not body.get("every"):
            update_flag_warnings.append("'cron' is empty, so the schedule was left unchanged")
    if "every" in body:
        kwargs["every_secs"] = body["every"]
        if not body["every"] and not body.get("cron"):
            update_flag_warnings.append(
                "'every' is empty or zero, so the schedule was left unchanged"
            )
        from kiro_crew.cron_service.fields import refuse_every_past_ceiling

        try:
            # The store's own conversion (apply_job_update); a value it refuses is its to refuse.
            new_every = int(body["every"])
        except (ValueError, TypeError, OverflowError):
            new_every = None
        try:
            # An app's own request keeps what main accepted (_app_caller, cron_shared.py).
            if not _app_caller(request):
                refuse_every_past_ceiling(new_every)
        except ValueError as exc:
            # A job saved with a longer interval keeps it when the edit resends it. A
            # missing job, or a request that also names a cron, keeps the store's refusal.
            stored = await state.crons.get_job_async(job_id)
            if (
                stored is not None
                and not body.get("cron")
                and stored.schedule.every_secs not in (new_every, body["every"])
            ):
                return web.json_response({"error": str(exc), "code": "invalid_every"}, status=400)
    if "timezone" in body:
        tz_val = (body["timezone"] or "").strip()
        if tz_val and not is_valid_timezone(tz_val):
            safe_tz, _ = redact_credentials(redact_exfiltration_urls(tz_val)[0])
            return web.json_response(
                {"error": f"invalid timezone: {safe_tz!r}", "code": "invalid_timezone"}, status=400
            )
        kwargs["timezone"] = tz_val
    # Checked here, before the store is touched, so a bad value is a 400 the
    # form can name rather than a ValueError from the write. ``null`` is refused
    # too: the store reads ``None`` as "leave unchanged", which would turn a
    # malformed request into a silent no-op.
    if "auto_pause_after_failures" in body:
        try:
            kwargs["auto_pause_after_failures"] = validate_auto_pause_after_failures(
                body["auto_pause_after_failures"]
            )
        except ValueError as exc:
            return web.json_response(
                {"error": str(exc), "code": "invalid_auto_pause_after_failures"}, status=400
            )
        # The store files the limit-change audit row under this name, so it
        # names who made the write: an app token's write is filed under
        # ``app:<name>``, the name ``_refuse_foreign_app_job`` records for the
        # same request, and an owner write keeps the forwarded marker
        # ``audit_actor`` adds. A fixed "dashboard" would file an app turning
        # off its own job's breaker as the person's action.
        # Function-local, as for ``_apply_security_headers`` in portability.py:
        # ``audit_actor``'s module reads its helpers from ``dashboard.server``,
        # which imports the handlers.
        from kiro_crew.dashboard.server import audit_actor

        app = _app_caller(request)
        kwargs["audit_actor"] = f"app:{app}" if app else audit_actor(request, "dashboard")
    if "alert_after_failures" in body:
        try:
            kwargs["alert_after_failures"] = validate_alert_after_failures(
                body["alert_after_failures"]
            )
        except ValueError as exc:
            return web.json_response(
                {"error": str(exc), "code": "invalid_alert_after_failures"}, status=400
            )
    # Pausing is POST /api/crons/{id}/enable; this route never reads the flag, so a
    # body naming it is told so rather than answered as if the job was paused.
    if "enabled" in body:
        update_flag_warnings.append(_ENABLED_IGNORED_WARNING)
    if not kwargs:
        error = "no fields to update"
        if "enabled" in body:
            error = f"{error}; {_ENABLED_IGNORED_WARNING}"
        return web.json_response({"error": error}, status=400)
    # The owner's ``auto`` covered the job as it was. An app that changes what the
    # job does turns it off in the same write, as the MCP ``cron_update`` tool does.
    if request.get("app") and _APP_AUTO_RESETTING_FIELDS.intersection(kwargs):
        kwargs["approval_mode"] = ""
    from kiro_crew.dashboard.handlers.change_cards import is_admitted_card_step
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
    from kiro_crew.dashboard.owner_identity import is_host_owner_dashboard_request

    # The owner's own edit of a routine's words or time leaves it their routine. An update card
    # is an agent's edit, which the owner only allowed.
    own_hand = not (relayed_by_pane(request) or is_admitted_card_step(request))
    if own_hand and is_host_owner_dashboard_request(request):
        kwargs["by_owner"] = True
    undo_guard.arm_cron_update(request, kwargs)
    try:
        job = await _persist_holding_folder(
            state,
            str(kwargs.get("chat_folder_id") or ""),
            lambda: state.crons.update_job_async(job_id, **kwargs),
        )
    except CronPendingMismatch as exc:
        return undo_guard.cron_mismatch_answer(kwargs, exc)
    except _ChatFolderGone:
        return _unknown_chat_folder_response()
    except CronStoreBusy:
        return web.json_response(_CRON_BUSY_BODY, status=_CRON_BUSY_STATUS)
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    except ValueError as e:
        return web.json_response({"error": str(e), "code": "invalid_cron"}, status=400)
    if not job:
        return web.json_response({"error": "job not found"}, status=404)
    # The job's chat tab follows a folder change, AFTER the store commits -- so a
    # refused or busy save never moves a tab for a change that did not land. The
    # sink is filled only when this update actually changed the field, so an
    # unrelated edit -- which the form still submits the field on -- moves nothing.
    # Presence is the signal, not truthiness: the prior folder is "" when an
    # unfiled job is being filed, and that transition moves the tab too.
    if "chat_folder_was" in chat_folder_transition:
        await move_cron_job_tab(
            state,
            job,
            chat_folder_transition["chat_folder_was"],
            getattr(job, "chat_folder_id", ""),
        )
    state.push_refresh("crons")
    return web.json_response(
        _with_schedule_warnings({"ok": True, "id": job.id}, job, update_flag_warnings)
    )


async def api_cron_enable(request: web.Request) -> web.Response:
    """POST /api/crons/{id}/enable — toggle enable/disable."""
    if not request.get("app"):
        owner_denied = await require_owner_dashboard_request(request, "crons.enable")
        if owner_denied is not None:
            return owner_denied
    state: DashboardState = request.app["state"]
    job_id = request.match_info["job_id"]
    if (_e := _invalid_path_id_response(job_id, "job_id")) is not None:
        return _e
    app_denied = await _refuse_foreign_app_job(request, state, [job_id], "crons.enable")
    if app_denied is not None:
        return app_denied
    # Default cap: the body is a single flag. allow_absent keeps the
    # missing-body-means-defaults contract; a body that is PRESENT but
    # malformed is a 400; only an absent body defaults.
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    enabled = body.get("enabled", True)
    # Only a real bool, as on create: the store keeps the raw value, so a
    # string "false" is truthy and the job would keep running behind an ok.
    if not isinstance(enabled, bool):
        return web.json_response(
            {"error": "enabled must be a boolean", "code": "invalid_enabled"}, status=400
        )
    if enabled and (owners := await _refuse_teammate_routine(request, job_id)) is not None:
        return owners
    from kiro_crew.cron import CronTurnOnRefused

    try:
        ok = await state.crons.enable_job_async(job_id, enabled=enabled)
    except CronTurnOnRefused as exc:
        # A page refresh script turns on only while today's policy would let it run,
        # decided under the store's lock (``CronService._enable_job_locked``).
        return web.json_response({"error": str(exc), "code": "refresh_script_refused"}, status=409)
    except CronStoreBusy:
        return web.json_response(_CRON_BUSY_BODY, status=_CRON_BUSY_STATUS)
    except CronStoreUnreadable as exc:
        return _cron_unreadable_response(exc)
    if ok:
        state.push_refresh("crons")
    return web.json_response({"ok": ok})


# Every other api_* handler in this module is an owner surface, so a private
# member's internal call is refused before it runs. These verify and scope
# their own caller instead.
guard_owner_surface_routes(globals(), member_scoped=frozenset({"api_cron_tools"}))
